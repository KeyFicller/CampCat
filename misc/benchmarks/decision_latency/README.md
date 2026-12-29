# Decision latency benchmark

Measures end-to-end latency for a short yes/no decision across Jev, DeepSeek, and OpenAI
(via `KeyFicller/sign-in-with-chatgpt-devkit`).

Run from the repository root with the repo's `.venv`:

```bash
.venv/bin/python misc/benchmarks/decision_latency/bench_jd.py        # Jev vs DeepSeek (text "pong")
node misc/benchmarks/decision_latency/bench_openai.mjs               # OpenAI (text "pong")
.venv/bin/python misc/benchmarks/decision_latency/bench_decision.py  # interleaved yes/no decision
.venv/bin/python misc/benchmarks/decision_latency/bench_async.py     # 40 requests, one every 50 ms
```

## Setup

- `.env`: `OPENROUTER_API_KEY`, `LANGFUSE_*`, `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY`
  (the current `.env` points `OPENAI_BASE_URL` at DeepSeek, model `deepseek-flash`).
- Jev uses `misc/data_cleaning/jev_ui_probe.py` and the Langfuse prompt `jev-ui-foreground`.
- The default probe image is `reversed_ui_resources/ui--08998-e989217b--jpg.png`; override with `BENCH_IMAGE`.
- OpenAI needs the built `@siwc/local` package (`SIWC_LOCAL`, default
  `/tmp/siwc-devkit/packages/local/dist/index.js`) and a signed-in ChatGPT connection. The first
  run needs `node misc/benchmarks/decision_latency/signin_openai.mjs`; credentials are stored under
  `~/.config/<SIWC_APP_ID>`. `SIWC_APP_ID` defaults to `learnopengl.shader-editor` (the existing
  local connection); set `SIWC_APP_ID` and `SIWC_KEYCHAIN_ACCOUNT` to use another one.
- `CHATGPT_MODEL` overrides the OpenAI model (default: first model returned by `listModels()`).

## Recorded results

Measured 2026-12-29 from one machine against live endpoints. Models: Jev routed to
`typesafe/jev-1.16-20261216`, DeepSeek `deepseek-flash`, OpenAI `gpt-6.3-astra`.

### Decision latency, serial interleaved, 10 samples each (`results/bench_decision_results.json`)

| Provider | Task | Median | p90 | Min–max |
|---|---|---:|---:|---:|
| DeepSeek | yes/no text decision | 508 ms | 696 ms | 355–748 ms |
| Jev | 280x280 UI image binary classification | 674 ms | 1200 ms | 469–2971 ms |
| OpenAI (DevKit) | yes/no text decision | 3084 ms | 4447 ms | 2447–5056 ms |

DeepSeek's median includes its reasoning tokens; Jev returns the whole classification in one response;
OpenAI's time is the first answer token through the ChatGPT plan stream (the DevKit does not expose
reasoning events).

### 50 ms interval async burst, 40 requests each (`results/bench_async_results.json`)

| Provider | Median | p90 | Max | OK / errors | Peak in-flight |
|---|---:|---:|---:|---:|---:|
| DeepSeek | 637 ms | 908 ms | 1354 ms | 40 / 0 | 16 |
| Jev | 778 ms | 1484 ms | 2093 ms | 40 / 0 | 21 |
| OpenAI (DevKit) | 3058 ms | 4333 ms | 5775 ms | 40 / 0 | 40 |

### Single-turn `pong` baselines

- `results/bench_jd_results.json`: Jev median 998 ms (5 samples); DeepSeek median 455 ms total.
- `results/bench_openai_results.json`: OpenAI `gpt-6.3-astra` median 2829 ms total.
