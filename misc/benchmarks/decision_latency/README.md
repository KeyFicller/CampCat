# Decision latency benchmark

Measures end-to-end latency for one identical binary decision across Jev, DeepSeek, and OpenAI
(via `KeyFicller/sign-in-with-chatgpt-devkit`), including thinking / no-thinking variants.

Run from the repository root with the repo's `.venv`:

```bash
.venv/bin/python misc/benchmarks/decision_latency/bench_decision.py  # interleaved serial decisions, 10 samples each
.venv/bin/python misc/benchmarks/decision_latency/bench_async.py     # 40 requests, one every 50 ms, per mode
```

## Same test for every provider

Every mode receives the same input:

- Image: `reversed_ui_resources/ui--08998-e989217b--jpg.png`, padded to the same 280x280 PNG bytes
  used by Jev's probe (`BENCH_IMAGE` overrides the source image).
- System rule: `你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。`
- Question: `这张图是游戏界面的前景 UI 元素吗？只回答「是」或「否」一个字。`

Modes (`harness.py`):

| Mode | Provider config | Thinking |
|---|---|---|
| `jev` | `typesafe/jev-1.16-20261216` System One (`noul` probability, `>= 0.5` = 是) | none — single-pass, API exposes no reasoning switch |
| `deepseek-thinking` | `deepseek-flash`, `thinking: {"type": "enabled"}` | on |
| `deepseek-nothinking` | `deepseek-flash`, `thinking: {"type": "disabled"}` | off |
| `openai-thinking` | `gpt-6-luna`, `reasoning.effort: "high"` | on |
| `openai-nothinking` | `gpt-6-luna`, `reasoning.effort: "none"` | off |

`decision_ms` is when the answer itself arrives: total request time for Jev, first content delta
for DeepSeek, first `response.output_text.delta` for OpenAI. When thinking is on, DeepSeek streams
reasoning first (`first_token_ms` is earlier than `decision_ms`); OpenAI's reasoning tokens are not
streamed as text unless requested, so its decision time follows the thinking phase.

OpenAI's previous default model, `gpt-6.3-astra`, only accepts reasoning effort `low` to `max`
(`none` is rejected), so this benchmark uses `gpt-6-luna`, which accepts both `none` and `high`.
Override with `CHATGPT_MODEL`.

## Setup

- `.env`: `OPENROUTER_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY`
  (the current `.env` points `OPENAI_BASE_URL` at DeepSeek, model `deepseek-flash`).
- Jev uses `misc/data_cleaning/jev_ui_probe.py`; the benchmark calls the System One endpoint
  directly with the shared image and question (it no longer pulls the Langfuse prompt).
- OpenAI needs the built `@siwc/local` package (`SIWC_LOCAL`, default
  `/tmp/siwc-devkit/packages/local/dist/index.js`) and a signed-in ChatGPT connection. The first
  run needs `node misc/benchmarks/decision_latency/signin_openai.mjs`; credentials are stored under
  `~/.config/<SIWC_APP_ID>`. `SIWC_APP_ID` defaults to `learnopengl.shader-editor` (the existing
  local connection); set `SIWC_APP_ID` and `SIWC_KEYCHAIN_ACCOUNT` to use another one.
- In this benchmark OpenAI's token is loaded once through the DevKit's `ConnectionStore` /
  `refreshConnection`, then the Responses API is called directly (the DevKit's text wrapper does
  not accept image input or `reasoning.effort`). This keeps local keychain I/O out of each sample.

## Recorded results

Measured 2026-12-29 from one machine against live endpoints. All modes answered `否` on every
sample (Jev scored 0.03–0.04).

### Serial interleaved decisions, 10 samples each (`results/bench_decision_results.json`)

| Mode | Median | p90 | Min–max |
|---|---:|---:|---:|
| DeepSeek no-thinking | 370 ms | 420 ms | 301–443 ms |
| Jev (single-pass) | 863 ms | 1591 ms | 495–2166 ms |
| DeepSeek thinking | 1355 ms | 2474 ms | 1133–2677 ms |
| OpenAI thinking (`high`) | 2341 ms | 3261 ms | 1710–3451 ms |
| OpenAI no-thinking (`none`) | 2909 ms | 3563 ms | 1287–4388 ms |

DeepSeek's thinking variant reaches its first reasoning token at a median 397 ms, then its answer
at 1355 ms. OpenAI's no-thinking and thinking samples overlap heavily on this short task; in the
burst run below thinking is slower.

### 50 ms interval async burst, 40 requests per mode (`results/bench_async_results.json`)

| Mode | Median | p90 | Max | OK / errors |
|---|---:|---:|---:|---:|
| DeepSeek no-thinking | 400 ms | 722 ms | 1132 ms | 40 / 0 |
| Jev (single-pass) | 1254 ms | 2832 ms | 5437 ms | 40 / 0 |
| DeepSeek thinking | 1345 ms | 1728 ms | 3444 ms | 40 / 0 |
| OpenAI no-thinking (`none`) | 2118 ms | 3705 ms | 4986 ms | 40 / 0 |
| OpenAI thinking (`high`) | 3274 ms | 5348 ms | 6755 ms | 40 / 0 |

Sequential baselines (4 samples each) are stored alongside the burst rows in the same JSON file.
