import { createInterface } from "node:readline";
import { loadAccessToken } from "./devkit.mjs";

const model = process.env.CHATGPT_MODEL || "gpt-6-luna";
const rl = createInterface({ input: process.stdin });
let config = null;
let token = null;

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

async function decide(task) {
  const t0 = performance.now();
  let firstEvent = null;
  let firstText = null;
  let text = "";
  let usage = null;
  try {
    const response = await fetch("https://api.openai.com/v1/responses", {
      method: "POST",
      headers: {
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
        accept: "text/event-stream",
      },
      body: JSON.stringify({
        model,
        store: false,
        stream: true,
        instructions: config.system,
        reasoning: { effort: task.effort },
        input: [{
          role: "user",
          content: [
            { type: "input_text", text: config.question },
            { type: "input_image", image_url: `data:image/png;base64,${config.image_b64}` },
          ],
        }],
      }),
    });
    if (!response.ok) {
      const detail = (await response.text()).slice(0, 240).replace(/\s+/g, " ");
      emit({ id: task.id, ok: false, status: response.status, error: `HTTP ${response.status}: ${detail}`,
             total_ms: performance.now() - t0 });
      return;
    }
    const decoder = new TextDecoder();
    let buffer = "";
    let completed = false;
    for await (const chunk of response.body) {
      buffer += decoder.decode(chunk, { stream: true });
      let index;
      while ((index = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, index).trim();
        buffer = buffer.slice(index + 1);
        if (!line.startsWith("data:")) continue;
        const data = line.slice(5).trim();
        if (!data || data === "[DONE]") continue;
        let event;
        try { event = JSON.parse(data); } catch { continue; }
        const now = performance.now();
        const type = event.type || "";
        if (firstEvent === null && type !== "response.created" && type !== "response.in_progress") {
          firstEvent = now - t0;
        }
        if (type === "response.output_text.delta") {
          if (firstText === null) firstText = now - t0;
          text += event.delta || "";
        } else if (type === "response.failed" || type === "error") {
          emit({ id: task.id, ok: false, error: JSON.stringify(event).slice(0, 240),
                 total_ms: performance.now() - t0 });
          return;
        } else if (type === "response.completed") {
          completed = true;
          usage = event.response?.usage;
        }
      }
    }
    if (!completed) {
      emit({ id: task.id, ok: false, error: "stream ended without response.completed",
             total_ms: performance.now() - t0 });
      return;
    }
    emit({
      id: task.id,
      ok: true,
      decision_ms: firstText,
      first_event_ms: firstEvent,
      total_ms: performance.now() - t0,
      decision: text.trim().slice(0, 40),
      reasoning_tokens: usage?.output_tokens_details?.reasoning_tokens ?? null,
    });
  } catch (error) {
    emit({ id: task.id, ok: false, error: String(error?.message || error).slice(0, 240),
           total_ms: performance.now() - t0 });
  }
}

rl.on("line", async (line) => {
  if (!line.trim()) return;
  let payload;
  try { payload = JSON.parse(line); } catch { return; }
  if (config === null) {
    config = payload;
    try {
      token = await loadAccessToken();
      emit({ ready: true, model });
    } catch (error) {
      emit({ ready: false, error: String(error?.message || error).slice(0, 240) });
    }
    return;
  }
  void decide(payload);
});
