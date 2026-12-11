# CampCat 技能选择数据

技能候选来自 CampCat-Packs 的 `166ef04f0d13ed3093354fb376bdd839ee5dcf92`。目录中 19 项只打开页面，另外记录招募脚本在冷却时花 300 铜钱的副作用。后者在构造候选前排除。研究目录供离线选包评测，Android 安装包中的已审核执行列表由应用管理。

`misc/skill_routing/generate.py` 用中文意图种子、别名和对话模式合成案例。常规留出用新的表达和会话模式。整包留出包含精彩活动、任务、内政特性、演武和同盟俸禄五项，在训练和开发集的候选列表中均不可见。每条案例记录起始页、对话、候选顺序、预期决策和被预过滤的有副作用技能。训练标签把技能名映射为当次候选编号。排序由固定随机种子确定。

`frozen.json` 记录整个数据文件和目录的 SHA-256，也保存实验用的 APK 提示。先冻结，再跑基础模型。训练仅使用 train，使用 dev 计算验证损失。test 和 test_new_skill 用于同一口径的前后测。

## 核验数据

在仓库根目录运行。提供技能库路径时，也会核对脚本结构和目标锚点资源。

```sh
python3 misc/skill_routing/check_data.py --packs /path/to/CampCat-Packs
python3 misc/skill_routing/generate.py --output /tmp/campcat-routing-cases.jsonl
cmp /tmp/campcat-routing-cases.jsonl training_data/skill_routing/cases.jsonl
```

## 复现实验

启动固定版本的 llama.cpp `a7a98e0fffed794396b3fbad4dcdbbc184963645`。两次评测均用 Q4_K_M、相同候选顺序、逐条加载的 JSON 语法、温度 0、96 个输出 token。使用原 APK 同一份基础 GGUF，SHA-256 为 `d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5`。

```sh
llama-server -m BASELINE.gguf --port 18242 -ngl 99 -c 8192 -np 4 -t 4 -b 256 -ub 64 --no-warmup
python3 misc/skill_routing/evaluate.py --output baseline.jsonl --split dev test test_new_skill
```

使用 Apple Silicon、Python 3.12 和 `misc/skill_routing/requirements.txt` 中的运行环境。模型路径指向 Qwen3-1.7B 的原始 safetensors 权重。

```sh
python misc/skill_routing/train.py --model /path/to/Qwen3-1.7B --adapter adapter
python -m mlx_lm.fuse --model /path/to/Qwen3-1.7B --adapter-path adapter --save-path fused
python /path/to/llama.cpp/convert_hf_to_gguf.py fused --outfile fused-f16.gguf --outtype f16
llama-quantize fused-f16.gguf campcat-Q4_K_M.gguf Q4_K_M
```

关闭基础模型服务，按同样参数启动微调 GGUF 服务，再运行下列命令。逐条结果包含原始输出、按候选映射回的技能名及预期标签。

```sh
python3 misc/skill_routing/evaluate.py --output fine_tuned.jsonl --split dev test test_new_skill
python3 misc/skill_routing/evaluate.py --compare baseline.jsonl fine_tuned.jsonl > comparison.json
```

原 APK 的 GGUF 有独立的 `output.weight`，MLX 导出的模型使用共享词嵌入。为了测量 LoRA 贡献，另用同一份原始权重经 MLX、F16 GGUF 和 Q4_K_M 导出未微调对照。对照与微调版的 310 个张量名称、形状、量化类型一致。启动相同的 llama.cpp 服务，用 `reference-Q4_K_M.gguf` 评测两组留出集。

```sh
python misc/skill_routing/export_reference.py --model /path/to/Qwen3-1.7B --output reference-hf
python /path/to/llama.cpp/convert_hf_to_gguf.py reference-hf --outfile reference-f16.gguf --outtype f16
llama-quantize reference-f16.gguf reference-Q4_K_M.gguf Q4_K_M
python3 misc/skill_routing/evaluate.py --output matched_baseline.jsonl
python3 misc/skill_routing/evaluate.py --compare matched_baseline.jsonl fine_tuned.jsonl > matched-comparison.json
```

选包准确率以应执行样本为分母。误执行率以应澄清和无匹配样本为分母，单独另报应执行样本中选错技能的比例和合计错误执行建议的比例。置信区间按意图组做配对重采样。评测在开发机上用真实量化模型计算选包决策，结果衡量合成对话上的决策表现，运行过程中没有向游戏发出手势。

2026-12-11 的实际结果见 [results.json](results.json)。常规留出有 308 条，其中 140 条应执行、168 条应澄清或无匹配。同导出链的未微调对照到 LoRA 的准确率从 44.29% 升到 66.43%，误执行率从 34.52% 降到 23.81%。以实际 APK 为基线，准确率从 73.57% 降到 66.43%，误执行率从 9.52% 升到 23.81%。此 LoRA 检查点未达到替换 APK 权重的门槛。
