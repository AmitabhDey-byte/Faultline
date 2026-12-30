import assert from "node:assert/strict";
import test from "node:test";
import worker from "./index.mjs";

const origin = "https://faultline.example";
const address = `${origin}/v1/chat/completions`;
const health = `${origin}/v1/health`;
const input = {
  model: "faultline",
  messages: [
    { role: "system", content: "Example client prompt. Local operating system: Linux." },
    { role: "user", content: '{"stderr":"FileNotFoundError: invoice.json"}' },
  ],
  max_tokens: 99999,
};
const diagnosis = {
  error_type: "FileNotFoundError",
  summary: "The invoice file is missing.",
  root_cause: "The given path does not exist.",
  solution: "Check the file path.",
  why: "The command needs the invoice file.",
  confidence: "high",
};
const rateLimit = { limit: async () => ({ success: true }) };

function request(data = input) {
  return new Request(address, {
    method: "POST", headers: { "Content-Type": "application/json", "CF-Connecting-IP": "192.0.2.1" },
    body: JSON.stringify(data),
  });
}

test("preserves the static site path and requires POST for chat", async () => {
  const env = { ASSETS: { fetch: () => new Response("site") } };
  assert.equal(await (await worker.fetch(new Request(origin), env)).text(), "site");
  const wrongMethod = await worker.fetch(new Request(address), env);
  assert.equal(wrongMethod.status, 405);
  assert.equal(wrongMethod.headers.get("Allow"), "POST");
  const missing = await worker.fetch(new Request(`${origin}/v1/missing`), env);
  assert.equal(missing.status, 404);
  assert.match(missing.headers.get("content-type"), /^application\/json/);
});

test("health reports binding availability without using inference or the rate counter", async () => {
  const unexpected = () => assert.fail("Health should only check for the binding");
  const response = await worker.fetch(new Request(health), {
    AI: { run: unexpected },
    CHAT_LIMIT: { limit: unexpected },
  });
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), {
    service: "faultline-hosted", ok: true, bindings: { ai: true, rate_limit: true },
  });
  const unavailable = await worker.fetch(new Request(health), { CHAT_LIMIT: rateLimit });
  assert.equal(unavailable.status, 503);
  assert.deepEqual((await unavailable.json()).bindings, { ai: false, rate_limit: true });
});

for (const result of [diagnosis, JSON.stringify(diagnosis)]) {
  test(`normalizes a Workers AI response of type ${typeof result}`, async () => {
    const env = {
      CHAT_LIMIT: { limit: async options => ({ success: options.key === "192.0.2.1" }) },
      AI: { run: async (model, payload) => {
        assert.match(model, /^@cf\//);
        assert.equal(payload.max_tokens, 2400);
        assert.equal(payload.response_format.type, "json_schema");
        assert.deepEqual(payload.response_format.json_schema.required,
          ["error_type", "summary", "root_cause", "solution", "why", "confidence"]);
        assert.equal(payload.response_format.json_schema.properties.solution.type, "string");
        assert.doesNotMatch(payload.messages[0].content, /Example client prompt/);
        assert.match(payload.messages[0].content, /Local operating system: Linux\./);
        assert.match(payload.messages[0].content, /copyable commands/);
        assert.match(payload.messages[0].content, /concrete verification check/);
        assert.match(payload.messages[0].content, /-m pip show PACKAGE/);
        assert.deepEqual(payload.messages[1], input.messages[1]);
        return { response: result };
      } },
    };
    const response = await worker.fetch(request(), env);
    assert.equal(response.status, 200);
    assert.equal(response.headers.get("Cache-Control"), "no-store");
    assert.deepEqual(JSON.parse((await response.json()).choices[0].message.content), diagnosis);
  });
}

test("normalizes numbered solutions and confidence from a usable model response", async () => {
  const result = { ...diagnosis, confidence: "High", solution: ["1. Check the file.", "2. Correct the path."] };
  const env = { CHAT_LIMIT: rateLimit, AI: { run: async () => ({ response: result }) } };
  const response = await worker.fetch(request(), env);
  assert.equal(response.status, 200);
  assert.deepEqual(JSON.parse((await response.json()).choices[0].message.content),
    { ...diagnosis, solution: "1. Check the file.\n2. Correct the path." });
});

test("rejects malformed and oversized inputs before inference", async () => {
  const env = { CHAT_LIMIT: rateLimit, AI: { run: () => assert.fail("called inference") } };
  assert.equal((await worker.fetch(request({ ...input, model: "arbitrary-model" }), env)).status, 400);
  assert.equal((await worker.fetch(request({ ...input, extra: "x".repeat(50000) }), env)).status, 413);
  const messages = [input.messages[0], { role: "user", content: "unstructured prompt" }];
  assert.equal((await worker.fetch(request({ ...input, messages }), env)).status, 400);
  const wrongType = new Request(address, {
    method: "POST", headers: { "Content-Type": "application/jsonp" }, body: JSON.stringify(input),
  });
  assert.equal((await worker.fetch(wrongType, env)).status, 415);
});

test("returns a valid patch only for the reviewed source file", async () => {
  const patch = {
    plain_explanation: "Use the complete path.",
    target_file: "app.py",
    start_line: 1,
    end_line: 1,
    replacement_lines: ["open('data/invoice.json')"],
    confidence: "medium",
  };
  for (const [file, hasPatch] of [["app.py", true], ["other.py", false], [null, false]]) {
    const user = file ? {
      role: "user",
      content: JSON.stringify({ grounding: { patch_review: true, source: { file } } }),
    } : input.messages[1];
    const env = { CHAT_LIMIT: rateLimit, AI: { run: async () => ({ response: { ...diagnosis, patch } }) } };
    const response = await worker.fetch(request({ ...input, messages: [input.messages[0], user] }), env);
    assert.equal(response.status, 200);
    const result = JSON.parse((await response.json()).choices[0].message.content);
    assert.deepEqual(result, hasPatch ? { ...diagnosis, patch } : diagnosis);
  }
});

test("reports upstream failure and malformed output without disclosing upstream text", async () => {
  const broken = [
    { status: 503, run: async () => { throw new Error("private upstream details"); } },
    { status: 502, run: async () => ({ response: "private upstream details" }) },
    { status: 502, run: async () => ({ response: { ...diagnosis, confidence: "private upstream details" } }) },
  ];
  for (const { status, run } of broken) {
    const response = await worker.fetch(request(), { CHAT_LIMIT: rateLimit, AI: { run } });
    assert.equal(response.status, status);
    assert.doesNotMatch(await response.text(), /private upstream details/);
  }
});

test("limits requests without running inference", async () => {
  const env = { CHAT_LIMIT: { limit: async () => ({ success: false }) } };
  const response = await worker.fetch(request(), env);
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("Retry-After"), "60");
});
