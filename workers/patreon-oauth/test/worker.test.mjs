import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { b64urlDecode, signState, verify, verifyState } from "../src/attestation.js";

const BASE = "https://oauth.example.test";
const COOKIE = "__Host-jhi-state";
const env = {
  SITE_URL: "https://jaguar-homebrew.example",
  PATREON_REDIRECT_URI: `${BASE}/callback`,
  PATREON_CLIENT_ID: "client-id-for-tests",
  PATREON_CLIENT_SECRET: "client-secret-for-tests",
  ATTESTATION_SECRET: "unit-test-attestation-secret-0123456789",
};
const ACCESS_TOKEN = "patreon-access-token-for-tests";

const get = (path, headers = {}) => worker.fetch(new Request(`${BASE}${path}`, { headers }), env);
const nowSeconds = () => Math.floor(Date.now() / 1000);

function assertSecurityHeaders(response) {
  const csp = response.headers.get("content-security-policy");
  assert.ok(csp.startsWith("default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://www.patreon.com"));
  assert.equal(response.headers.get("x-content-type-options"), "nosniff");
  assert.equal(response.headers.get("referrer-policy"), "no-referrer");
  assert.equal(response.headers.get("cache-control"), "no-store");
}

// Swap global fetch for a fake Patreon; returns the calls it saw. No real network is used.
function stubPatreon(t, identity, { tokenStatus = 200 } = {}) {
  const calls = [];
  const realFetch = globalThis.fetch;
  t.after(() => {
    globalThis.fetch = realFetch;
  });
  globalThis.fetch = async (input, init = {}) => {
    const url = new URL(String(input));
    calls.push({ url, init });
    if (url.href === "https://www.patreon.com/api/oauth2/token") {
      return Response.json({ access_token: ACCESS_TOKEN, token_type: "Bearer", expires_in: 2678400 }, { status: tokenStatus });
    }
    if (url.origin + url.pathname === "https://www.patreon.com/api/oauth2/v2/identity") {
      return Response.json(identity);
    }
    throw new Error(`unexpected request to ${url.href}`);
  };
  return calls;
}

async function startLogin(issue = 42) {
  const response = await get(`/login?issue=${issue}`);
  assert.equal(response.status, 302);
  const state = new URL(response.headers.get("location")).searchParams.get("state");
  const cookie = response.headers.get("set-cookie").split(";")[0];
  return { response, state, cookie };
}

const creatorIdentity = {
  data: {
    id: "12345",
    type: "user",
    attributes: { full_name: "Ada <Dev>", vanity: null, url: "https://www.patreon.com/user?u=12345" },
    relationships: { campaign: { data: { id: "67890", type: "campaign" } } },
  },
  included: [
    {
      id: "67890",
      type: "campaign",
      attributes: { vanity: "Example-Dev", url: "https://www.patreon.com/Example-Dev", creation_name: "Jaguar games & demos" },
    },
  ],
};

test("GET / explains itself and offers the issue-number form", async () => {
  const response = await get("/");
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type"), /^text\/html/);
  assertSecurityHeaders(response);
  const html = await response.text();
  assert.match(html, /<form method="get" action="\/login">/);
  assert.match(html, /<input id="issue" name="issue" type="number"/);
  assert.match(html, /GitHub issue number/);
});

test("unknown paths are 404 and other methods are refused", async () => {
  const missing = await get("/admin");
  assert.equal(missing.status, 404);
  assertSecurityHeaders(missing);
  const post = await worker.fetch(new Request(`${BASE}/login?issue=1`, { method: "POST" }), env);
  assert.equal(post.status, 405);
  assert.equal(post.headers.get("allow"), "GET");
});

test("/login rejects anything that is not a positive integer", async () => {
  for (const bad of ["", "0", "-1", "1.5", "abc", "1e3", "007", "12345678901", "<script>"]) {
    const response = await get(`/login?issue=${encodeURIComponent(bad)}`);
    assert.equal(response.status, 400, `issue=${bad}`);
    assert.doesNotMatch(await response.text(), /<script>/);
  }
});

