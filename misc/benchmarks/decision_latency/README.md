# Decision latency benchmark

Measures end-to-end latency for one identical binary decision across Jev, DeepSeek, and OpenAI
(via `KeyFicller/sign-in-with-chatgpt-devkit`), split into network and generation phases, including
thinking / no-thinking variants.

Run from the repository root with the repo's `.venv`:

```bash
.venv/bin/python misc/benchmarks/decision_latency/bench_decision.py  # serial, 10 cold + 5 warm samples per mode
.venv/bin/python misc/benchmarks/decision_latency/bench_async.py     # 40 requests every 50 ms on cold connections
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
| `jev-text` | control only: same Jev prompt without the image | none — isolates image/vision cost, not part of the identical test |
| `deepseek-thinking` | `deepseek-flash`, `thinking: {"type": "enabled"}` | on |
| `deepseek-nothinking` | `deepseek-flash`, `thinking: {"type": "disabled"}` | off |
| `openai-thinking` | `gpt-6-luna`, `reasoning.effort: "high"` | on |
| `openai-nothinking` | `gpt-6-luna`, `reasoning.effort: "none"` | off |

OpenAI's previous default model, `gpt-6.3-astra`, only accepts reasoning effort `low` to `max`
(`none` is rejected), so this benchmark uses `gpt-6-luna`, which accepts both `none` and `high`.
Override with `CHATGPT_MODEL`.

## Timing phases

Each request records (milliseconds from request start):

- `connect_ms`: DNS + TCP + TLS setup. `0` when a warm keep-alive connection is reused.
- `upload_ms`: sending the request body (under 2 ms for all modes here).
- `server_ttfb_ms`: request sent -> response headers/first byte.
- `generation_ms`: first byte -> first answer content token (`decision_ms` minus connect + upload +
  ttfb). Includes thinking for DeepSeek/OpenAI.
- `first_token_ms`: first streamed delta (DeepSeek reasoning or content); absent for OpenAI because
  reasoning tokens are not streamed as text.
- `decision_ms`: request start -> first answer content token.
- `tail_ms`: first answer token -> stream end.
- `total_ms`: request start -> connection/stream close.

Jev is non-streaming, so it has no separate `generation_ms` / `tail_ms`: `server_ttfb_ms` is the
wait until the full response headers arrive, `body_read_ms` is the body download, and `decision_ms`
equals `total_ms`.

`conn` in the harness selects `"cold"` (fresh connection per request, used for serial cold samples
and the concurrent burst) or `"warm"` (reused keep-alive connection, used for serial warm
samples). The first warm round opens the connection and is discarded from the warm samples.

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
sample (Jev scored 0.03–0.04). Medians in ms; raw rows are in `results/*.json`.

### Serial cold connections, 10 samples each (`results/bench_decision_results.json`)

| Mode | connect | server_ttfb | generation | tail | decision | total |
|---|---:|---:|---:|---:|---:|---:|
| `deepseek-nothinking` | 36 | 196 | 131 | 63 | 376 | 472 |
| `deepseek-thinking` | 47 | 186 | 1249 | 2 | 1484 | 1485 |
| `jev` | 220 | 632 | - | - | 955 | 955 |
| `jev-text` (control) | 391 | 318 | - | - | 710 | 710 |
| `openai-nothinking` | 195 | 1359 | 233 | 71 | 2114 | 2174 |
| `openai-thinking` | 289 | 1428 | 952 | 79 | 2620 | 2711 |

### Serial warm connections, 5 samples each (`results/bench_decision_results.json`)

| Mode | connect | server_ttfb | generation | tail | decision | total |
|---|---:|---:|---:|---:|---:|---:|
| `deepseek-nothinking` | 0 | 164 | 243 | 75 | 393 | 444 |
| `deepseek-thinking` | 0 | 178 | 1408 | 3 | 1585 | 1604 |
| `jev` | 0 | 739 | - | - | 786 | 786 |
| `jev-text` (control) | 0 | 282 | - | - | 549 | 549 |
| `openai-nothinking` | 0 | 1168 | 278 | 59 | 1525 | 1726 |
| `openai-thinking` | 0 | 1368 | 671 | 108 | 1897 | 2005 |

### 50 ms interval async burst, 40 requests per mode, cold connections (`results/bench_async_results.json`)

| Mode | OK / errors | connect | server_ttfb | generation | decision | p90 decision | total |
|---|---:|---:|---:|---:|---:|---:|---:|
| `deepseek-nothinking` | 40 / 0 | 40 | 196 | 152 | 399 | 542 | 515 |
| `jev-text` (control) | 40 / 0 | 140 | 302 | - | 494 | 1717 | 494 |
| `jev` | 40 / 0 | 372 | 566 | - | 1029 | 2142 | 1029 |
| `deepseek-thinking` | 40 / 0 | 42 | 196 | 1270 | 1541 | 2038 | 1547 |
| `openai-nothinking` | 40 / 0 | 415 | 1796 | 329 | 3222 | 4806 | 3417 |
| `openai-thinking` | 38 / 2 | 459 | 1676 | 868 | 3466 | 4818 | 3550 |

The two `openai-thinking` burst failures were transient local TLS disconnects
(`Client network socket disconnected before secure TLS connection was established`), not HTTP
errors. Solo baselines (4 cold samples each) are stored alongside the burst rows; with only four
samples they are noisy (e.g. `deepseek-nothinking` solo median 618 ms vs burst 399 ms).

## Conclusions

- **DeepSeek beats Jev mostly on network position and response shape, not raw model speed.**
  DeepSeek's connect median is 36–47 ms (direct endpoint) vs Jev's 220 ms through OpenRouter.
  Jev is non-streaming, so its `server_ttfb` (plus body read) includes the whole server pass:
  632 ms cold median vs DeepSeek no-thinking's 196 ms TTFB + 131 ms generation = ~376 ms
  decision. The `jev-text` control (same prompt, no image) drops Jev's `server_ttfb` from 632 ms
  to 318 ms, so roughly half of Jev's server wait is image/vision processing; the rest is the
  single-response model + OpenRouter hop.
- **Thinking cost lives almost entirely in `generation_ms`.**
  DeepSeek thinking vs no-thinking: 1249 ms vs 131 ms generation (cold), while TTFB and connect
  stay flat (~186–196 ms / ~40 ms). OpenAI thinking vs none: 952 ms vs 233 ms generation, with
  TTFB unchanged (~1.4 s). First-token latency for DeepSeek only moves 376 -> ~438 ms because
  `first_token_ms` hits the first reasoning delta.
- **OpenAI's latency is dominated by `server_ttfb` (~1.2–1.4 s), even with thinking off.**
  Chat-plan streaming through the DevKit sees headers late; connection time adds ~200–290 ms cold.
  Under the 50 ms burst, OpenRouter and OpenAI connections queue up (connect medians 372–459 ms)
  while DeepSeek stays at ~40 ms.
- **Burst concurrency inflates p90, not the median shape.** Every mode's median decision grows
  modestly under 40 concurrent cold requests, but p90 roughly doubles for Jev/OpenAI, consistent
  with connection and queue contention rather than per-request model slowdown.
