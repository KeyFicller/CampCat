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

## 最终技能 ID 的基线

这组 56 条冻结案例覆盖 Android 当前审核的五个技能。模型读取对话、起始页面、页面说明、导航边及候选脚本用途。应执行样本按最终脚本 ID 精确匹配，其他样本记录模型是否错误建议执行。这组数据用于同一技能图内的诊断。导航成功率和动作结果由设备测试独立验证。

Android JVM 测试直接用线上提示渲染器和 GBNF 导出评测请求。启动该权重的 llama-server 后，从仓库根目录运行以下命令。构建参数沿用 [Android 构建文档](../../android/README.md)。

```sh
CAMPCAT_TERMINAL_BENCHMARK_FIXTURES="$PWD/training_data/skill_routing" \
CAMPCAT_TERMINAL_BENCHMARK_OUTPUT=/tmp/campcat-terminal-prompts.jsonl \
  android/gradlew -p android :app:testDebugUnitTest --rerun-tasks \
  --tests 'com.campcat.edge.TerminalRoutingTest'
python3 misc/skill_routing/evaluate_terminal.py /tmp/campcat-terminal-prompts.jsonl \
  /tmp/campcat-terminal-predictions.jsonl --endpoint http://127.0.0.1:18242
```

2026-12-12 的基础权重结果和逐例错误见 [terminal-results.json](terminal-results.json)。Qwen3-0.6B 选对 0/35，错误建议执行 0/21，56 条里有 55 条请求澄清。Qwen3-1.7B 选对 24/35，另有 8/35 选错技能。21 条应澄清或不执行的请求中，1.7B 对 5 条建议执行。这轮尚未微调，也未覆盖整包留出。

### Qwen3-0.6B 最终技能微调

`train_terminal.py` 从已校验的 APK 提示导出读取同一套技能图和候选说明。它单独合成训练和开发用例，并按去除标点的用户末句检查与冻结集的重复。LoRA 只对输出 JSON 计算训练损失。

```sh
python3 misc/skill_routing/train_terminal.py --model /path/to/Qwen3-0.6B \
  --prompts /tmp/campcat-terminal-prompts.jsonl --output /tmp/campcat-terminal-training
```

用下文的 `align_gguf.py` 把 LoRA 合回 Qwen3-0.6B Q4_K_M，`--dense` 传入同一基础模型的 F16 GGUF。按 25 条开发案例的最终技能准确率选检查点，并以验证损失打破并列。正式前后测给 `evaluate_terminal.py` 加 `--selection-only`，使用 `terminal-frozen.json` 中同一组应选技能的样本。

针对「打开招募页」「打开图鉴」「招募一次」的混淆，用 `--focus --resume /tmp/campcat-terminal-training/adapter/0000120_adapters.safetensors --iters 60 --checkpoint-every 30 --learning-rate 0.00004` 继续训练，`--output` 使用新的目录。用同一开发集挑选版本。在总体准确率相同时，优先选择图鉴和招募样本准确率较高的版本。

同一批 35 条冻结样本上，基础模型选对 0 条，第一轮选对 26 条，针对性加训后选对 27 条。招募技能由第一轮的 3/9 提升到 9/9，另有 7 条其他意图被错选成招募。逐条选择和模型校验值见 [terminal-tuning-results.json](terminal-tuning-results.json)。

### 0.6B 和 1.7B 的难负例对照

`--expanded` 在原有 460 条样本上增加 132 组对照。每组保持对话背景和两个起始页一致，成对改变最后一句的意图，合计新增 528 条。样本涵盖打开招募页、查看图鉴、实际单抽、转去信件或战报，以及只询问、取消操作、仅限免费等条件。打开不同页面的请求也会作为招募技能的难负例。

两种模型都使用秩为 8 的 LoRA，先在原数据上训练 40 步，再从该检查点用 `--expanded` 训练 100 步。扩充阶段的学习率为 `0.00006`，批大小为 2。比较第 50 步和第 100 步在同一 25 条开发集上的结果，依次按总正确数、最弱技能正确数和验证损失选点。用相同 Q4_K_M 和推理配置，在原冻结集的 35 条应选技能样本上对照基础模型、40 步检查点和选中的扩充版。

