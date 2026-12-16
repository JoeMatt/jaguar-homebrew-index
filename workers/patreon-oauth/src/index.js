// "Sign in with Patreon" ownership proof for the Jaguar homebrew index.
// Stateless: no KV, no D1, no logging. The only thing kept anywhere is a 10-minute, HttpOnly
// cookie in the visitor's own browser that ties the OAuth round trip to that browser.
import { sign, signState, verifyState, b64urlEncode } from "./attestation.js";

const AUTHORIZE_URL = "https://www.patreon.com/oauth2/authorize";
const TOKEN_URL = "https://www.patreon.com/api/oauth2/token";
const IDENTITY_URL = "https://www.patreon.com/api/oauth2/v2/identity";
const SCOPE = "identity campaigns";
const STATE_TTL = 10 * 60;
const ATTESTATION_TTL = 7 * 24 * 60 * 60;
const MIN_SECRET_LENGTH = 32;
const COOKIE = "__Host-jhi-state";
const USER_AGENT = "jaguar-homebrew-index-oauth/0.1";
const ISSUE_RE = /^[1-9][0-9]{0,8}$/;

const SECURITY_HEADERS = {
  "Content-Security-Policy":
    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://www.patreon.com; frame-ancestors 'none'; base-uri 'none'",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
};

