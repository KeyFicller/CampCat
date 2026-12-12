"""Optimize the finite action policy of the existing JSON output with exact rewards."""
import argparse
from collections import defaultdict
from functools import partial
import json
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn
import mlx.optimizers as optim
from mlx.utils import tree_flatten
from mlx_lm import load
from mlx_lm.tuner.utils import linear_to_lora_layers
import numpy as np

from protocol import read_rows
from terminal_reward import RECRUIT, render_source, selection_key
from train_terminal import load_prompts

SEED = 34052


class ActionTrie:
    def __init__(self, actions):
        children = defaultdict(set)
        for route in actions:
            for i, token in enumerate(route):
                children[tuple(route[:i])].add(token)
        forks = sorted((node for node, tokens in children.items() if len(tokens) > 1), key=lambda p: (len(p), p))
        nodes = {node[:length] for node in forks for length in range(1, len(node) + 1)}
        self.nodes = sorted(nodes, key=lambda p: (len(p), p))
        self.fork_positions = [self.nodes.index(node) + 1 for node in forks]
        self.fork_tokens = [sorted(children[node]) for node in forks]
        self.head_tokens = sorted({token for tokens in self.fork_tokens for token in tokens})
        self.head_indices = [mx.array([self.head_tokens.index(token) for token in tokens])
                             for tokens in self.fork_tokens]
        self.paths = [[(i, self.fork_tokens[i].index(route[len(node)])) for i, node in enumerate(forks)
                       if tuple(route[:len(node)]) == node] for route in actions]
        self.tokens = [node[-1] for node in self.nodes]
        self.depth = [len(node) for node in self.nodes]
        self.ancestors = np.array([[node[:len(parent)] == parent for parent in self.nodes] for node in self.nodes])

    def batch(self, rows):
        length = max(len(tokens) for tokens, _ in rows)
        width = ((length + 31) // 32) * 32
        packed = width + len(self.nodes)
        batch = len(rows)
        input_ids = np.zeros((batch, packed), dtype=np.int32)
        mask = np.zeros((batch, 1, packed, packed), dtype=bool)
        causal = np.tril(np.ones((width, width), dtype=bool))
        for i, (tokens, _) in enumerate(rows):
            start = width - len(tokens)
            input_ids[i, start:width] = tokens
            mask[i, 0, :width, :width] = causal & (np.arange(width) >= start)
            mask[i, 0] |= np.eye(packed, dtype=bool)
            mask[i, 0, width:, start:width] = True
            mask[i, 0, width:, width:] = self.ancestors
            input_ids[i, width:] = self.tokens
        position = np.r_[np.arange(width), width - 1 + np.array(self.depth)].astype(np.int32)
        offsets = np.tile(position, batch)
        forks = width - 1 + np.asarray(self.fork_positions, dtype=np.int32)
        rewards = np.array([reward for _, reward in rows], dtype=np.float32)
        return mx.array(input_ids), mx.array(mask), mx.array(offsets), mx.array(forks), mx.array(rewards)

    def log_probs(self, logits):
        # Forced tokens carry no probability mass. Normalize over the children of each fork.
        per_fork = [nn.log_softmax(logits[:, i, indices], axis=-1) for i, indices in enumerate(self.head_indices)]
        return mx.stack([sum(per_fork[node][:, token] for node, token in path) for path in self.paths], axis=-1)


def packed_attention(attention, x, mask, offsets):
    batch, length, _ = x.shape

    def position(projected):
        heads = projected.shape[2]
        flattened = projected.reshape(batch * length, heads, 1, -1)
        return attention.rope(flattened, offset=mx.stop_gradient(offsets)).reshape(batch, length, heads, -1).transpose(0, 2, 1, 3)

    queries = attention.q_proj(x).reshape(batch, length, attention.n_heads, -1)
    keys = attention.k_proj(x).reshape(batch, length, attention.n_kv_heads, -1)
    values = attention.v_proj(x).reshape(batch, length, attention.n_kv_heads, -1).transpose(0, 2, 1, 3)
    queries = position(attention.q_norm(queries))
    keys = position(attention.k_norm(keys))
    out = mx.fast.scaled_dot_product_attention(queries, keys, values, scale=attention.scale, mask=mask)
    return attention.o_proj(out.transpose(0, 2, 1, 3).reshape(batch, length, -1))


def packed_layer(layer, features, mask, offsets):
    after_attention = features + packed_attention(layer.self_attn, layer.input_layernorm(features), mask, offsets)
    return after_attention + layer.mlp(layer.post_attention_layernorm(after_attention))


def rematerialized_layer(layer, features, mask, offsets):
    def evaluate(params, features, mask, offsets):
        layer.update(params)
        return packed_layer(layer, features, mask, offsets)

    return mx.checkpoint(evaluate)(layer.trainable_parameters(), features, mask, offsets)


def packed_hidden(model, ids, mask, offsets):
    features = model.embed_tokens(ids)
    for layer in model.layers:
        forward = rematerialized_layer if layer.trainable_parameters() else packed_layer
        features = forward(layer, features, mask, offsets)
    return model.norm(features)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--prompts", type=Path, required=True)
    parser.add_argument("--resume", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=48)
    parser.add_argument("--checkpoint-every", type=int, default=16)
    parser.add_argument("--learning-rate", type=float, default=3e-5)
    parser.add_argument("--reward-temperature", type=float, default=0.12)
    args = parser.parse_args()
    if min(args.steps, args.checkpoint_every, args.learning_rate, args.reward_temperature) <= 0:
        parser.error("Training parameters must be positive")

    cases = read_rows(args.data)
    _, systems, grammar = load_prompts(args.prompts)
    rows = [render_source(row, systems, grammar) for row in cases]
    all_actions = {selection_key(row): row["expected"] for row in rows}
    names = sorted(all_actions)
    if len(names) != 7 or 2 * args.steps > len(rows):
        raise ValueError("Training requires all seven actions and two distinct cases per step")

    rng = np.random.default_rng(SEED)
    mx.random.seed(SEED)
    if mx.metal.is_available():
        mx.set_wired_limit(mx.device_info()["max_recommended_working_set_size"])
        mx.set_cache_limit(1024 * 1024 * 1024)
    model, tokenizer = load(str(args.model))
    config = json.loads((args.resume.parent / "adapter_config.json").read_text())
    model.freeze()
    linear_to_lora_layers(model, config["num_layers"], config["lora_parameters"])
    model.load_weights(str(args.resume), strict=False)
    model.train()
    encode = partial(tokenizer.encode, add_special_tokens=False)
    completions = [encode(json.dumps(all_actions[name], separators=(",", ":"))) for name in names]
    trie = ActionTrie(completions)
    head = model.lm_head.weight[mx.array(trie.head_tokens)]
    samples = [(encode(row["prompt"]), [1.0 if action == selection_key(row) else -1.0 if action == RECRUIT else 0.0
                                       for action in names]) for row in rows]
    optimizer = optim.Adam(learning_rate=args.learning_rate)
    args.output.mkdir(parents=True, exist_ok=False)
    config.update({"method": "exact KL-regularized JSON action policy improvement", "max_steps": args.steps,
                   "batch_size": 2, "learning_rate": args.learning_rate,
                   "reward_temperature": args.reward_temperature, "seed": SEED})
    (args.output / "adapter_config.json").write_text(json.dumps(config, indent=2) + "\n")

    def log_policy(model, ids, mask, offsets, forks):
        features = packed_hidden(model.model, ids, mask, offsets)[:, forks]
        return trie.log_probs((features @ head.T).astype(mx.float32))

    # Compare to the original forward pass at all branches before optimizing.
    check = samples[:2]
    ids, mask, offsets, forks, rewards = trie.batch(check)
    packed = packed_hidden(model.model, ids, mask, offsets)[:, forks]
    expected = []
    for prompt, _ in check:
        examples = [prompt + list(trie.nodes[i - 1]) for i in trie.fork_positions]
        length = max(len(row) for row in examples)
        tensor = mx.array([row + (length - len(row)) * [0] for row in examples])
        expected.append(model.model(tensor)[mx.arange(len(examples)), mx.array([len(row) - 1 for row in examples])])
    plain = mx.stack(expected).astype(mx.float32)
    approx = packed.astype(mx.float32)
    cosine = (plain * approx).sum(axis=-1) / (mx.linalg.norm(plain, axis=-1) * mx.linalg.norm(approx, axis=-1))
    leaf = log_policy(model, ids, mask, offsets, forks)
    assert mx.min(cosine).item() > 0.999, cosine
    assert mx.max(mx.abs(mx.exp(leaf).sum(axis=-1) - 1.0)).item() < 1e-5, leaf
    print(f"Packed branching agrees with standard forward. Minimum cosine {mx.min(cosine).item():.6f}.", flush=True)

    def objective(model, ids, mask, offsets, forks, rewards):
        policy = log_policy(model, ids, mask, offsets, forks)
        target = mx.stop_gradient(mx.softmax(policy + rewards / args.reward_temperature, axis=-1))
        loss = -(target * policy).sum(axis=-1).mean()
        return loss, (mx.exp(policy) * rewards).sum(axis=-1).mean()

    loss_and_grad = nn.value_and_grad(model, objective)
    state = [model.state, optimizer.state]

    @partial(mx.compile, inputs=state, outputs=state)
    def update(*batch):
        (loss, reward), grad = loss_and_grad(model, *batch)
        optimizer.update(model, grad)
        return loss, reward

    for step, index in enumerate(rng.permutation(len(samples))[:args.steps * 2].reshape(-1, 2), 1):
        loss, reward = update(*trie.batch([samples[int(i)] for i in index]))
        mx.eval(state, loss, reward)
        if step in (1, args.steps) or step % 8 == 0:
            print(f"Update {step}: loss {loss.item():.4f}, expected reward {reward.item():.4f}", flush=True)
        if step % args.checkpoint_every == 0 or step == args.steps:
            target = args.output / f"{step:07d}_adapters.safetensors"
            mx.save_safetensors(str(target), dict(tree_flatten(model.trainable_parameters())))
            print(f"Saved {target.name}", flush=True)
    print("JSON reward training complete", flush=True)


if __name__ == "__main__":
    main()