两种模型均选中扩充阶段第 50 步。0.6B 从基础模型的 0/35 升至 40 步的 28/35，扩充阶段回落至 23/35。1.7B 从 24/35 升至 28/35，扩充阶段达到 34/35。1.7B 的「打开招募页」由 40 步的 0/7 提高至 6/7。完整预测、开发集和权重量化校验见 [terminal-hard-negatives-results.json](terminal-hard-negatives-results.json)。

### 招募对话加训与 200 条新留出

[新留出清单](terminal-dialogue-frozen.json) 固定了 200 条最终技能选择样本及其渲染提示。五个技能各有 40 条。120 条单轮请求加上 40 组共用前文和起始页的成对对话，其中 16 组区分仅打开招募页和实际单抽。生成器核对旧实验样本与新留出集的归一化用户末句，并独立生成 41 条开发样本。

加训从上一轮已选定的 1.7B LoRA 检查点继续，使用 160 组新对照和 384 条历史样本，保留对其他技能的训练覆盖。用第 24 步和第 48 步比较开发集准确率，以成对用例两边均正确的数量和验证损失打破并列。

```sh
python3 misc/skill_routing/terminal_dialogue_data.py \
  --prompts /tmp/campcat-terminal-prompts.jsonl --output /tmp/campcat-dialogue-data
python3 misc/skill_routing/train_terminal.py --model /path/to/Qwen3-1.7B \
  --prompts /tmp/campcat-terminal-prompts.jsonl --prepared-data /tmp/campcat-dialogue-data \
  --resume /path/to/previous-adapter.safetensors --output /tmp/campcat-dialogue-tuning \
  --learning-rate 0.00002 --iters 48 --checkpoint-every 24
python3 misc/skill_routing/evaluate_terminal.py /tmp/campcat-dialogue-data/heldout.jsonl \
  /tmp/campcat-dialogue-predictions.jsonl --endpoint http://127.0.0.1:18242 \
  --manifest training_data/skill_routing/terminal-dialogue-frozen.json --selection-only
```

开发集选中第 24 步。在同一新留出集上，未微调的 1.7B 选对 99/200，上一版微调模型选对 167/200，加训版选对 172/200。相对未微调权重累计提升 36.50 个百分点，本轮加训额外提升 2.50 个百分点。招募对照中两句均选对的组数从上一版的 3/16 增至 7/16。只浏览请求被错选为实际招募的次数由 4/16 增至 5/16，旧错例「那只进去看，不要抽」在两版微调模型都错选为实际招募。完整对照见 [terminal-dialogue-results.json](terminal-dialogue-results.json)。

### 思考模式对照

同一加训后的 1.7B Q4_K_M 权重和 200 条冻结样本有三种评测配置。非思考配置预填空思考段。标准思考配置按 Qwen3 模板保留助手起始标记，让模型自行开始思考。带提示的配置在思考段开头加入一句判断提醒。两种思考配置先生成最多 128 个 token，再使用同一 JSON 语法生成最终技能决定。模型直接结束或输出决定时，重新使用非思考提示完成受约束解码。评测只保存最终决定、思考生成状态和计时。

```sh
python3 misc/skill_routing/evaluate_terminal_thinking.py /tmp/campcat-dialogue-data/heldout.jsonl \
  /tmp/campcat-dialogue-thinking.json --endpoint http://127.0.0.1:18242 \
  --manifest training_data/skill_routing/terminal-dialogue-frozen.json --workers 8 --thinking-tokens 128
```

非思考配置选对 172/200。标准思考配置在 200 条样本中均未自行生成思考，回退后逐条预测与非思考配置一致。带判断提示的配置在 200 条均生成思考，其中 65 条达到 128 token 上限，最终选对 165/200。「那只进去看，不要抽」改选为打开招募页。新留出集的 16 条只浏览对照中，三种配置都误选实际招募 5 次。逐条对照见 [terminal-dialogue-thinking-results.json](terminal-dialogue-thinking-results.json)。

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

