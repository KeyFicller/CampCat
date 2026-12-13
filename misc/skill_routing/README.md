# 技能路由训练

当前 Android 交付流程为 **准备数据 → LoRA 监督微调（SFT）→ 合入 GGUF → 冻结模型训练线性分类头 → 留出验收 → 导出 Android 资源**。强化学习（RL）是可选实验，交付版没有用 RL 更新权重。

从仓库根目录用 `python3 -m misc.skill_routing.<目录>.<模块>` 运行。MLX 训练环境使用 Apple Silicon、Python 3.12 和 [requirements.txt](requirements.txt)。[数据说明](../../training_data/skill_routing/README.md) 包含导出提示、生成数据、训练分类头和验收的完整命令。

| 目录 | 从哪里读起 | 输入与输出 |
| --- | --- | --- |
| [data/](data/) | [io.py](data/io.py) 校验冻结数据，[samples.py](data/samples.py) 合成基础样本 | Android 提示经 [dialogue.py](data/dialogue.py) 生成 SFT 对话，经 [choices.py](data/choices.py) 生成分类头和 RL 共用的七选一数据。[holdout.py](data/holdout.py) 单独生成最终留出 |
| [model/](model/) | [loader.py](model/loader.py) 的 `load_model` 加载 MLX 模型和分词器，`load_policy` 另恢复 LoRA | [align_gguf.py](model/align_gguf.py) 把适配器合入 GGUF。[extract_features.cpp](model/extract_features.cpp) 用 llama.cpp 加载 GGUF，读取两个位置的隐藏状态 |
| [sft/](sft/) | [train.py](sft/train.py) 中的 `TerminalDataset` 和 `train_model` | 对目标 JSON 计算损失，输出 LoRA 检查点 |
| [rl/](rl/) | [choice.py](rl/choice.py) 优化单字母动作，[json_policy.py](rl/json_policy.py) 优化 JSON 动作 | 两种实验都从 SFT 适配器开始，用七个动作的明确奖励和 KL 正则更新 LoRA |
| [head/](head/) | [classifier.py](head/classifier.py) 的 `fit` 和 `predict`，[reference.py](head/reference.py) 处理对话指代 | 在冻结的 GGUF 特征上拟合线性分类头，输出 NPZ。用 `score` 子命令验收 |
| [evaluation/](evaluation/) | [skills.py](evaluation/skills.py) 评测技能，[policy.py](evaluation/policy.py) 评测策略 | 另含开发集选点、思考模式及分类头对照 |
| [export/](export/) | [android.py](export/android.py) | 按交付清单校验分类头和指代规则，导出 [Android 打包](../../android/README.md#带分类头的端侧内测版) 所需的二进制文件 |
| [legacy/](legacy/) | 早期候选排序、技能图和目标页实验 | 当前交付不依赖这些模块。复现旧实验需从对应 Git 版本恢复历史数据 |

## SFT 入口

沿用[数据准备](../../training_data/skill_routing/README.md#生成训练输入)中的 `$work`。先训练基础样本，再以 `--resume` 指定上阶段的检查点。第二阶段使用 `--expanded`，第三阶段使用 `--prepared-data "$work/dialogue"`。每阶段使用新的输出目录。

```sh
python3 -m misc.skill_routing.sft.train --model /path/to/Qwen3-1.7B \
  --prompts "$work/prompts.jsonl" --output "$work/base" --iters 40 --checkpoint-every 40
```

## 可选的 RL 对照

下面两条命令各自读取同一份 SFT 检查点。适配器旁需有 `adapter_config.json`。JSON 版本还需要原始提示来重建上下文。

```sh
python3 -m misc.skill_routing.rl.choice --model /path/to/Qwen3-1.7B \
  --resume /path/to/dialogue-adapter.safetensors --data "$work/reward/train-choice.jsonl" \
  --output "$work/rl-choice"
python3 -m misc.skill_routing.rl.json_policy --model /path/to/Qwen3-1.7B \
  --resume /path/to/dialogue-adapter.safetensors --data "$work/reward/train-choice.jsonl" \
  --prompts "$work/prompts.jsonl" --output "$work/rl-json"
```
