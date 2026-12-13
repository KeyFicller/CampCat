"""Exact KL-regularized updates over the seven legal actions."""
import json

import numpy as np
import torch

from ..model.loader import save_adapter


def policy_loss(log_policy, rewards, temperature):
    target = (log_policy.detach() + rewards / temperature).softmax(dim=-1)
    loss = -(target * log_policy).sum(dim=-1).mean()
    reward = (log_policy.detach().exp() * rewards).sum(dim=-1).mean()
    return loss, reward


def train_policy(model, samples, compute_policy, args, config, seed, batch_size, method):
    if len(samples) < batch_size:
        raise ValueError("Training set is too small for the requested batch size")
    args.output.mkdir(parents=True, exist_ok=False)
    config.update(method=method, max_steps=args.steps, batch_size=batch_size, learning_rate=args.learning_rate,
                  reward_temperature=args.reward_temperature, seed=seed)
    (args.output / "adapter_config.json").write_text(json.dumps(config, indent=2) + "\n")
    optimizer = torch.optim.Adam((p for p in model.parameters() if p.requires_grad), lr=args.learning_rate)
    rng = np.random.default_rng(seed)
    for step in range(1, args.steps + 1):
        start = ((step - 1) % (len(samples) // batch_size)) * batch_size
        if start == 0:
            order = rng.permutation(len(samples))
        batch = [samples[i] for i in order[start:start + batch_size]]
        optimizer.zero_grad(set_to_none=True)
        log_policy, rewards = compute_policy(batch)
        loss, reward = policy_loss(log_policy, rewards, args.reward_temperature)
        loss.backward()
        optimizer.step()
        if step in (1, args.steps) or step % 10 == 0:
            accuracy = (log_policy.argmax(-1) == rewards.argmax(-1)).float().mean()
            print(f"Step {step}: loss {loss.item():.4f}, reward {reward.item():.3f}, "
                  f"batch accuracy {accuracy.item():.2f}", flush=True)
        if step % args.checkpoint_every == 0 or step == args.steps:
            save_adapter(model, args.output / f"{step:07d}_adapters.safetensors")
