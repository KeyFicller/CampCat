"""Offline checks for the routing training paths using a tiny random Qwen3."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import torch
from torch.nn import functional as F
from transformers import Qwen3Config, Qwen3ForCausalLM

from .model.loader import LoRALinear, attach_lora, save_adapter
from .rl.choice import choice_policy
from .rl.json_policy import ActionTrie, check_packing, json_policy
from .rl.trainer import policy_loss
from .sft.trainer import answer_loss, collate


def tiny_model():
    torch.manual_seed(18)
    config = Qwen3Config(vocab_size=64, hidden_size=32, intermediate_size=48, num_hidden_layers=2,
                         num_attention_heads=4, num_key_value_heads=2, head_dim=8, use_cache=False)
    return Qwen3ForCausalLM(config)


class RoutingTrainingTest(unittest.TestCase):
    config = {"num_layers": 1, "lora_parameters": {"rank": 2, "scale": 4.0, "dropout": 0.0}}

    def setUp(self):
        self.model = tiny_model()
        attach_lora(self.model, self.config)

    def test_answer_mask_and_resume(self):
        inputs, labels = collate([([1, 2, 3, 4, 5], 3), ([6, 7, 8], 1)])
        self.assertEqual(labels.tolist(), [[-100, -100, 4, 5], [7, 8, -100, -100]])
        loss = answer_loss(self.model, (inputs, labels))
        with torch.no_grad():
            full = self.model(inputs).logits
            torch.testing.assert_close(loss, F.cross_entropy(full.flatten(0, 1), labels.flatten()))
        loss.backward()
        self.assertTrue(any(p.grad is not None and p.grad.norm() > 0 for p in self.model.parameters()))
        for key, param in self.model.named_parameters():
            self.assertEqual(param.requires_grad, key.startswith("model.layers.1.") and ".lora_" in key)
        torch.optim.Adam(self.model.parameters(), lr=0.001).step()
        with TemporaryDirectory() as directory:
            path = Path(directory) / "adapter.safetensors"
            save_adapter(self.model, path)
            other = tiny_model()
            attach_lora(other, self.config, path)
            torch.testing.assert_close(other(inputs).logits, self.model(inputs).logits)

    def test_gguf_matrix_orientation(self):
        module = LoRALinear(torch.nn.Linear(5, 9, bias=False), 2, 4.0, 0)
        with torch.no_grad():
            module.lora_b.normal_()
        x = torch.randn(3, 5)
        merged = module.linear.weight + 4.0 * (module.lora_b.T @ module.lora_a.T)
        torch.testing.assert_close(module(x), F.linear(x, merged))

    def test_both_policies(self):
        trie = ActionTrie([[1, 2, 4], [1, 2, 5], [1, 3, 6], [1, 3, 7],
                           [1, 3, 8], [1, 3, 9], [1, 3, 10]])
        rows = [([1, 2], [1., 0., 0., 0., 0., 0., -1.]), ([3, 4, 5], [0., 1., 0., 0., 0., 0., -1.])]
        head = self.model.lm_head.weight.detach()
        check_packing(self.model, trie, head[trie.head_tokens], rows)
        for logp, rewards in (choice_policy(self.model, head[:7], rows),
                              json_policy(self.model, trie, head[trie.head_tokens], rows)):
            self.model.zero_grad(set_to_none=True)
            torch.testing.assert_close(logp.exp().sum(-1), torch.ones(2))
            loss, _ = policy_loss(logp, rewards, 0.25)
            logp.retain_grad()
            loss.backward()
            torch.testing.assert_close(logp.grad, -(logp.detach() + rewards / 0.25).softmax(-1) / 2)
            self.assertTrue(any(p.grad is not None and p.grad.norm() > 0 for p in self.model.parameters()))
