import https from "node:https";
import { createInterface } from "node:readline";
import { loadAccessToken } from "./devkit.mjs";

const model = process.env.CHATGPT_MODEL || "gpt-6-luna";
const rl = createInterface({ input: process.stdin });
const warmAgent = new https.Agent({ keepAlive: true, maxSockets: 1 });
let config = null;
let token = null;

function emit(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function decide(task) {
  const t0 = performance.now();
  const body = JSON.stringify({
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
  });
  const agent = task.conn === "warm" ? warmAgent : false;
  let connectEnd = 0;
  let uploadEnd = null;
  let headersAt = null;
  let firstText = null;
  let firstEvent = null;
  let text = "";
  let usage = null;
  let completed = false;

  const req = https.request("https://api.openai.com/v1/responses", {
    method: "POST",
    agent,
    headers: {
      authorization: `Bearer ${token}`,
      "content-type": "application/json",
      accept: "text/event-stream",
      "content-length": Buffer.byteLength(body),
    },
  }, (res) => {
    headersAt = performance.now() - t0;
    if (res.statusCode !== 200) {
      let detail = "";
      res.setEncoding("utf8");
      res.on("data", (chunk) => { detail += chunk; });
      res.on("end", () => emit({
        id: task.id, ok: false, status: res.statusCode,
        error: `HTTP ${res.statusCode}: ${detail.slice(0, 240).replace(/\s+/g, " ")}`,
        total_ms: performance.now() - t0,
      }));
      return;
    }
    const decoder = new TextDecoder();
    let buffer = "";
    res.on("data", (chunk) => {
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
        const now = performance.now() - t0;
        const type = event.type || "";
        if (firstEvent === null && type !== "response.created" && type !== "response.in_progress") {
          firstEvent = now;
        }
        if (type === "response.output_text.delta") {
          if (firstText === null) firstText = now;
          text += event.delta || "";
        } else if (type === "response.failed" || type === "error") {
          emit({ id: task.id, ok: false, error: JSON.stringify(event).slice(0, 240),
                 total_ms: now });
          req.destroy();
        } else if (type === "response.completed") {
          completed = true;
          usage = event.response?.usage;
        }
      }
    });
    res.on("end", () => {
      if (!completed) {
        emit({ id: task.id, ok: false, error: "stream ended without response.completed",
               total_ms: performance.now() - t0 });
        return;
      }
      const total = performance.now() - t0;
      const uploadMs = Math.max(0, (uploadEnd ?? headersAt) - connectEnd);
      const ttfbMs = Math.max(0, headersAt - (uploadEnd ?? headersAt));
      emit({
        id: task.id,
        ok: true,
        streaming: true,
        connect_ms: connectEnd,
        upload_ms: uploadMs,
        server_ttfb_ms: ttfbMs,
        generation_ms: firstText === null ? null : firstText - connectEnd - uploadMs - ttfbMs,
        tail_ms: firstText === null ? null : total - firstText,
        first_event_ms: firstEvent,
        decision_ms: firstText,
        total_ms: total,
        decision: text.trim().slice(0, 40),
        reasoning_tokens: usage?.output_tokens_details?.reasoning_tokens ?? null,
      });
    });
  });

  req.on("socket", (socket) => {
    if (!socket.connecting) return;
    socket.once("secureConnect", () => {
      connectEnd = performance.now() - t0;
    });
  });
  req.on("finish", () => {
    uploadEnd = performance.now() - t0;
  });
  req.on("error", (error) => {
    emit({ id: task.id, ok: false, error: String(error?.message || error).slice(0, 240),
           total_ms: performance.now() - t0 });
  });
  req.end(body);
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
  decide(payload);
});