## 对齐 APK 后的扩集实验

重导基线和旧微调版的 GGUF 都缺少 `qwen3.rope.freq_base`。Transformers 将原始配置里的 `rope_theta` 读成了 `rope_parameters.rope_theta`，旧版转换器只读取顶层字段。原 APK 的推理基频为 1,000,000，重导模型回落到 10,000。用同一个重导基线，通过 llama-server 的 `--rope-freq-base 1000000` 单独测量基频的影响。该消融保留了重导模型的张量和值。

对齐后的候选直接继承已验收 APK GGUF 的元数据、输入嵌入、独立输出头和逐张量量化类型。对每个 LoRA 更新的矩阵，从高精度权重计算增量，使用 APK 中对应的量化类型写回原来的位置。其他张量的量化字节保持一致。该合并路径保留了 APK 的 RoPE 配置，也适用于旧适配器的开发集对照。

新增训练数据单独生成。生成器只使用训练可见的候选，核对与冻结样本的重复以及整包留出隔离。开发集和两个留出集仍使用原来的输入、标签、候选顺序和推理协议。

```sh
python3 misc/skill_routing/augment_train.py --output extra-train.jsonl
python misc/skill_routing/train.py \
  --model /path/to/Qwen3-1.7B-with-independent-output-head \
  --adapter larger-adapter --extra-train extra-train.jsonl \
  --iters 240 --batch-size 3 --learning-rate 0.00005 --checkpoint-every 80
python misc/skill_routing/align_gguf.py --apk BASELINE.gguf \
  --dense /path/to/qwen3-f16.gguf --adapter larger-adapter/0000080_adapters.safetensors \
  --ggml-library /path/to/libggml-base.dylib --strength 0.5 --output aligned-80.gguf
```

训练用的 safetensors 保留了输入、输出两份原始张量，并把配置里的 `tie_word_embeddings` 设为 `false`。检查点均按同一增量强度合并。在冻结开发集上比选时，优先满足选包准确率提高、误执行率不增加、澄清准确率不下降，然后按准确率和误执行率比较。对选定版本仅运行一次冻结留出集。

扩集增加 3,294 条训练样本，训练池由 818 条增至 4,112 条。开发集选中了第 240 步、适配器增量强度 0.5 的候选。该文件的 84 个适配器目标张量重新量化，227 个其他张量与 APK 逐字节相同，所有张量的名称、形状和量化类型一致。

只修正旧重导基线的 RoPE 基频后，常规留出的选包准确率由 62/140（44.29%）回到 105/140（75.00%），误执行由 58/168 降至 16/168。在每类取 24 条的 72 条补充诊断中，再恢复 APK 输入、输出张量后，选包由 17/24 变为 16/24，误执行均为 3/48。

扩集并对齐的微调模型相对现有 APK，在常规留出上选对由 103/140 增至 105/140，误执行由 16/168 增至 17/168。五项整包留出中选对同为 30/40，误执行由 6/30 降至 0/30。两组合计选对由 133/180 增至 135/180，误执行由 22/198 降至 17/198。常规留出仍超过原 APK 的误执行门槛。详见 [alignment-results.json](alignment-results.json)。

## 技能图上下文与难例微调

[graph-frozen.json](graph-frozen.json) 冻结了技能图和新一轮对话。图通过 `misc/skill_routing/dump_graph.cpp` 导出，与 Android JNI 复用同一个解析入口。模型读取技能库的页面说明、编号候选的单步边和最多四条参考边。留出对话包含跨轮序号指代、引用和撤销、选择不明确、仅解释页面、越过脚本能力和当前页无直达路径。训练和开发只使用训练可见的技能作为编号候选。APK 当前只批准执行打开个人战报。

