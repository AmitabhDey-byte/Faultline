import assert from "node:assert/strict";
import test from "node:test";
import worker from "./index.mjs";

const address = "https://faultline.example/v1/chat/completions";
const input = {
  model: "faultline",
  messages: [{ role: "system", content: "Diagnose an error." }, { role: "user", content: "{}" }],
  max_tokens: 99999,
};

function request(data = input) {
  return new Request(address, {
    method: "POST", headers: { "Content-Type": "application/json", "CF-Connecting-IP": "192.0.2.1" },
    body: JSON.stringify(data),
  });
}

test("preserves the static site path and requires POST for chat", async () => {
  const env = { ASSETS: { fetch: () => new Response("site") } };
  assert.equal(await (await worker.fetch(new Request("https://faultline.example/"), env)).text(), "site");
  assert.equal((await worker.fetch(new Request(address), env)).status, 405);
});

test("produces OpenAI-compatible JSON from the fixed Workers AI model", async () => {
  const env = {
    CHAT_LIMIT: { limit: async options => ({ success: options.key === "192.0.2.1" }) },
    AI: { run: async (model, payload) => {
      assert.match(model, /^@cf\//);
      assert.equal(payload.max_tokens, 1800);
      assert.deepEqual(payload.messages, input.messages);
      return { response: '{"summary":"example"}' };
    } },
  };
  const response = await worker.fetch(request(), env);
  assert.equal(response.status, 200);
  assert.equal((await response.json()).choices[0].message.content, '{"summary":"example"}');
  assert.equal((await worker.fetch(request({ ...input, model: "arbitrary-model" }), env)).status, 400);
  assert.equal((await worker.fetch(request({ ...input, extra: "x".repeat(50000) }), env)).status, 400);
});

test("limits requests without running inference", async () => {
  const env = { CHAT_LIMIT: { limit: async () => ({ success: false }) } };
  const response = await worker.fetch(request(), env);
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("Retry-After"), "60");
});
