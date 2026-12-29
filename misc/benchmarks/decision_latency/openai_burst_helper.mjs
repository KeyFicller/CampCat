import { createInterface } from "node:readline";
import { chatgpt, listModelSlugs } from "./devkit.mjs";

const slugs = await listModelSlugs();
const model = process.env.CHATGPT_MODEL || slugs[0];
process.stdout.write(JSON.stringify({ ready: true, model }) + "\n");

const START = Date.now();
const emit = (obj) => process.stdout.write(JSON.stringify(obj) + "\n");

process.stdin.setEncoding("utf8");
const rl = createInterface({ input: process.stdin });
rl.on("line", (line) => {
  if (!line.trim()) return;
  let task;
  try {
    task = JSON.parse(line);
  } catch {
    return;
  }
  const t0 = performance.now();
  let firstDelta = null;
  let deltas = 0;
  chatgpt.streamResponse({
    model,
    instructions: "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。",
    input: task.prompt,
    onDelta: () => {
      deltas += 1;
      if (firstDelta === null) firstDelta = performance.now() - t0;
    },
  }).then((result) => {
    emit({
      id: task.id,
      ok: true,
      ttft_ms: firstDelta,
      total_ms: performance.now() - t0,
      deltas,
      text: result.text.trim().slice(0, 40),
      recv_at_ms: Date.now() - START,
    });
  }).catch((error) => {
    emit({
      id: task.id,
      ok: false,
      error: error?.code || error?.message?.slice(0, 160),
      message: String(error?.message || "").slice(0, 200),
      status: error?.status,
      total_ms: performance.now() - t0,
      recv_at_ms: Date.now() - START,
    });
  });
});