const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (value) => String(value).replace(/[&<>"']/g, (ch) => ESCAPES[ch]);

const STYLE =
  "body{font:16px/1.5 system-ui,sans-serif;max-width:40rem;margin:2rem auto;padding:0 1rem;color:#222}" +
  "textarea{width:100%;height:9rem;font:13px/1.4 ui-monospace,monospace;box-sizing:border-box}" +
  "input,button{font:inherit;padding:.4rem .6rem}code{background:#eee;padding:0 .2rem}.muted{color:#666;font-size:.9em}";

function page(title, body, { status = 200, headers = {}, env } = {}) {
  const site = safeHttpsUrl(env && env.SITE_URL);
  const footer = site ? `<p class="muted"><a href="${esc(site)}">Back to the Jaguar homebrew index</a></p>` : "";
  const html =
    `<!doctype html><html lang="en"><head><meta charset="utf-8">` +
    `<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">` +
    `<title>${esc(title)}</title><style>${STYLE}</style></head><body><h1>${esc(title)}</h1>${body}${footer}</body></html>`;
  return new Response(html, {
    status,
    headers: { "Content-Type": "text/html; charset=utf-8", ...SECURITY_HEADERS, ...headers },
  });
}

// `message` is plain text and is escaped here; never pass error objects or upstream bodies.
function errorPage(status, title, message, options = {}) {
  return page(title, `<p>${esc(message)}</p><p><a href="/">Start again</a></p>`, { ...options, status });
}

function safeHttpsUrl(value) {
  try {
    const url = new URL(String(value || ""));
    return url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function configured(env) {
  return Boolean(
    env &&
      env.PATREON_CLIENT_ID &&
      env.PATREON_CLIENT_SECRET &&
      typeof env.ATTESTATION_SECRET === "string" &&
      env.ATTESTATION_SECRET.length >= MIN_SECRET_LENGTH,
  );
}

const redirectUri = (env, url) => env.PATREON_REDIRECT_URI || new URL("/callback", url).toString();

const cookieHeader = (value, maxAge) =>
  `${COOKIE}=${value}; Path=/; Max-Age=${maxAge}; HttpOnly; Secure; SameSite=Lax`;

function readCookie(request, name) {
  for (const part of (request.headers.get("Cookie") || "").split(";")) {
    const eq = part.indexOf("=");
    if (eq !== -1 && part.slice(0, eq).trim() === name) return part.slice(eq + 1).trim();
  }
  return "";
}

function sameString(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

const text = (value) => (typeof value === "string" && value.trim() !== "" ? value.trim() : null);

function home(env) {
  return page(
    "Prove you own a Patreon creator page",
    `<p>This page is part of the Jaguar homebrew index. If you publish Atari Jaguar homebrew through Patreon,
sign in here to prove that the creator page is yours. You get back a signed line of text to paste into
your claim or submission issue on GitHub.</p>
<p>Nothing is stored: no account, no database, and your Patreon access is thrown away as soon as the
creator page has been read.</p>
<form method="get" action="/login">
<p><label for="issue">GitHub issue number</label><br>
<input id="issue" name="issue" type="number" min="1" max="999999999" step="1" required inputmode="numeric"></p>
<p><button type="submit">Sign in with Patreon</button></p>
</form>`,
    { env },
  );
}

async function login(url, env, now) {
  const issueText = url.searchParams.get("issue") || "";
  if (!ISSUE_RE.test(issueText)) {
    return errorPage(400, "That issue number does not look right", "Enter the number of your GitHub issue, for example 42.", { env });
  }
  const nonce = b64urlEncode(crypto.getRandomValues(new Uint8Array(16)));
  const state = await signState({ issue: Number(issueText), nonce, exp: now + STATE_TTL }, env.ATTESTATION_SECRET);
  const target = new URL(AUTHORIZE_URL);
  target.search = new URLSearchParams({
    response_type: "code",
    client_id: env.PATREON_CLIENT_ID,
    redirect_uri: redirectUri(env, url),
    scope: SCOPE,
    state,
  })
    .toString()
    .replace(/\+/g, "%20");
  return new Response(null, {
    status: 302,
    headers: { Location: target.toString(), "Set-Cookie": cookieHeader(nonce, STATE_TTL), ...SECURITY_HEADERS },
  });
}

async function patreonJson(url, init) {
  const response = await fetch(url, { ...init, redirect: "manual", signal: AbortSignal.timeout(10000) });
  if (!response.ok) throw new Error("patreon request failed");
  return response.json();
}

async function callback(request, url, env, now) {
  const options = { env, headers: { "Set-Cookie": cookieHeader("", 0) } };
  let state;
  try {
    state = await verifyState(url.searchParams.get("state") || "", env.ATTESTATION_SECRET, { now });
  } catch {
    return errorPage(400, "That sign-in link is not valid any more", "Sign-in links work for ten minutes. Start again from the first page.", options);
  }
  if (!sameString(readCookie(request, COOKIE), state.nonce)) {
    return errorPage(400, "This sign-in was started in another browser", "Start again and finish signing in within the same browser window.", options);
  }
  if (url.searchParams.get("error")) {
    return errorPage(403, "Patreon sign-in was cancelled", "Nothing was shared. You can start again whenever you like.", options);
  }
  const code = url.searchParams.get("code") || "";
  if (!code || code.length > 1024) {
    return errorPage(400, "Patreon did not send a sign-in code", "Start again from the first page.", options);
  }

  let identity;
  try {
    const token = await patreonJson(TOKEN_URL, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded", Accept: "application/json", "User-Agent": USER_AGENT },
      body: new URLSearchParams({
        code,
        grant_type: "authorization_code",
        client_id: env.PATREON_CLIENT_ID,
        client_secret: env.PATREON_CLIENT_SECRET,
        redirect_uri: redirectUri(env, url),
      }).toString(),
    });
    if (!token || typeof token.access_token !== "string" || token.access_token === "") throw new Error("no access token");
    // confirm fields and scopes against Patreon's API v2 docs before launch
    const identityUrl = new URL(IDENTITY_URL);
    identityUrl.searchParams.set("include", "campaign");
    identityUrl.searchParams.set("fields[user]", "full_name,vanity,url");
    identityUrl.searchParams.set("fields[campaign]", "vanity,url,creation_name");
    identity = await patreonJson(identityUrl.toString(), {
      headers: { Authorization: `Bearer ${token.access_token}`, Accept: "application/json", "User-Agent": USER_AGENT },
    });
    // The access token goes out of scope here: it is never logged, stored, signed or displayed.
  } catch {
    return errorPage(502, "Patreon could not confirm your sign-in", "Nothing was saved. Please start again in a minute.", options);
  }

  const user = identity && identity.data;
  if (!user || user.type !== "user" || user.id === undefined || user.id === null || String(user.id) === "") {
    return errorPage(502, "Patreon sent an answer this page did not understand", "Nothing was saved. Please start again in a minute.", options);
  }
  const userId = String(user.id);
  const campaignRef = user.relationships && user.relationships.campaign && user.relationships.campaign.data;
  if (!campaignRef || campaignRef.id === undefined || campaignRef.id === null || String(campaignRef.id) === "") {
    return errorPage(403, "No creator page found", "This Patreon account has no creator page, so there is nothing to prove. Sign in with the account that owns the creator page.", options);
  }
  const campaignId = String(campaignRef.id);
  const included = Array.isArray(identity.included) ? identity.included : [];
  const campaign = included.find((item) => item && item.type === "campaign" && String(item.id) === campaignId);
  const campaignAttrs = (campaign && campaign.attributes) || {};
  const userAttrs = user.attributes || {};
  const account = (text(campaignAttrs.vanity) || text(userAttrs.vanity) || userId).toLowerCase();

  const payload = {
    v: 1,
    platform: "patreon",
    account,
    userId,
    campaignId,
    campaignURL: safeHttpsUrl(text(campaignAttrs.url)),
    issue: state.issue,
    iat: now,
    exp: now + ATTESTATION_TTL,
  };
  const attestation = await sign(payload, env.ATTESTATION_SECRET);
  const who = text(userAttrs.full_name);
  const what = text(campaignAttrs.creation_name);
  return page(
    "Ownership confirmed",
    `<p>${who ? `Signed in as <strong>${esc(who)}</strong>. ` : ""}Patreon confirms that you own the creator page
<strong>${esc(account)}</strong>${what ? ` (${esc(what)})` : ""}.</p>
<p>This proof is for GitHub issue <strong>#${esc(state.issue)}</strong> only and works for 7 days.</p>
<p><label for="attestation">Copy all of this text and paste it into the <strong>Patreon attestation</strong>
field of issue #${esc(state.issue)}:</label></p>
<textarea id="attestation" readonly spellcheck="false">${esc(attestation)}</textarea>
<p class="muted">The text names your creator page, your Patreon user id and the issue number, and is public once
pasted. It holds no password and gives nobody access to your Patreon account. This page has already
forgotten your sign-in.</p>`,
    options,
  );
}

export default {
  async fetch(request, env) {
    try {
      const url = new URL(request.url);
      if (request.method !== "GET") {
        return errorPage(405, "Method not allowed", "This page only answers ordinary page visits.", { env, headers: { Allow: "GET" } });
      }
      if (url.pathname === "/") return home(env);
      if (url.pathname === "/login" || url.pathname === "/callback") {
        if (!configured(env)) {
          return errorPage(503, "Sign-in is not set up yet", "The site maintainer has not finished configuring Patreon sign-in.", { env });
        }
        const now = Math.floor(Date.now() / 1000);
        return url.pathname === "/login" ? await login(url, env, now) : await callback(request, url, env, now);
      }
      return errorPage(404, "Page not found", "There is nothing at this address.", { env });
    } catch {
      // No details on purpose: an error message could carry a code or a token.
      return errorPage(500, "Something went wrong", "Nothing was saved. Please start again.");
    }
  },
};