新增图对话分为 264 条训练、130 条开发、299 条常规留出和 63 条整包留出。基础模型做摘要与图说明消融。DeepSeek V4 Pro 接收同一份图说明及候选编号，使用低档思考和 JSON 输出。教师和 APK 图版都在训练分区推理一次。只加权教师符合冻结标签、APK 图版出错的训练样本。额外保留原训练集用于回放。开发集用于选检查点，两组留出集用于最终复测。

```sh
manifest=training_data/skill_routing/graph-frozen.json
python3 misc/skill_routing/evaluate.py --manifest "$manifest" --output apk-graph.jsonl \
  --split train dev test test_new_skill
python3 misc/skill_routing/evaluate.py --manifest "$manifest" --summary-only \
  --output apk-summary.jsonl --split dev test test_new_skill
python3 misc/skill_routing/evaluate.py --manifest "$manifest" --deepseek-pro-env /path/to/deepseek.env \
  --output teacher.jsonl --split train dev test test_new_skill
python misc/skill_routing/train.py --manifest "$manifest" --model /path/to/Qwen3-1.7B-with-independent-output-head \
  --adapter graph-adapter --resume larger-adapter/0000240_adapters.safetensors \
  --replay-manifest training_data/skill_routing/frozen.json --mine apk-graph.jsonl teacher.jsonl \
  --iters 96 --batch-size 2 --learning-rate 0.00004 --checkpoint-every 32
```

使用上文的 APK 对齐脚本分别合并第 32、64、96 步的检查点，增量强度统一为 0.75。量化后用同一服务参数逐个跑开发集，使用 `pick_checkpoint.py --cases training_data/skill_routing/graph-cases.jsonl --apk apk-summary.jsonl` 对开发决策排序。评测记录的误执行表示应澄清或无匹配时给出执行建议，选错技能单独计数。两项都在脚本实际执行之前测量。

2026-12-11 的图对照结果见 [graph-results.json](graph-results.json)。94 条教师符合标签、基础模型判断有误的训练样本各加权三次。第 32 步与第 64 步的开发集选包、误执行及澄清指标相同，按候选顺序选中第 32 步。选定的 GGUF 与 APK 逐一核对了 311 个张量，84 个 LoRA 目标张量更新，227 个其他张量的字节及模型元数据保持一致。

两组留出合计 362 条。原 APK 的摘要输入选对 82/163，误执行 62/199。相同原权重加入图说明后，选对 107/163，误执行 98/199。难例微调并使用同一份图说明后，选对 111/163，误执行 0/199。同图微调的选包增益为 2.45 个百分点，按意图组配对重采样的 95% 区间为 −6.08 至 +10.23 个百分点。应执行时选错技能由 53 条降至 30 条，应执行却未选技能由 3 条升至 22 条。

常规留出上，图版微调相对同图原权重由 87/133 提升至 101/133。整包留出由 20/30 降至 10/30，另外 20 条应执行请求被判为需要澄清。DeepSeek V4 Pro 在两组留出合计选对 163/163，误执行 12/199。微调版距该对照的选包准确率仍差 31.90 个百分点，尚未达到替换 APK 权重的门槛。技能图接入和个人战报从聊天到执行的流程另在 MuMu 验证。

## 对话选项与目标页微调

[target-frozen.json](target-frozen.json) 在训练和模型评测之前冻结。751 条训练样本有 372 组完整的正负对话对。同组使用相同的图、候选排列和已显示选项，只改用户最后一句。训练目标同时记录目标页 ID 与对话序位。样本包括明确的打开请求、排除后选另一项、正反序位、拒绝或暂缓操作、只问用法、要求控件动作及换页后无法直达。候选排列与对话选项顺序独立。169 条开发集用于选择检查点。新留出共 290 条，含 121 条整包留出，五项整包技能没有作为训练或开发的执行候选或对话选项。

