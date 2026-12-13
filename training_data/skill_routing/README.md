# Android 技能选择训练数据

交付版本使用对话微调的 Qwen3-1.7B Q4_K_M 和七分类线性头。五个技能之外的两个类别为澄清和无匹配。模型、适配器和分类头权重在目录外保存。[交付清单](delivery.json) 记录已验收的模型、分类头、指代规则和最终留出清单的 SHA-256。

- `graph-sanguo.json` 和 `terminal-cases.jsonl` 用于导出 Android 提示。训练脚本通过 `terminal-frozen.json` 核验文件与提示。
- `terminal-dialogue` 和 `terminal-reward` 的用例及清单用于生成训练数据时核对留出集，避免训练数据与评测请求重复。
- `terminal-acceptance-cases.jsonl` 和 `terminal-reference-cases.jsonl` 用于生成最终留出集时排查重复请求。
- [最终留出集](terminal-reference-final-cases.jsonl) 共 170 条，仅用于验收。交付版本选对 136/140 条明确请求，30 条应澄清或不选的请求中有 4 条给出了执行建议。

代码分工和 SFT、RL 命令见[训练脚本说明](../../misc/skill_routing/README.md)。

## 生成训练输入

在仓库根目录运行。生成文件放入新建的临时目录。Android 构建环境见 [Android 文档](../../android/README.md)。

```sh
work=$(mktemp -d)
CAMPCAT_TERMINAL_BENCHMARK_FIXTURES="$PWD/training_data/skill_routing" \
CAMPCAT_TERMINAL_BENCHMARK_OUTPUT="$work/prompts.jsonl" \
  android/gradlew -p android :app:testDebugUnitTest --rerun-tasks \
  --tests 'com.campcat.edge.TerminalRoutingTest'
python3 -m misc.skill_routing.data.dialogue --prompts "$work/prompts.jsonl" --output "$work/dialogue"
python3 -m misc.skill_routing.data.choices --prompts "$work/prompts.jsonl" \
  --old-dialogue-data "$work/dialogue" --output "$work/reward"
python3 -m misc.skill_routing.data.holdout --prompts "$work/prompts.jsonl" \
  --development "$work/reward/train-choice.jsonl" "$work/reward/dev-choice.jsonl" --output "$work/final.jsonl"
```

1.7B 对话模型使用秩为 8 的 LoRA。用 `python3 -m misc.skill_routing.sft.train` 先训练 40 步，再用 `--expanded` 和学习率 0.00006 继续训练，取第 50 步。随后用 `--prepared-data "$work/dialogue"` 和学习率 0.00002 继续训练，取第 24 步。将适配器合入模型并量化为 Q4_K_M 后，固定权重训练分类头。

## 分类头训练和验收

分类头用 664 条请求训练，62 条开发请求用于选型。训练和验收使用同一份 GGUF。

```sh
clang++ -std=c++17 -O2 -I /path/to/llama.cpp/include -I /path/to/llama.cpp/ggml/include \
  -L /path/to/llama-build/bin -Wl,-rpath,/path/to/llama-build/bin -lllama \
  misc/skill_routing/model/extract_features.cpp -o "$work/extract-terminal-features"
python3 -m misc.skill_routing.head.classifier --model /path/to/dialogue-Q4_K_M.gguf \
  --extractor "$work/extract-terminal-features" train --prompts "$work/prompts.jsonl" \
  --data "$work/reward/train-choice.jsonl" --output "$work/skill-head.npz"
python3 -m misc.skill_routing.head.classifier --model /path/to/dialogue-Q4_K_M.gguf \
  --extractor "$work/extract-terminal-features" score --head "$work/skill-head.npz" --resolve-references \
  --data "$work/final.jsonl" --manifest training_data/skill_routing/terminal-reference-final-frozen.json \
  --output "$work/final-predictions.jsonl"
```

[Android 导出与打包](../../android/README.md#带分类头的端侧内测版) 只接受与交付清单一致的分类头和规则。早期实验脚本所需的旧数据和报告可从 Git 历史恢复。
