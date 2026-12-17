# Build contract (shared by every script in this repo)

Mirrors the layout of Provenance-Emu/skins (emuskins.com): Python 3.12 stdlib-only scripts in
`scripts/`, unittest tests in `tests/`, issue forms + Actions in `.github/`, a Worker in `workers/`.
Differences: build output goes to `dist/` (git-ignored, deployed to Cloudflare Pages), and the index
hosts no game files, only links + checksums.

Run tests: `python3 -m unittest discover -s tests -v` (no network in tests; inject fakes).
Scripts are run from the repo root as `python3 scripts/<name>.py`; they import siblings with plain
`import common` (scripts/ is on sys.path when run that way; tests insert `scripts/` into sys.path).

## Data files (source of truth, reviewed by PR)

- `publishers/<slug>.json`  -> schema/publisher.schema.json
- `entries/<publisher-slug>/<entry-slug>.json` -> schema/entry.schema.json  (`id` == "<publisher>/<slug>")
- `blocklist.json` -> {"publishers": [slug], "hosts": [hostname], "entries": [id]}
- `link-health.json` -> written by scripts/recheck.py: {"checkedAt": ISO, "entries": {id: [{"path","level","message"}]}, "proofs": {"<publisher>:<platform>:<account>": {"ok": bool, "detail": str}}}

See `publishers/example-dev.json` and `entries/example-dev/jag-demo.json` for worked examples.
Dates are `YYYY-MM-DD`. All URLs are https. Field names are camelCase with `URL` upper-case (as on emuskins).

### Asset rules
- `direct: true`  -> `downloadURL` is the file itself; `sha256` (64 lowercase hex) and `fileSize` (bytes) are REQUIRED.
- `direct: false` -> `downloadURL` is a landing page (itch.io page, Patreon post, shop); no checksum.
- `access`: free | name-your-price | paid | patron.
- `variant`: short slug for the build variant (ntsc, pal, cart, cd, jaggd, skunkboard, debug, ...). One release
  may carry many assets; (variant, format) should be unique inside a release.
- A direct downloadURL should be "in scope": under one of the publisher's verified accounts
  (`ownership.url_in_scope`). Out-of-scope URLs are a WARNING for the human reviewer, not an error.

## Verification token
- Token string: `jhi-verify-<issue number>` (`common.token_for_issue(n)`), where the issue is the publisher's claim
  (or first submission) issue. Stored in `accounts[].proof.token` so the nightly recheck can look for it again.
- GitHub / Codeberg: file `.jaguar-homebrew-index` (`common.VERIFY_FILE`) at the root of the default branch of a repo
  the account owns, containing the token. GitHub shortcut: issue author == repo owner (or public org member) -> method `issue-author`, no file needed.
- itch.io: token text anywhere on the game page or profile page HTML -> method `page-token`.
- Direct URL / own website: `https://<host>/.well-known/jaguar-homebrew-index.txt` containing the token -> method `well-known`.
- Patreon: signed attestation from the OAuth Worker pasted into the issue -> method `oauth`.
- Fallback: maintainer comments `/approve` -> method `maintainer`.

## Python interfaces (do not change signatures; add helpers freely)

`scripts/common.py` (written already — read it): ROOT, PUBLISHERS_DIR, ENTRIES_DIR, DIST_DIR, VERIFY_FILE,
TOKEN_PREFIX, SITE_URL, USER_AGENT, token_for_issue, load_json, write_json, load_publishers, load_entries,
load_blocklist, slugify, today, entry_path, publisher_path.

`scripts/polite_http.py` (agent A)
- `class FetchError(Exception)`
- `@dataclass Response: status: int; headers: dict[str,str] (lower-cased keys); body: bytes; url: str (final URL)`; `.text` property (utf-8, errors=replace)
- `is_public_https_url(url) -> bool`  (https only; rejects IP literals, localhost, .local/.internal, userinfo, non-443 ports)
- `fetch(url, *, method="GET", max_bytes=2_000_000, timeout=20, headers=None) -> Response`  never raises on HTTP status; raises FetchError on network error / disallowed URL / redirect to a disallowed URL
- `sha256_stream(url, *, max_bytes=64*1024*1024, timeout=120) -> tuple[str, int]`  (hex digest, size); raises FetchError (also when larger than max_bytes or status != 200)

`scripts/attestation.py` (agent D)
- `class AttestationError(Exception)`
- `sign(payload: dict, secret: str) -> str`; `verify(token: str, secret: str, *, now: int | None = None) -> dict`
- Format: `jhi1.<b64url(JSON payload, no padding)>.<b64url(HMAC-SHA256(secret, "jhi1." + payloadB64), no padding)>`
- Payload: {"v":1,"platform":"patreon","account":"<creator vanity, lower-case, or user id>","userId":str,"campaignId":str|null,"campaignURL":str|null,"issue":int,"iat":int,"exp":int}
- The Worker (workers/patreon-oauth) signs with secret `ATTESTATION_SECRET`; the Action reads the same value from the repo secret `ATTESTATION_SECRET`.

`scripts/ownership.py` (agent A)
- `@dataclass Result: ok: bool; method: str; detail: str; needs_maintainer: bool = False`
- `verify(account: dict, *, token: str, issue_author: str | None = None, attestation_token: str | None = None, fetch=polite_http.fetch, env=os.environ) -> Result`
  `account` = {"platform": github|codeberg|itch|patreon|url, "account": str, "url": str, "location": optional URL of the repo/page to check}
