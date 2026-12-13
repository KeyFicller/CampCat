"""Supervised LoRA training on answer tokens only."""
import json
from itertools import islice

import torch
from torch.nn import functional as F
from torch.nn.utils.rnn import pad_sequence
from torch.utils.data import DataLoader

from ..model.loader import attach_lora, save_adapter


def collate(samples):
    sequences, offsets = zip(*samples)
    tokens = pad_sequence([torch.tensor(x) for x in sequences], batch_first=True)
    positions = torch.arange(1, tokens.size(1))
    lengths = torch.tensor([len(seq) for seq in sequences])
    valid = (positions >= torch.tensor(offsets)[:, None]) & (positions < lengths[:, None])
    return tokens[:, :-1], tokens[:, 1:].masked_fill(~valid, -100)


def answer_loss(model, batch):
    inputs, labels = (x.to(model.device) for x in batch)
    # Right padding is always later than the supervised tokens in causal attention.
    hidden = model.model(input_ids=inputs, use_cache=False).last_hidden_state
    keep = labels != -100
    logits = model.lm_head(hidden[keep])
    return F.cross_entropy(logits.float(), labels[keep])


@torch.no_grad()
def validate(model, batches, limit):
    model.eval()
    total = count = 0
    for batch in islice(batches, limit):
        n = (batch[1] != -100).sum().item()
        total += answer_loss(model, batch).item() * n
        count += n
    model.train()
    return total / count


def train_model(model, train, dev, *, output, resume, iters, batch_size, learning_rate,
                checkpoint_every, val_batches):
    if not len(train) or not len(dev) or min(batch_size, iters, checkpoint_every) < 1:
        raise ValueError("Training and validation require nonempty datasets and positive training intervals")
    torch.manual_seed(3812)
    config = {"num_layers": 12, "lora_parameters": {"rank": 8, "dropout": 0.0, "scale": 16.0}}
    if resume:
        previous = json.loads((resume.parent / "adapter_config.json").read_text())
        config = {key: previous[key] for key in config}
    attach_lora(model, config, resume)
    output.mkdir(exist_ok=True, parents=True)
    config.update(seed=3812, iters=iters, batch_size=batch_size, learning_rate=learning_rate)
    (output / "adapter_config.json").write_text(json.dumps(config, indent=2) + "\n")
    batches = DataLoader(train, batch_size=batch_size, shuffle=True, collate_fn=collate)
    validation = DataLoader(dev, batch_size=batch_size, collate_fn=collate)
    optimizer = torch.optim.Adam((p for p in model.parameters() if p.requires_grad), lr=learning_rate)
    stream = iter(batches)
    for step in range(1, iters + 1):
        batch = next(stream, None)
        if batch is None:
            stream = iter(batches)
            batch = next(stream)
        optimizer.zero_grad(set_to_none=True)
        loss = answer_loss(model, batch)
        loss.backward()
        optimizer.step()
        if step == 1 or step % 10 == 0:
            print(f"Step {step}: train loss {loss.item():.4f}", flush=True)
        if step % checkpoint_every == 0 or step == iters:
            print(f"Step {step}: validation loss {validate(model, validation, val_batches):.4f}", flush=True)
            save_adapter(model, output / f"{step:07d}_adapters.safetensors")
    save_adapter(model, output / "adapters.safetensors")
