"""Learn a non-thinking, seven-action policy from exact, verifiable rewards."""
import argparse
from pathlib import Path

import torch
from torch.nn.utils.rnn import pad_sequence

from .trainer import train_policy
from ..model.loader import load_policy
from ..data.io import read_rows
from ..data.choices import LETTERS, RECRUIT, selection_key


def reward_vector(row):
    target = selection_key(row)
    return [1.0 if action == target else -1.0 if action == RECRUIT else 0.0 for action in row["choices"]]


def choice_policy(model, head, batch):
    prompts, rewards = zip(*batch)
    inputs = pad_sequence([torch.tensor(p) for p in prompts], batch_first=True).to(model.device)
    last = torch.tensor([len(p) - 1 for p in prompts], device=model.device)
    hidden = model.model(input_ids=inputs, use_cache=False).last_hidden_state
    features = hidden[torch.arange(len(batch), device=model.device), last]
    logits = (features @ head.T).float()
    return logits.log_softmax(dim=-1), torch.tensor(rewards, device=model.device)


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
    model, tokenizer, config = load_policy(args.model, args.resume, seed)
    letters = [tokenizer.encode(letter, add_special_tokens=False) for letter in LETTERS]
    if any(len(ids) != 1 for ids in letters):
        raise ValueError("Every action must be a single vocabulary token")
    head = model.lm_head.weight.detach()[[ids[0] for ids in letters]]
    samples = [(tokenizer.encode(row["prompt"], add_special_tokens=False), reward_vector(row))
               for row in read_rows(args.data)]
    train_policy(model, samples, lambda batch: choice_policy(model, head, batch), args, config,
                 seed, args.batch_size, "exact KL-regularized action policy improvement")


if __name__ == "__main__":
    main()
