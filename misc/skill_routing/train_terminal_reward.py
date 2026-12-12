"""Learn a non-thinking, seven-action policy from exact, verifiable rewards."""
import argparse
from functools import partial
import json
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm import load
from mlx_lm.tuner.trainer import grad_checkpoint
from mlx_lm.tuner.utils import linear_to_lora_layers
import numpy as np

from protocol import read_rows
from terminal_reward import LETTERS, RECRUIT, selection_key


def reward_vector(row):
    target = selection_key(row)
    return [1.0 if action == target else -1.0 if action == RECRUIT else 0.0 for action in row["choices"]]


def make_batch(examples, index):
    prompts, rewards, labels = zip(*(examples[i] for i in index), strict=True)
    width = ((max(len(p) for p in prompts) + 31) // 32) * 32
    inputs = np.zeros((len(prompts), width), dtype=np.int32)
    for row, tokens in enumerate(prompts):
        inputs[row, :len(tokens)] = tokens
    return (mx.array(inputs), mx.array([len(p) - 1 for p in prompts]), mx.array(rewards, dtype=mx.float32),
            mx.array(labels))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--resume", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--steps", type=int, default=120)
    parser.add_argument("--checkpoint-every", type=int, default=40)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--learning-rate", type=float, default=5e-5)
    parser.add_argument("--reward-temperature", type=float, default=0.25)
    args = parser.parse_args()
    if min(args.steps, args.batch_size, args.checkpoint_every, args.learning_rate, args.reward_temperature) <= 0:
        parser.error("Training parameters must be positive")

    seed = 129832
    rng = np.random.default_rng(seed)
    mx.random.seed(seed)
    if mx.metal.is_available():
        mx.set_wired_limit(mx.device_info()["max_recommended_working_set_size"])
        mx.set_cache_limit(1024 * 1024 * 1024)
    model, tokenizer = load(str(args.model))
    letters = [tokenizer.encode(letter, add_special_tokens=False) for letter in LETTERS]
    if any(len(ids) != 1 for ids in letters):
        raise ValueError("Every action must be a single vocabulary token")
    output_tokens = mx.array([ids[0] for ids in letters])

    config = json.loads((args.resume.parent / "adapter_config.json").read_text())
    model.freeze()
    linear_to_lora_layers(model, config["num_layers"], config["lora_parameters"])
    model.load_weights(str(args.resume), strict=False)
    model.train()
    grad_checkpoint(model.layers[0])
    classifier_weight = model.lm_head.weight[output_tokens]
    mx.eval(classifier_weight)
    optimizer = optim.Adam(learning_rate=args.learning_rate)

    rows = read_rows(args.data)
    samples = [(tokenizer.encode(row["prompt"], add_special_tokens=False), reward_vector(row),
                row["choices"].index(selection_key(row))) for row in rows]
    if len(samples) < args.batch_size:
        raise ValueError("Training set is too small for the requested batch size")
    args.output.mkdir(parents=True, exist_ok=False)
    config.update({"method": "exact KL-regularized action policy improvement", "reward_temperature": args.reward_temperature,
                   "max_steps": args.steps, "batch_size": args.batch_size, "learning_rate": args.learning_rate,
                   "seed": seed})
    (args.output / "adapter_config.json").write_text(json.dumps(config, indent=2) + "\n")
    print(f"{len(samples)} training cases; {args.steps} updates; letter tokens {output_tokens.tolist()}", flush=True)

    def objective(model, inputs, last, rewards, labels):
        features = model.model(inputs)[mx.arange(inputs.shape[0]), last]
        logits = (features @ classifier_weight.T).astype(mx.float32)
        log_policy = nn.log_softmax(logits, axis=-1)
        # Exact improvement on the finite action set. No sampled rollouts or learned reward model.
        target = mx.stop_gradient(mx.softmax(log_policy + rewards / args.reward_temperature, axis=-1))
        loss = -mx.mean(mx.sum(target * log_policy, axis=-1))
        selected = mx.argmax(logits, axis=-1)
        expected_reward = mx.mean(mx.sum(mx.exp(log_policy) * rewards, axis=-1))
        return loss, (expected_reward, mx.mean(selected == labels))

    compute_grad = nn.value_and_grad(model, objective)
    state = [model.state, optimizer.state]

    @partial(mx.compile, inputs=state, outputs=state)
    def update(inputs, last, rewards, labels):
        (loss, (reward, accuracy)), grad = compute_grad(model, inputs, last, rewards, labels)
        optimizer.update(model, grad)
        return loss, reward, accuracy

    batches_per_epoch = len(samples) // args.batch_size
    for step in range(1, args.steps + 1):
        batch = (step - 1) % batches_per_epoch
        if batch == 0:
            indices = rng.permutation(len(samples))
        start = batch * args.batch_size
        chunk = indices[start:start + args.batch_size]
        loss, reward, accuracy = update(*make_batch(samples, chunk))
        mx.eval(state, loss, reward, accuracy)
        if step == 1 or step % 10 == 0:
            print(f"Step {step}: loss {loss.item():.4f}, reward {reward.item():.3f}, batch accuracy {accuracy.item():.2f}",
                  flush=True)
        if step % args.checkpoint_every == 0 or step == args.steps:
            target = args.output / f"{step:07d}_adapters.safetensors"
            mx.save_safetensors(str(target), dict(tree_flatten(model.trainable_parameters())))
            print(f"Saved {target.name}", flush=True)
    print("Reward training complete", flush=True)


if __name__ == "__main__":
    main()