test("/login redirects to Patreon with a signed, expiring state", async () => {
  const before = nowSeconds();
  const { response, state, cookie } = await startLogin(42);
  assertSecurityHeaders(response);
  const location = new URL(response.headers.get("location"));
  assert.equal(location.origin + location.pathname, "https://www.patreon.com/oauth2/authorize");
  assert.equal(location.searchParams.get("response_type"), "code");
  assert.equal(location.searchParams.get("client_id"), env.PATREON_CLIENT_ID);
  assert.equal(location.searchParams.get("redirect_uri"), env.PATREON_REDIRECT_URI);
  assert.equal(location.searchParams.get("scope"), "identity campaigns");
  assert.match(response.headers.get("location"), /scope=identity%20campaigns/);
  assert.doesNotMatch(response.headers.get("location"), /client-secret|unit-test-attestation/);

  const parts = state.split(".");
  assert.equal(parts.length, 2);
  const data = JSON.parse(new TextDecoder().decode(b64urlDecode(parts[0])));
  assert.deepEqual(Object.keys(data).sort(), ["exp", "issue", "nonce"]);
  assert.equal(data.issue, 42);
  assert.ok(data.exp >= before + 600 && data.exp <= nowSeconds() + 600);
  assert.deepEqual(await verifyState(state, env.ATTESTATION_SECRET), data);

  assert.equal(cookie, `${COOKIE}=${data.nonce}`);
  const attributes = response.headers.get("set-cookie");
  for (const flag of ["HttpOnly", "Secure", "SameSite=Lax", "Max-Age=600", "Path=/"]) assert.ok(attributes.includes(flag), flag);
  const second = await startLogin(42);
  assert.notEqual(second.state, state);
});

test("/login and /callback refuse to run without secrets", async () => {
  for (const patch of [{ ATTESTATION_SECRET: "" }, { ATTESTATION_SECRET: "too-short" }, { PATREON_CLIENT_SECRET: undefined }]) {
    const response = await worker.fetch(new Request(`${BASE}/login?issue=1`), { ...env, ...patch });
    assert.equal(response.status, 503);
  }
});

test("/callback rejects missing, forged, expired and foreign-browser state without calling Patreon", async (t) => {
  const calls = stubPatreon(t, creatorIdentity);
  const { state, cookie } = await startLogin(42);
  const [body, signature] = state.split(".");
  const forgedBody = Buffer.from(JSON.stringify({ issue: 1, nonce: "x", exp: nowSeconds() + 600 })).toString("base64url");
  const otherKey = await signState({ issue: 42, nonce: "n", exp: nowSeconds() + 600 }, "some-other-secret-some-other-secret");
  const expired = await signState({ issue: 42, nonce: "n", exp: nowSeconds() - 1 }, env.ATTESTATION_SECRET);
  const cases = [
    ["/callback?code=abc", cookie],
    ["/callback?code=abc&state=garbage", cookie],
    [`/callback?code=abc&state=${forgedBody}.${signature}`, cookie],
    [`/callback?code=abc&state=${body}.${signature.slice(0, -1)}`, cookie],
    [`/callback?code=abc&state=${otherKey}`, `${COOKIE}=n`],
    [`/callback?code=abc&state=${expired}`, `${COOKIE}=n`],
    [`/callback?code=abc&state=${state}`, ""], // no cookie: the flow was started somewhere else
    [`/callback?code=abc&state=${state}`, `${COOKIE}=not-the-nonce`],
  ];
  for (const [path, cookieValue] of cases) {
    const response = await get(path, cookieValue ? { Cookie: cookieValue } : {});
    assert.equal(response.status, 400, path);
    assertSecurityHeaders(response);
  }
  const denied = await get(`/callback?error=access_denied&state=${state}`, { Cookie: cookie });
  assert.equal(denied.status, 403);
  const noCode = await get(`/callback?state=${state}`, { Cookie: cookie });
  assert.equal(noCode.status, 400);
  assert.equal(calls.length, 0);
});

