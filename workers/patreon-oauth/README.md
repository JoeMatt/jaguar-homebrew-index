# Patreon ownership proof (Cloudflare Worker)

The one non-static part of the Jaguar homebrew index. A creator signs in with Patreon, the Worker asks
Patreon which creator page that account owns, and hands back a signed line of text (an *attestation*).
The creator pastes it into the **Patreon attestation** field of their GitHub issue, and a GitHub Action
checks the signature with `scripts/attestation.py`.

No dependencies, Web Crypto only. Nothing is installed to run the tests.

## The flow

1. `GET /` shows a short explanation and a form with one field: the GitHub issue number.
2. `GET /login?issue=42` checks the number, builds a signed `state` value (issue, random nonce, 10-minute
   expiry) and redirects to Patreon's consent screen asking for the `identity campaigns` scopes.
3. `GET /callback?code=...&state=...` checks the `state` signature and expiry, swaps the code for an
   access token, reads the account's identity and creator page, and throws the access token away.
4. If the account owns a creator page, the Worker shows the attestation in a read-only box. If it does
   not, the page says "this Patreon account has no creator page" and nothing is issued.
5. The Action verifies the attestation with the shared secret and checks that its `platform`, `account`
   and `issue` match the claim (`scripts/ownership.py`).

Attestation format (see `specs/CONTRACT.md`):

```
jhi1.<base64url(JSON payload)>.<base64url(HMAC-SHA256(ATTESTATION_SECRET, "jhi1." + payloadB64))>
{"v":1,"platform":"patreon","account":"<vanity, lower-case, or user id>","userId":"...",
 "campaignId":"...","campaignURL":"...","issue":42,"iat":<issued>,"exp":<issued + 7 days>}
```

`account` is the creator page's vanity name, else the user's vanity name, else the Patreon user id.

## Setup

1. On Patreon, open the developer portal ("Clients & API keys") and create an OAuth client (API v2).
   Set its redirect URI to `https://<your worker host>/callback`.
2. In `wrangler.toml`, replace the two placeholders under `[vars]`: `SITE_URL` and
   `PATREON_REDIRECT_URI` (the same redirect URI as in step 1, character for character).
3. Make a signing secret of 32 characters or more, for example `openssl rand -base64 48`.
   The Worker refuses to run with a shorter one.
4. Set the three secrets (each command prompts for the value, so it stays out of shell history):

   ```sh
   npx wrangler secret put PATREON_CLIENT_ID
   npx wrangler secret put PATREON_CLIENT_SECRET
   npx wrangler secret put ATTESTATION_SECRET
   ```

5. Add the same `ATTESTATION_SECRET` value to the GitHub repository:
   Settings > Secrets and variables > Actions > New repository secret, named `ATTESTATION_SECRET`.
6. Deploy with `npx wrangler deploy`. For a local try-out use `npx wrangler dev` with a `.dev.vars`
   file holding the three secrets (keep that file out of git).

Wrangler is not a dependency of this package; `npx` fetches it when you run those commands.

## Before launch

**Confirm the fields and scopes against Patreon's API v2 documentation.** The identity request
(`include=campaign`, `fields[user]=full_name,vanity,url`, `fields[campaign]=vanity,url,creation_name`,
scopes `identity campaigns`) was written from memory and is marked with a comment in `src/index.js`.
In particular confirm that the `campaign` relationship on the identity is the campaign the user
**owns**, not one they are a patron of: the whole proof rests on that.

## Tests

```sh
node --test          # in this folder (Node 22+); Patreon is a stub, no network is used
python3 -m unittest discover -s tests -p 'test_attestation.py' -v    # in the repo root
```

Both suites hold the same fixed vector (secret `test-secret`, one payload, one expected token), so a
token signed by the Worker code verifies in Python and the reverse.

## What is stored

Stored by the Worker: nothing. No KV, D1, R2 or Durable Objects, and no `console.log` calls.

Kept in the visitor's browser: one cookie, `__Host-jhi-state`, holding the random nonce from `state`.
It is `HttpOnly`, `Secure`, `SameSite=Lax`, lasts 10 minutes and is cleared at `/callback`. It ties the
round trip to the browser that started it, so a sign-in link made by someone else cannot be finished
in a creator's browser.

Never kept, logged or shown: the Patreon access token (used for one request, then dropped), the
authorization code, the client secret and the signing secret. The refresh token Patreon returns is
ignored.

Made public by the creator when they paste the attestation: the creator page name, Patreon user id,
campaign id and URL, the issue number and two timestamps. No email address is requested or read.

## Security notes

- The attestation is bound to one issue number and expires after 7 days. The Action must compare
  `platform`, `account` and `issue` with the claim; the signature alone only says the Worker issued it.
- `state` and attestations are signed with the same secret under different prefixes (`state.` and
  `jhi1.`), so one can never be passed off as the other. Signatures are checked with
  `crypto.subtle.verify` (JS) and `hmac.compare_digest` (Python), both constant time.
- The verifier checks the HMAC over the payload segment exactly as received and never re-serialises
  it. An empty secret is refused on both sides, so a missing GitHub secret cannot verify anything.
- Only `GET` is answered; unknown paths are 404. Every value placed in HTML is escaped. Error pages
  are fixed text: no stack traces and no upstream response bodies.
- Every response carries `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline';
  form-action 'self' https://www.patreon.com` (plus `frame-ancestors 'none'; base-uri 'none'`),
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
  There is no JavaScript on any page.
- The authorization code arrives in the callback URL. Leave Workers Logs and Logpush off for this
  Worker (they are off unless you enable them) so request URLs are not recorded. Codes are single-use
  and short-lived in any case.
- Anyone who holds `ATTESTATION_SECRET` can mint attestations. If it leaks, set a new value in both
  places; every attestation issued before that stops verifying, and creators simply sign in again.
- Proof of a Patreon page says who controls that page, not that their uploads are theirs to share.
  Pull requests are still reviewed by a person.
