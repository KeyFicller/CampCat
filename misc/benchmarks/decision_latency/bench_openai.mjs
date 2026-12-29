import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { chatgpt, listModelSlugs } from "./devkit.mjs";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const session = await chatgpt.getSession();
console.log("session", JSON.stringify({ status: session.status, sharing: session.sharing }));
const slugs = await listModelSlugs();
const model = process.env.CHATGPT_MODEL || slugs[0];
console.log("model", model, "all", slugs.join(","));

const rows = [];
for (let i = 0; i < 6; i += 1) {
  const t = performance.now();
  let ttft = null;
  let deltas = 0;
  try {
    const result = await chatgpt.streamResponse({
      model,
      input: "只回复 pong",
      onDelta: () => {
        deltas += 1;
        if (ttft === null) ttft = performance.now() - t;
      },
    });
    const total = performance.now() - t;
    const row = { run: i, ttft_ms: ttft, total_ms: total, deltas, text: result.text.trim().slice(0, 30) };
    console.log("openai", JSON.stringify(row));
    if (i > 0) rows.push(row);
  } catch (error) {
    console.log("openai error", i, error?.code, error?.message?.slice(0, 200));
  }
  await sleep(300);
}

const resultsDir = join(import.meta.dirname, "results");
mkdirSync(resultsDir, { recursive: true });
writeFileSync(join(resultsDir, "bench_openai_results.json"), JSON.stringify(rows, null, 2));

const median = (values) => {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted.length % 2 ? sorted[(sorted.length - 1) / 2] : (sorted[sorted.length / 2 - 1] + sorted[sorted.length / 2]) / 2;
};
for (const key of ["ttft_ms", "total_ms"]) {
  const values = rows.map((row) => row[key]).filter((value) => value != null);
  const mean = values.reduce((a, b) => a + b, 0) / (values.length || 1);
  console.log(`--- ${key} median=${median(values)?.toFixed(0)} mean=${mean.toFixed(0)} min=${Math.min(...values).toFixed(0)} max=${Math.max(...values).toFixed(0)} n=${values.length}`);
}
process.exit(0);
