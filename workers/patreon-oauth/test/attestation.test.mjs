import test from "node:test";
import assert from "node:assert/strict";
import {
  AttestationError,
  b64urlDecode,
  b64urlEncode,
  sign,
  signRaw,
  signState,
  verify,
  verifyState,
} from "../src/attestation.js";

// Cross-language vector: the same three constants are in tests/test_attestation.py.
const VECTOR_SECRET = "test-secret";
const VECTOR_PAYLOAD_JSON =
  '{"v":1,"platform":"patreon","account":"example-dev","userId":"12345","campaignId":"67890",' +
  '"campaignURL":"https://www.patreon.com/example-dev","issue":42,"iat":1800000000,"exp":1800604800}';
const VECTOR_TOKEN =
  "jhi1.eyJ2IjoxLCJwbGF0Zm9ybSI6InBhdHJlb24iLCJhY2NvdW50IjoiZXhhbXBsZS1kZXYiLCJ1c2VySWQiOiIxMjM0NSIsImNhbXBhaWduSWQiOiI2Nzg5MCIsImNhbXBhaWduVVJMIjoiaHR0cHM6Ly93d3cucGF0cmVvbi5jb20vZXhhbXBsZS1kZXYiLCJpc3N1ZSI6NDIsImlhdCI6MTgwMDAwMDAwMCwiZXhwIjoxODAwNjA0ODAwfQ.Kqcd4_x82AB892VD3N4dJ5sYzCh1SfVBwY5nKWMkhvQ";
const NOW = 1800000001;
const payload = () => JSON.parse(VECTOR_PAYLOAD_JSON);

const rejects = (promise, reason) =>
  assert.rejects(promise, (err) => err instanceof AttestationError && (reason === undefined || err.message === reason));

test("fixed vector: sign produces the shared token", async () => {
  assert.equal(JSON.stringify(payload()), VECTOR_PAYLOAD_JSON);
  assert.equal(await sign(payload(), VECTOR_SECRET), VECTOR_TOKEN);
  assert.equal(await signRaw(VECTOR_PAYLOAD_JSON, VECTOR_SECRET), VECTOR_TOKEN);
});

test("fixed vector: verify accepts the shared token", async () => {
  assert.deepEqual(await verify(VECTOR_TOKEN, VECTOR_SECRET, { now: NOW }), payload());
  assert.deepEqual(await verify(`  ${VECTOR_TOKEN}\n`, VECTOR_SECRET, { now: NOW }), payload());
});

test("wrong secret, tampered payload and tampered signature are rejected", async () => {
  await rejects(verify(VECTOR_TOKEN, "other-secret", { now: NOW }), "bad signature");
  const [prefix, , signature] = VECTOR_TOKEN.split(".");
  const forged = b64urlEncode(new TextEncoder().encode(VECTOR_PAYLOAD_JSON.replace("example-dev", "someone-else")));
  await rejects(verify(`${prefix}.${forged}.${signature}`, VECTOR_SECRET, { now: NOW }), "bad signature");
  const flipped = VECTOR_TOKEN.slice(0, -2) + (VECTOR_TOKEN.at(-2) === "A" ? "B" : "A") + VECTOR_TOKEN.at(-1);
  await rejects(verify(flipped, VECTOR_SECRET, { now: NOW }));
});

test("empty secret never signs or verifies", async () => {
  await rejects(sign(payload(), ""), "no secret configured");
  await rejects(verify(VECTOR_TOKEN, "", { now: NOW }), "no secret configured");
});

test("malformed tokens are rejected with a reason", async () => {
  const [, body, signature] = VECTOR_TOKEN.split(".");
  await rejects(verify(undefined, VECTOR_SECRET), "not a string");
  await rejects(verify("jhi1.only-two", VECTOR_SECRET), "wrong segment count");
  await rejects(verify(`${VECTOR_TOKEN}.extra`, VECTOR_SECRET), "wrong segment count");
  await rejects(verify(`jhi2.${body}.${signature}`, VECTOR_SECRET, { now: NOW }), "wrong prefix");
  await rejects(verify(`jhi1.${body}!.${signature}`, VECTOR_SECRET, { now: NOW }), "bad base64");
  await rejects(verify(`jhi1.${body}.${signature}=`, VECTOR_SECRET, { now: NOW }), "bad base64");
  await rejects(verify(await signRaw("{not json", VECTOR_SECRET), VECTOR_SECRET, { now: NOW }), "bad JSON");
  await rejects(verify(await signRaw("[1]", VECTOR_SECRET), VECTOR_SECRET, { now: NOW }), "payload is not an object");
});

test("expiry: exp <= now is rejected", async () => {
  assert.equal((await verify(VECTOR_TOKEN, VECTOR_SECRET, { now: 1800604799 })).issue, 42);
  await rejects(verify(VECTOR_TOKEN, VECTOR_SECRET, { now: 1800604800 }), "expired");
  await rejects(verify(VECTOR_TOKEN, VECTOR_SECRET, { now: 1900000000 }), "expired");
});

test("version and required fields are checked", async () => {
  const make = (change) => {
    const data = payload();
    change(data);
    return sign(data, VECTOR_SECRET);
  };
  await rejects(verify(await make((d) => (d.v = 2)), VECTOR_SECRET, { now: NOW }), "unsupported version");
  await rejects(verify(await make((d) => (d.v = "1")), VECTOR_SECRET, { now: NOW }), "unsupported version");
  for (const key of ["platform", "account", "userId", "campaignId", "campaignURL", "issue", "iat", "exp"]) {
    await rejects(verify(await make((d) => delete d[key]), VECTOR_SECRET, { now: NOW }), `missing field: ${key}`);
  }
  await rejects(verify(await make((d) => (d.issue = "42")), VECTOR_SECRET, { now: NOW }), "missing field: issue");
  await rejects(verify(await make((d) => (d.account = "")), VECTOR_SECRET, { now: NOW }), "missing field: account");
  const nulls = await make((d) => {
    d.campaignId = null;
    d.campaignURL = null;
  });
  assert.equal((await verify(nulls, VECTOR_SECRET, { now: NOW })).campaignId, null);
});

test("base64url helpers are strict", () => {
  assert.deepEqual([...b64urlDecode(b64urlEncode(new Uint8Array([0, 255, 254, 3])))], [0, 255, 254, 3]);
  for (const bad of ["", "a", "ab=", "a+b/", "ab cd", "QR"]) {
    assert.throws(() => b64urlDecode(bad), AttestationError, bad);
  }
});

test("state: round trip, tamper, expiry, and no cross-use with attestations", async () => {
  const secret = "state-secret";
  const data = { issue: 7, nonce: "abc", exp: 2000 };
  const state = await signState(data, secret);
  assert.equal(state.split(".").length, 2);
  assert.deepEqual(await verifyState(state, secret, { now: 1999 }), data);
  await rejects(verifyState(state, secret, { now: 2000 }), "state expired");
  await rejects(verifyState(state, "other", { now: 1999 }), "bad state signature");
  await rejects(verifyState(`${state}x`, secret, { now: 1999 }));
  await rejects(verifyState("nonsense", secret, { now: 1999 }), "bad state");
  // An attestation's payload + signature must not pass as a state value, and the reverse.
  const [, body, signature] = VECTOR_TOKEN.split(".");
  await rejects(verifyState(`${body}.${signature}`, VECTOR_SECRET, { now: NOW }), "bad state signature");
  await rejects(verify(`jhi1.${state}`, secret, { now: 1999 }), "bad signature");
});