test("/callback happy path: Patreon is asked correctly and the attestation verifies", async (t) => {
  const calls = stubPatreon(t, creatorIdentity);
  const { state, cookie } = await startLogin(42);
  const before = nowSeconds();
  const response = await get(`/callback?code=the-code&state=${encodeURIComponent(state)}`, { Cookie: cookie });
  assert.equal(response.status, 200);
  assertSecurityHeaders(response);
  assert.match(response.headers.get("set-cookie"), /Max-Age=0/);

  assert.equal(calls.length, 2);
  const [tokenCall, identityCall] = calls;
  assert.equal(tokenCall.init.method, "POST");
  assert.equal(tokenCall.init.headers["Content-Type"], "application/x-www-form-urlencoded");
  assert.deepEqual(Object.fromEntries(new URLSearchParams(tokenCall.init.body)), {
    code: "the-code",
    grant_type: "authorization_code",
    client_id: env.PATREON_CLIENT_ID,
    client_secret: env.PATREON_CLIENT_SECRET,
    redirect_uri: env.PATREON_REDIRECT_URI,
  });
  assert.equal(identityCall.init.headers.Authorization, `Bearer ${ACCESS_TOKEN}`);
  assert.equal(identityCall.url.searchParams.get("include"), "campaign");
  assert.equal(identityCall.url.searchParams.get("fields[user]"), "full_name,vanity,url");
  assert.equal(identityCall.url.searchParams.get("fields[campaign]"), "vanity,url,creation_name");

  const html = await response.text();
  assert.ok(!html.includes(ACCESS_TOKEN), "access token must never be shown");
  assert.ok(!html.includes(env.ATTESTATION_SECRET) && !html.includes(env.PATREON_CLIENT_SECRET));
  assert.ok(html.includes("Ada &lt;Dev&gt;") && !html.includes("<Dev>"), "names are HTML-escaped");
  assert.ok(html.includes("Jaguar games &amp; demos"));
  assert.match(html, /Patreon attestation/);
  assert.match(html, /#42/);

  const attestation = html.match(/<textarea id="attestation" readonly[^>]*>([^<]+)<\/textarea>/)[1];
  assert.match(attestation, /^jhi1\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
  const payload = await verify(attestation, env.ATTESTATION_SECRET);
  assert.deepEqual(Object.keys(payload), ["v", "platform", "account", "userId", "campaignId", "campaignURL", "issue", "iat", "exp"]);
  assert.equal(payload.v, 1);
  assert.equal(payload.platform, "patreon");
  assert.equal(payload.account, "example-dev");
  assert.equal(payload.userId, "12345");
  assert.equal(payload.campaignId, "67890");
  assert.equal(payload.campaignURL, "https://www.patreon.com/Example-Dev");
  assert.equal(payload.issue, 42);
  assert.ok(payload.iat >= before && payload.iat <= nowSeconds());
  assert.equal(payload.exp, payload.iat + 7 * 24 * 60 * 60);
  await assert.rejects(verify(attestation, "a-different-secret"));
});

test("/callback falls back to the user vanity, then the user id", async (t) => {
  const identity = structuredClone(creatorIdentity);
  identity.included = [];
  identity.data.attributes.vanity = "AdaDev";
  stubPatreon(t, identity);
  const read = async () => {
    const { state, cookie } = await startLogin(9);
    const html = await (await get(`/callback?code=c&state=${state}`, { Cookie: cookie })).text();
    return verify(html.match(/<textarea[^>]*>([^<]+)</)[1], env.ATTESTATION_SECRET);
  };
  const withVanity = await read();
  assert.equal(withVanity.account, "adadev");
  assert.equal(withVanity.campaignId, "67890");
  assert.equal(withVanity.campaignURL, null);
  identity.data.attributes.vanity = null;
  assert.equal((await read()).account, "12345");
});

test("/callback refuses a Patreon account with no creator page", async (t) => {
  const identity = structuredClone(creatorIdentity);
  identity.data.relationships = { campaign: { data: null } };
  identity.included = [];
  const calls = stubPatreon(t, identity);
  const { state, cookie } = await startLogin(42);
  const response = await get(`/callback?code=the-code&state=${state}`, { Cookie: cookie });
  assert.equal(response.status, 403);
  const html = await response.text();
  assert.match(html, /This Patreon account has no creator page/);
  assert.doesNotMatch(html, /<textarea|jhi1\./);
  assert.ok(!html.includes(ACCESS_TOKEN));
  assert.equal(calls.length, 2);
});

test("/callback shows a friendly page when Patreon fails, with no details leaked", async (t) => {
  stubPatreon(t, creatorIdentity, { tokenStatus: 401 });
  const { state, cookie } = await startLogin(42);
  const response = await get(`/callback?code=bad-code&state=${state}`, { Cookie: cookie });
  assert.equal(response.status, 502);
  const html = await response.text();
  assert.doesNotMatch(html, /Error|stack|at .*\.js|jhi1\./);
  assert.ok(!html.includes(ACCESS_TOKEN));
});
