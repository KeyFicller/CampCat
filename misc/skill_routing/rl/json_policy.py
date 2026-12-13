"""Optimize the finite action policy of the existing JSON output with exact rewards."""
import argparse
from collections import defaultdict
from functools import partial
import json
from pathlib import Path

import torch
from torch.nn import functional as F
from torch.nn.utils.rnn import pad_sequence
import numpy as np

from .trainer import train_policy
from ..model.loader import load_policy
from ..data.io import read_rows
from ..data.choices import RECRUIT, render_source, selection_key
from ..data.samples import load_prompts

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
        self.head_indices = [[self.head_tokens.index(token) for token in tokens]
                             for tokens in self.fork_tokens]
        self.paths = [[(i, self.fork_tokens[i].index(route[len(node)])) for i, node in enumerate(forks)
                       if tuple(route[:len(node)]) == node] for route in actions]
        self.tokens = [node[-1] for node in self.nodes]
        self.depth = [len(node) for node in self.nodes]
        self.ancestors = np.array([[node[:len(parent)] == parent for parent in self.nodes] for node in self.nodes])

    def batch(self, rows, device):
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
        positions = np.tile(position, (batch, 1))
        forks = width - 1 + np.asarray(self.fork_positions, dtype=np.int64)
        rewards = np.array([reward for _, reward in rows], dtype=np.float32)
        return tuple(torch.as_tensor(x, device=device) for x in (input_ids, mask, positions, forks, rewards))

    def log_probs(self, logits):
        # Deterministic edges have probability one. Normalize only at forks.
        per_fork = [logits[:, i, indices].log_softmax(dim=-1) for i, indices in enumerate(self.head_indices)]
        return torch.stack([sum(per_fork[node][:, token] for node, token in path)
                            for path in self.paths], dim=-1)


def packed_features(model, ids, mask, positions, forks):
    # A custom 4D mask isolates siblings. RoPE uses tree depth, not the packed column.
    hidden = model.model(input_ids=ids, attention_mask=mask, position_ids=positions.long(),
                         use_cache=False).last_hidden_state
    return hidden[:, forks]


def json_policy(model, trie, head, batch):
    ids, mask, positions, forks, rewards = trie.batch(batch, model.device)
    features = packed_features(model, ids, mask, positions, forks)
    return trie.log_probs((features @ head.T).float()), rewards


@torch.no_grad()
def check_packing(model, trie, head, batch):
    ids, mask, positions, forks, _ = trie.batch(batch, model.device)
    packed = packed_features(model, ids, mask, positions, forks)
    expected = []
    for prompt, _ in batch:
        examples = [torch.tensor(prompt + (list(trie.nodes[i - 1]) if i else [])) for i in trie.fork_positions]
        inputs = pad_sequence(examples, batch_first=True).to(model.device)
        last = torch.tensor([len(row) - 1 for row in examples], device=model.device)
        hidden = model.model(input_ids=inputs, use_cache=False).last_hidden_state
        expected.append(hidden[torch.arange(len(examples), device=model.device), last])
    cosine = F.cosine_similarity(torch.stack(expected).float(), packed.float(), dim=-1)
    if not (cosine > 0.999).all():
        raise ValueError(f"Packed and independent forwards disagree: {cosine}")
    leaf = trie.log_probs((packed @ head.T).float())
    torch.testing.assert_close(leaf.exp().sum(-1), torch.ones_like(leaf[:, 0]), atol=1e-5, rtol=0)
    print(f"Packed branching minimum cosine {cosine.min().item():.6f}", flush=True)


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

    model, tokenizer, config = load_policy(args.model, args.resume, SEED)
    encode = partial(tokenizer.encode, add_special_tokens=False)
    completions = [encode(json.dumps(all_actions[name], separators=(",", ":"))) for name in names]
    trie = ActionTrie(completions)
    head = model.lm_head.weight.detach()[trie.head_tokens]
    samples = [(encode(row["prompt"]), [1.0 if action == selection_key(row) else -1.0 if action == RECRUIT else 0.0
                                       for action in names]) for row in rows]
    check_packing(model, trie, head, samples[:2])
    train_policy(model, samples, lambda batch: json_policy(model, trie, head, batch), args, config,
                 SEED, 2, "exact KL-regularized JSON action policy improvement")


if __name__ == "__main__":
    main()
