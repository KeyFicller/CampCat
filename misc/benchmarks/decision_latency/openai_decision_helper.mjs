import { createInterface } from "node:readline";
import { chatgpt, listModelSlugs } from "./devkit.mjs";

const slugs = await listModelSlugs();
const model = process.env.CHATGPT_MODEL || slugs[0];
process.stdout.write(JSON.stringify({ ready: true, model }) + "\n");

const rl = createInterface({ input: process.stdin });
rl.on("line", async (line) => {
  if (!line.trim()) return;
  const task = JSON.parse(line);
  const t0 = performance.now();
  let firstDelta = null;
  let deltas = 0;
  try {
    const result = await chatgpt.streamResponse({
      model,
      instructions: "你是严格的二元决策器。只输出「是」或「否」一个字，不要解释，不要标点。",
      input: task.prompt,
      onDelta: () => {
        deltas += 1;
        if (firstDelta === null) firstDelta = performance.now() - t0;
      },
    });
    const total = performance.now() - t0;
    process.stdout.write(JSON.stringify({
      ok: true,
      ttft_ms: firstDelta,
      total_ms: total,
      deltas,
      text: result.text.trim().slice(0, 40),
    }) + "\n");
  } catch (error) {
    process.stdout.write(JSON.stringify({
      ok: false,
      error: error?.code || error?.message?.slice(0, 160),
      total_ms: performance.now() - t0,
    }) + "\n");
  }
});