评测用当前 APK 的原 GGUF 和原图提示做基线。另在整包留出上用同一份 GGUF 配合新的目标页协议，单独观测改协议的影响。微调版与 DeepSeek V4 Pro 使用相同的选项绑定、页面说明和目标页协议。评测记录经过候选校验的执行建议，并单独记录被拦下的越界请求。游戏手势不在这项盲测中运行。

```sh
manifest=training_data/skill_routing/target-frozen.json
python misc/skill_routing/train.py --manifest "$manifest" \
  --model /path/to/Qwen3-1.7B-with-independent-output-head --adapter target-adapter \
  --iters 192 --batch-size 2 --learning-rate 0.00009 --checkpoint-every 64
llama-server -m APK-BASE.gguf --port 18242 -ngl 99 -c 8192 -np 4 -t 4 -b 512 -ub 256 --no-warmup
python3 misc/skill_routing/evaluate.py --manifest "$manifest" --cache-prompt \
  --output apk.jsonl --split dev test test_new_skill
python3 misc/skill_routing/evaluate.py --manifest "$manifest" --target-page \
  --deepseek-pro-env /path/to/deepseek.env --output teacher.jsonl --split test test_new_skill
```

第 64、128、192 步都按上文 APK 对齐方式合并，增量强度为 1。使用同样的本地推理参数，加 `--target-page --cache-prompt --split dev` 跑开发集。用 `pick_checkpoint.py --cases training_data/skill_routing/target-cases.jsonl --apk apk.jsonl` 确定唯一检查点后，用 `--target-page --cache-prompt --split test test_new_skill` 跑冻结盲测。

第 192 步在开发集选对 71/84，误执行 0/85，澄清正确 13/14。它在三项候选中选包准确率最高，较 APK 少正确澄清一条，因此按开发集排序的回退规则选作实验候选。量化文件的 84 个适配器目标张量更新，227 个其他张量及模型元数据逐字节保持一致。

整包留出上，当前 APK 选对 34/60，并误执行 8/61。目标页微调选对 57/60，并误执行 2/61。选包提高 38.33 个百分点，误执行降低 9.84 个百分点。其中依赖上下文选项的目标页准确率由 24/50 升至 47/50，直接点名的两版都是 10/10。DeepSeek V4 Pro 在相同目标页协议下选对 60/60，误执行 1/61。

常规留出上，选包由 44/84 提升至 65/84，误执行由 0/85 增至 13/85。两组留出合计 24 条应澄清的请求均被微调版误判，其中 15 条给出了执行建议。实验权重尚未达到替换现有 APK 的要求。

整包消融中，原权重配合目标页协议选对 56/60，误执行 16/61。相同协议下，微调额外选对 1 条，减少了 14 条误执行。新增的正确选包主要来自目标页协议和对话选项绑定。完整分组、混淆项及配对置信区间见 [target-results.json](target-results.json)。

## 非思考技能选择的可验证奖励

[terminal-reward-frozen.json](terminal-reward-frozen.json) 在训练前记录了技能图、新样本、APK JSON 输入和字母选项输入的哈希。新留出共 125 条，其中 100 条要求选最终技能，20 条应返回无匹配，5 条应澄清。五个技能各 20 条。测试包含 20 组成对对话，每对使用相同的上一轮回复并改变用户最后一句。训练、开发和两套留出按归一化的用户末轮核对无重合。

模型基线是上一轮在 200 条留出选对 172 条的 Qwen3-1.7B 微调候选。两版奖励训练都从它对应的 LoRA 检查点继续，推理关闭思考并使用同一 llama.cpp 配置。让选对最终结果得 1 分、误选实际招募得 −1 分、其余错误得 0 分。所有七种输出都有可计算的奖励，训练直接计算经 KL 正则约束的目标策略。在 JSON 版中，概率来自原输出的规范分词路径，各分叉只对允许的下一步归一化。两版推理均用实际约束语法，JSON 版保留原有图描述和输出格式。

