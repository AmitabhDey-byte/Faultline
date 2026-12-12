const CHAT = "/v1/chat/completions";
const MAX_BYTES = 48 * 1024;
const MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast";

function error(status, message, headers = {}) {
  return Response.json({ error: { message } }, { status, headers: { "Cache-Control": "no-store", ...headers } });
}

async function readPayload(request) {
  if (!request.body || Number(request.headers.get("Content-Length")) > MAX_BYTES) return null;
  const reader = request.body.getReader();
  const decoder = new TextDecoder();
  let input = "";
  let length = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) return JSON.parse(input + decoder.decode());
      length += value.length;
      if (length > MAX_BYTES) {
        await reader.cancel();
        return null;
      }
      input += decoder.decode(value, { stream: true });
    }
  } finally {
    reader.releaseLock();
  }
}

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== CHAT) return env.ASSETS.fetch(request);
    if (request.method !== "POST") return error(405, "Use POST for diagnosis requests.", { Allow: "POST" });
    if (!request.headers.get("Content-Type")?.toLowerCase().startsWith("application/json")) {
      return error(415, "Use application/json.");
    }
    const key = request.headers.get("CF-Connecting-IP") || "unidentified";
    try {
      if (!(await env.CHAT_LIMIT.limit({ key })).success) {
        return error(429, "Faultline's hosted rate limit was reached.", { "Retry-After": "60" });
      }
    } catch {
      return error(503, "The hosted tier is temporarily unavailable.");
    }
    let payload;
    try {
      payload = await readPayload(request);
    } catch {
      return error(400, "Invalid JSON.");
    }
    const messages = payload?.messages;
    if (payload?.model !== "faultline" || !Array.isArray(messages) || messages.length !== 2
        || messages[0]?.role !== "system" || messages[1]?.role !== "user"
        || messages.some(message => typeof message.content !== "string")
        || messages[0].content.length > 4000) {
      return error(400, "Expected a Faultline diagnostic request.");
    }
    const maxTokens = Number.isInteger(payload.max_tokens) ? Math.max(32, Math.min(1800, payload.max_tokens)) : 1200;
    try {
      const answer = await env.AI.run(MODEL, { messages, max_tokens: maxTokens });
      if (typeof answer?.response !== "string") return error(502, "The model did not supply a diagnosis.");
      return Response.json({
        choices: [{ message: { role: "assistant", content: answer.response }, finish_reason: "stop" }],
      }, { headers: { "Cache-Control": "no-store" } });
    } catch {
      return error(503, "Hosted inference is temporarily unavailable.");
    }
  },
};
