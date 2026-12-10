import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import worker from "./worker.mjs";

const token = "flc_" + "a".repeat(64);
const failure = { command: "false", status: 1, stdout: "", stderr: null };
const diagnosis = {
    error_type: "Example error",
    summary: "The command failed.",
    root_cause: "The command reported an error.",
    solution: "Review its input.",
    why: "The input may explain the error.",
    confidence: "low",
};

function fixture(t, { loseCreateResponse = false } = {}) {
    const db = new DatabaseSync(":memory:");
    t.after(() => db.close());
    db.exec(readFileSync(new URL("./migrations/0001_credits.sql", import.meta.url), "utf8"));
    const env = {
        DB: { prepare: (sql) => ({ bind: (...args) => ({ first: async () => db.prepare(sql).get(...args) ?? null }) }) },
        HYPERSWITCH_URL: "https://payments.example",
        HYPERSWITCH_CHECKOUT_ORIGIN: "https://checkout.example",
        HYPERSWITCH_API_KEY: "merchant-secret",
        HYPERSWITCH_PROFILE_ID: "profile_test",
        MODEL: "test-model",
        PACK_PRICE_PAISE: "4900",
        PACK_CREDITS: "1",
    };
    const payment = { status: "requires_payment_method" };
    const events = [];
    const payments = t.mock.method(globalThis, "fetch", async (url, options) => {
        const request = new URL(url);
        assert.equal(request.origin, "https://payments.example");
        assert.equal(options.headers["api-key"], "merchant-secret");
        if (options.method === "POST" && request.pathname === "/payments") {
            const body = JSON.parse(options.body);
            events.push(body);
            assert.deepEqual(body.allowed_payment_method_types, ["upi_intent", "upi_qr"]);
            assert.equal(body.amount, 4900);
            assert.equal(body.currency, "INR");
            assert.match(body.payment_id, /^pay_[a-f0-9]{26}$/);
            payment.payment_id = body.payment_id;
            payment.amount = 4900;
            payment.currency = "INR";
            payment.payment_link = { link: "https://checkout.example/pay" };
            if (loseCreateResponse) throw new TypeError("network disconnected after creating checkout");
        } else {
            assert.equal(request.pathname, "/payments/" + payment.payment_id);
        }
        return Response.json(payment);
    });
    const inference = t.mock.fn(async () => ({ choices: [{ message: { content: JSON.stringify(diagnosis) } }] }));
    env.AI = { run: inference };
    const call = (path, method = "GET", body, key = token) => worker.fetch(new Request("https://faultline.example" + path, {
        method,
        headers: { Authorization: "Bearer " + key },
        body: body === undefined ? undefined : JSON.stringify(body),
    }), env);
    const buy = () => call("/v1/checkouts", "POST");
    const settle = (extra = {}) => Object.assign(payment, {
        status: "succeeded", amount_received: 4900, payment_method: "upi", payment_method_type: "upi_intent", ...extra,
    });
    return { env, db, call, buy, settle, payment, inference, payments, events };
}

test("checkout is UPI-only, idempotent, account-bound, and debits one concurrent request", async (t) => {
    const { call, buy, events, settle, db, inference } = fixture(t);
    assert.equal((await call("/v1/diagnose", "POST", failure)).status, 402);
    const checkout = await (await buy()).json();
    assert.equal(checkout.balance, 0);
    assert.equal(checkout.checkout_url, "https://checkout.example/pay");
    assert.equal(db.prepare("SELECT count(*) AS total FROM orders").get().total, 1);
    assert.equal((await buy()).status, 200);
    assert.equal(events.length, 1);
    settle();
    db.exec("UPDATE orders SET check_after = 0");
    assert.equal((await (await call("/v1/status")).json()).balance, 1);
    assert.equal((await (await call("/v1/status")).json()).balance, 1);
    assert.equal((await (await call("/v1/status", "GET", undefined, "flc_" + "b".repeat(64))).json()).balance, 0);
    const responses = await Promise.all([call("/v1/diagnose", "POST", failure), call("/v1/diagnose", "POST", failure)]);
    assert.deepEqual(responses.map((response) => response.status).sort(), [200, 402]);
    assert.deepEqual(await responses.find((response) => response.ok).json(), diagnosis);
    assert.equal(inference.mock.callCount(), 1);
    assert.equal((await (await call("/v1/status")).json()).balance, 0);
});

test("payment verification rejects partial captures and wrong rails", async (t) => {
    const { buy, call, settle, db, inference } = fixture(t);
    await buy();
    settle({ amount_received: 2500 });
    assert.equal((await call("/v1/status")).status, 502);
    assert.equal((await call("/v1/diagnose", "POST", failure)).status, 402);
    settle({ payment_method: "card" });
    db.exec("UPDATE orders SET check_after = 0");
    assert.equal((await call("/v1/status")).status, 502);
    assert.equal(inference.mock.callCount(), 0);
});

test("missing checkout response recovers the same payment and verifies UPI QR", async (t) => {
    const { buy, call, settle, events, payments } = fixture(t, { loseCreateResponse: true });
    const response = await buy();
    assert.equal(response.status, 200);
    assert.equal((await response.json()).checkout_url, "https://checkout.example/pay");
    assert.equal(events.length, 1);
    assert.equal(payments.mock.callCount(), 2);
    settle({ payment_method_type: "upi_qr" });
    assert.equal((await (await call("/v1/status")).json()).balance, 1);
});

test("invalid contexts and failed inference preserve paid credit", async (t) => {
    const { buy, call, settle, env } = fixture(t);
    await buy();
    settle();
    await call("/v1/status");
    assert.equal((await call("/v1/diagnose", "POST", { ...failure, system: "arbitrary" })).status, 400);
    assert.equal((await call("/v1/diagnose", "POST", { ...failure, stderr: "x".repeat(100000) })).status, 413);
    env.AI.run = async () => ({ response: "malformed" });
    assert.equal((await call("/v1/diagnose", "POST", failure)).status, 502);
    assert.equal((await (await call("/v1/status")).json()).balance, 1);
});

test("access token and trusted checkout origin are enforced", async (t) => {
    const { call, buy, env } = fixture(t);
    assert.equal((await call("/v1/status", "GET", undefined, "bad")).status, 401);
    env.HYPERSWITCH_CHECKOUT_ORIGIN = "https://another.example";
    const rejected = await buy();
    assert.equal(rejected.status, 502);
    assert.equal((await rejected.json()).error, "payment_link_origin_mismatch");
});