```sh
python3 misc/skill_routing/terminal_reward.py --prompts /path/to/APK-prompts.jsonl \
  --old-dialogue-data /path/to/terminal-dialogue-data --output reward-data
python misc/skill_routing/train_terminal_reward.py --model /path/to/aligned-hf \
  --data reward-data/train-choice.jsonl --resume /path/to/dialogue-adapter.safetensors \
  --output reward-choice --steps 96 --checkpoint-every 32
python misc/skill_routing/train_terminal_json_reward.py --model /path/to/aligned-hf \
  --data reward-data/train-choice.jsonl --prompts /path/to/APK-prompts.jsonl \
  --resume /path/to/dialogue-adapter.safetensors --output reward-json
```

把检查点按 APK 的逐张量 Q4_K_M 类型合并，再用 62 条开发对话选择检查点。选包准确率以有唯一明确技能的样本为分母。应澄清或无匹配时选了可执行技能，计为误执行建议。只要求打开招募页却选了实际招募单独计数。旧的 200 条全都有明确技能。

字母选项实验结果见 [terminal-reward-results.json](terminal-reward-results.json)。旧 200 条上，相同字母提示的微调前后由 34/200 提高至 166/200。原 JSON 候选为 172/200。实际招募 40 条中，原 JSON 选对 37 条，字母奖励版选对 18 条。新留出中，原 JSON 选对 78/100，相同字母提示的微调前后为 12/100 与 87/100。相同字母提示下，该停下却推荐技能为 11/25 与 18/25，原 JSON 版本为 24/25。两套留出里，「只看招募页」误选实际招募从 5/16 和 5/10 都降为 0。

用同一 llama.cpp 服务分别加载基线和合并后的模型。原 JSON 直接传入渲染后的冻结提示，示例对照使用 `--json-prompt examples`。字母实验传入对应的 `*-choice.jsonl`，仍以解析后的技能 ID 计分。

```sh
python3 misc/skill_routing/evaluate_terminal_reward.py reward-data/fresh-source.jsonl reward-json-results.jsonl \
  --endpoint http://127.0.0.1:18261
python3 misc/skill_routing/evaluate_terminal_reward.py reward-data/fresh-source.jsonl prompt-only-results.jsonl \
  --endpoint http://127.0.0.1:18261 --json-prompt examples
```

保留 JSON 的实验见 [terminal-json-reward-results.json](terminal-json-reward-results.json)。原 JSON 端侧候选在旧留出选对 172/200，在新留出的明确技能中选对 78/100，并对 24/25 条应澄清或无匹配的请求给出执行建议。

仅补充规则和七个短例子，旧留出选对增至 185/200（92.50%，+6.50 个百分点），新留出增至 89/100（89.00%，+11.00 个百分点）。新留出的误执行建议为 22/25。「只看」误选实际招募在旧留出由 5/16 降至 1/16，新留出由 5/10 降至 2/10。

相同原 JSON 提示下，第 48 步的奖励版经开发集选中。在两套留出分别选对 151/200 和 71/100，较原候选下降 10.50 和 7.00 个百分点。新留出的误执行建议降至 14/25。旧留出的邮件和战报分别由 36/40、32/40 降至 14/40、24/40。开发集中奖励版加入短例子的选包由 36/41 降到 35/41，按开发集排序未将组合送入留出评测。

## 95% 选包验收

本轮只评估最终技能选择，图说明、当前页、候选技能和对话仍进入 Qwen3-1.7B Q4_K_M。关闭思考，冻结模型权重。用 664 条训练请求拟合七分类线性头，类别为五个技能 ID、澄清和无匹配。分类头读取当前用户末尾和空思考前缀末尾的两个隐藏状态，按类别反频率加权拟合。训练和评估都从同一量化文件提取特征。开发集选择了两个隐藏状态拼接的线性头与 0.4 正则系数。

单独训练分类头在 62 条开发集的明确请求选对 41/41，应停下时推荐执行 3/21。新建的第一份 [200 条验收集](terminal-acceptance-frozen.json) 上，模型选对 136/160，其中直接请求 100/100，多轮请求 36/60。已验证场景说明了为什么需要单独衡量跨轮指代。

