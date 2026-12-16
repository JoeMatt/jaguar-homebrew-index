// Signed ownership attestations + the short-lived OAuth state value.
// Pure functions on Web Crypto (crypto.subtle): the same file runs in the Worker and under `node --test`.
// Mirrors scripts/attestation.py; see specs/CONTRACT.md for the format:
//   jhi1.<b64url(JSON payload)>.<b64url(HMAC-SHA256(secret, "jhi1." + payloadB64))>   (no padding)

export const PREFIX = "jhi1";

const B64URL_RE = /^[A-Za-z0-9_-]+$/;
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });

export class AttestationError extends Error {
  constructor(reason) {
    super(reason);
    this.name = "AttestationError";
  }
}

export function b64urlEncode(bytes) {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

// Strict: alphabet, length and canonical spelling are all checked.
export function b64urlDecode(text) {
  if (typeof text !== "string" || !B64URL_RE.test(text) || text.length % 4 === 1) {
    throw new AttestationError("bad base64");
  }
  const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4);
  const bytes = Uint8Array.from(atob(padded), (ch) => ch.charCodeAt(0));
  if (b64urlEncode(bytes) !== text) throw new AttestationError("bad base64");
  return bytes;
}

async function hmacKey(secret, usage) {
  if (typeof secret !== "string" || secret === "") throw new AttestationError("no secret configured");
  return crypto.subtle.importKey("raw", encoder.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, [usage]);
}

async function mac(secret, message) {
  const key = await hmacKey(secret, "sign");
  return b64urlEncode(new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(message))));
}

// crypto.subtle.verify compares in constant time.
async function macMatches(secret, message, signatureBytes) {
  const key = await hmacKey(secret, "verify");
  return crypto.subtle.verify("HMAC", key, signatureBytes, encoder.encode(message));
}

const isInt = (value) => Number.isInteger(value);
const isText = (value) => typeof value === "string" && value !== "";

function checkPayload(payload, now) {
  if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
    throw new AttestationError("payload is not an object");
  }
  if (payload.v !== 1) throw new AttestationError("unsupported version");
  for (const key of ["platform", "account", "userId"]) {
    if (!isText(payload[key])) throw new AttestationError(`missing field: ${key}`);
  }
  for (const key of ["campaignId", "campaignURL"]) {
    if (!(key in payload) || !(payload[key] === null || typeof payload[key] === "string")) {
      throw new AttestationError(`missing field: ${key}`);
    }
  }
  if (!isInt(payload.issue) || payload.issue < 1) throw new AttestationError("missing field: issue");
  for (const key of ["iat", "exp"]) {
    if (!isInt(payload[key])) throw new AttestationError(`missing field: ${key}`);
  }
  if (payload.exp <= now) throw new AttestationError("expired");
}

const nowSeconds = (now) => (now === undefined || now === null ? Math.floor(Date.now() / 1000) : Math.floor(now));

/** Sign an already-serialised payload (tests and the cross-language vector). */
export async function signRaw(payloadJson, secret) {
  const body = b64urlEncode(encoder.encode(payloadJson));
  return `${PREFIX}.${body}.${await mac(secret, `${PREFIX}.${body}`)}`;
}

export async function sign(payload, secret) {
  return signRaw(JSON.stringify(payload), secret);
}

/** Resolve to the payload of a genuine, unexpired token; reject with AttestationError otherwise. */
export async function verify(token, secret, { now } = {}) {
  if (typeof token !== "string") throw new AttestationError("not a string");
  const parts = token.trim().split(".");
  if (parts.length !== 3) throw new AttestationError("wrong segment count");
  const [prefix, body, signature] = parts;
  if (prefix !== PREFIX) throw new AttestationError("wrong prefix");
  const raw = b64urlDecode(body);
  const signatureBytes = b64urlDecode(signature);
  // HMAC over the received payload segment exactly as sent (never re-serialised).
  if (!(await macMatches(secret, `${PREFIX}.${body}`, signatureBytes))) throw new AttestationError("bad signature");
  let payload;
  try {
    payload = JSON.parse(decoder.decode(raw));
  } catch {
    throw new AttestationError("bad JSON");
  }
  checkPayload(payload, nowSeconds(now));
  return payload;
}

// --- OAuth state: b64url(JSON {issue, nonce, exp}) + "." + HMAC(secret, "state." + that) ---
// The "state." / "jhi1." prefixes keep the two uses of the secret from being swapped for one another.

export async function signState(data, secret) {
  const body = b64urlEncode(encoder.encode(JSON.stringify(data)));
  return `${body}.${await mac(secret, `state.${body}`)}`;
}

export async function verifyState(state, secret, { now } = {}) {
  if (typeof state !== "string") throw new AttestationError("bad state");
  const parts = state.split(".");
  if (parts.length !== 2) throw new AttestationError("bad state");
  let raw;
  let signatureBytes;
  try {
    raw = b64urlDecode(parts[0]);
    signatureBytes = b64urlDecode(parts[1]);
  } catch {
    throw new AttestationError("bad state");
  }
  if (!(await macMatches(secret, `state.${parts[0]}`, signatureBytes))) throw new AttestationError("bad state signature");
  let data;
  try {
    data = JSON.parse(decoder.decode(raw));
  } catch {
    throw new AttestationError("bad state");
  }
  if (data === null || typeof data !== "object" || !isInt(data.issue) || data.issue < 1 || !isText(data.nonce) || !isInt(data.exp)) {
    throw new AttestationError("bad state");
  }
  if (data.exp <= nowSeconds(now)) throw new AttestationError("state expired");
  return data;
}