- `url_in_scope(url: str, publisher: dict) -> bool`  (only accounts whose proof.status == "verified" count)
- `platform_of(url: str) -> str`  (github|codeberg|itch|patreon|url)

`scripts/check_links.py` (agent A)
- `@dataclass Finding: level: str ("error"|"warning"); path: str; message: str`
- `check_entry(entry: dict, *, publisher: dict | None = None, fetch=polite_http.fetch, sha256_stream=polite_http.sha256_stream, verify_checksums=True) -> list[Finding]`
- CLI: `python3 scripts/check_links.py [--all | FILE...] [--no-checksums] [--json OUT]`, exit 1 on any error-level finding.

`scripts/recheck.py` (agent A) — nightly. CLI: `python3 scripts/recheck.py [--report PATH] [--no-checksums]`.
Re-verifies every publisher account proof with its stored token/location and re-checks every entry; writes `link-health.json`;
updates `proof.lastCheckedAt`, `proof.failCount`, and flips `proof.status` to "failing" after 3 consecutive failures (back to "verified" on success);
writes a markdown summary to --report; appends `failures=<n>` and `changed=true|false` to `$GITHUB_OUTPUT` when set. Never deletes data.

`scripts/validate.py` (agent C)
- `validate_publisher(pub: dict) -> list[str]`; `validate_entry(entry: dict, publishers: dict | None = None) -> list[str]` (error strings; empty == valid)
- Implements the checks in schema/*.json without third-party packages (a small JSON-Schema subset validator is fine) plus: id/path consistency,
  publisher exists, asset rules above, unique release versions, blocklist.
- CLI: `python3 scripts/validate.py [FILE...]` (no args = everything), exit 1 on errors.

`scripts/issue_form.py` (agent B): `parse(body: str) -> dict[str, str]` keyed by the form field's `### Label` text; "_No response_" -> "".

`scripts/process_submission.py`, `scripts/process_claim.py` (agent B) — read env `ISSUE_BODY`, `ISSUE_NUMBER`, `ISSUE_AUTHOR`, optional `REPORT_PATH`;
write/modify data files in the working tree; write a markdown report (what was verified, what needs a human, warnings);
append to `$GITHUB_OUTPUT`: `status=ok|needs-info|rejected`, `branch=<name>`, `paths=<space separated>`, `title=<PR title>`.
The workflow (not the script) commits, pushes the branch and opens the PR with `gh`.

`scripts/build_catalog.py`, `scripts/build_site.py`, `scripts/generate_feeds.py` (agent C) — write to `dist/`:
- `catalog.json` {"version":1,"lastUpdated":ISO,"totalEntries":n,"entries":[summary]} and `catalog.min.json`
  summary = id, slug, publisher, publisherName, publisherVerified(bool), title, summary, kind, status, distribution ("full-rom" or "patch"), tags, hardware, license, iconURL,
  latestRelease {version,date,channel,assets[]}, releaseCount, addedAt, updatedAt, url (HTML page), apiURL
- `publishers.json`, `api/v1/entries/<publisher>/<slug>.json` (full entry + publisher summary), `api/v1/publishers/<slug>.json` (publisher + its entry summaries)
- `feed.xml` (RSS 2.0, newest 50 releases, one item per release, enclosure for the first free direct asset), `feed.json` (JSON Feed 1.1),
  `publishers/<slug>/feed.xml` + `feed.json` (subscribe to one publisher)
- HTML: `index.html` (client-side search/filter over catalog.min.json), `entries/<publisher>/<slug>/index.html`, `publishers/<slug>/index.html`, `404.html`,
  `style.css`, `sitemap.xml`, `robots.txt`, `llms.txt`, `_headers` (CORS `Access-Control-Allow-Origin: *` for json/xml)
- Hidden publishers (`hidden: true`) and blocklisted items are left out. Escape everything; data is untrusted.
- Base URL from env `SITE_URL` (common.SITE_URL).

## Addendum: votes, benchmarks, extra entry fields

- Entry gains optional `testedOn` (array of `hardware` | `emulator`) and `allowBenchmark` (boolean, default true).
- `votes.json` -> {"updatedAt": ISO, "votes": {"<entry id>": n}}, written nightly by `scripts/update_votes.py` from the
  thumbs-up reactions on each entry's submission issue. `common.load_votes(root=None) -> dict[str, int]`.
- `benchmarks/<publisher>/<slug>.json` -> schema/benchmark.schema.json, written only by `scripts/run_benchmarks.py --ingest`.
  See specs/BENCHMARKS.md. The build copies the runs into `api/v1/entries/...` as `benchmarks` and a one-line
  `benchmark` summary into each catalog entry.
- `dist/games/index.html` is the one-row-per-game list that leads with the measured frame rate.
- Entry gains optional `distribution` (default `full-rom`): `full-rom` (the author's own complete ROM or image) or `patch` (a patch file
  only). A patch entry requires `patchBase` {title, region?, version?, fileName?, crc32?, sha1?, sha256?, notes?} naming
  the exact base ROM, and every asset format must be a patch format (bps, ips, ups, xdelta, vcdiff, ppf, aps, or `page`
  for a landing or web patcher page). A hack (`kind` or `provenance.type` = hack) must be a patch. The index never links a base ROM.
  The catalog summary carries `distribution`.