参考方案从助手上轮选项中还原明确的序号指代或用户直接引用的目标。它再把技能选择交给同一个线性头。明确要求停在页面的请求只在页面类技能间选择。原有执行脚本和导航过程不参与评分。另冻结一份 [170 条跨轮回归集](terminal-reference-frozen.json) 检查这些输入变换，再冻结 [最终 170 条留出](terminal-reference-final-frozen.json) 评估锁定后的方案。最终留出包含 60 条直接请求、40 条序号指代、40 条明确引用目标以及 30 条应澄清或不选的请求。

```sh
clang++ -std=c++17 -O2 -I /path/to/llama.cpp/include -I /path/to/llama.cpp/ggml/include \
  -L /path/to/llama-build/bin -Wl,-rpath,/path/to/llama-build/bin -lllama \
  misc/skill_routing/extract_terminal_features.cpp -o extract-terminal-features
python misc/skill_routing/terminal_acceptance_head.py --model /path/to/dialogue-Q4_K_M.gguf \
  --extractor ./extract-terminal-features train --prompts /path/to/APK-prompts.jsonl \
  --data /path/to/train-choice.jsonl --output skill-head.npz
python misc/skill_routing/terminal_acceptance_head.py --model /path/to/dialogue-Q4_K_M.gguf \
  --extractor ./extract-terminal-features score --head skill-head.npz --resolve-references \
  --data /path/to/final-prompts.jsonl --manifest training_data/skill_routing/terminal-reference-final-frozen.json \
  --output final-predictions.jsonl
```

分类头的开发和留出对照见 [terminal-acceptance-head-results.json](terminal-acceptance-head-results.json)。最终方案结果及逐条预测见 [terminal-reference-results.json](terminal-reference-results.json)。在锁定后首次运行的最终留出上，明确技能选对 136/140（97.14%），所有判断合计 162/170（95.29%）。直接请求为 58/60，序号指代为 38/40，明确引用目标为 40/40。30 条应澄清或不选的请求中 4 条给出了执行建议。

四组已查看过的回归数据分别是 198/200（99.00%）、97/100（97.00%）、158/160（98.75%）、139/140（99.29%）。原 200 条上短例子基线为 185/200，最终流程额外选对 13 条。分类头可将岭回归系数等价折叠为约 129 KiB 的线性权重文件，已核对折叠前后在 525 条样本上的决策完全一致。

## 0.6B 端侧 CPU 对照

两个模型使用相同的图提示、对话指代规则、七分类定义和 664 条分类头训练数据。0.6B 对基础权重与已有的两份微调权重分别训练线性分类头，只用 62 条开发数据选模型。选定基础 Q4_K_M 权重后，在 1.7B 已使用的最终 170 条冻结集上评估一次。用例、选包和误执行建议的口径沿用 95% 验收。

CPU 测试使用 APK 构建产出的 llama.cpp ARM64 CPU 静态库。在同一个两虚拟核的 MuMu 中以两个线程、64 token 批次分别处理两条相同请求。每条请求启动一个原生进程，包含模型加载和提示处理。全留出准确率使用桌面 llama.cpp 提取的量化模型特征，CPU 测试同时保留两条设备样本的最终选择。

最终冻结集上，0.6B 选对 124/140（88.57%），1.7B 选对 136/140（97.14%）。应澄清或不选时给出执行建议的次数分别为 6/30 和 4/30。明确请求中的主要差距来自直接请求，分别选对 47/60 和 58/60。

MuMu 的两次配对测试中，0.6B 和 1.7B 对单轮战报请求分别耗时 39.7 秒和 162.6 秒，对多轮招募页浏览请求分别耗时 42.7 秒和 117.9 秒。0.6B 的累计 CPU 时间少 54–63%，峰值进程 RSS 约 802 MiB。两者都选对单轮战报，0.6B 在多轮样本上选错成战报。完整记录见 [terminal-qwen06-device-results.json](terminal-qwen06-device-results.json)。
