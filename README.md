# Jaguar homebrew index

An index of Atari Jaguar homebrew that links to where authors already host their work.
It hosts no game files. Each entry is a small JSON file with the project's releases,
build variants, download links and checksums.

Status: starter code. The unit tests pass offline. The workflows have not run on GitHub
and the Worker has not been deployed. `publishers/example-dev.json`,
`entries/example-dev/jag-demo.json` and `benchmarks/example-dev/jag-demo.json` are made-up fixtures.

## How it works

1. A publisher fills in an issue form (submit an entry, add a release, claim a profile).
2. An Action verifies they control the project, checks every link and checksum, and opens a pull request.
3. A maintainer reads the report in the pull request and merges. Nothing merges by itself.
4. The merge rebuilds the static site, `catalog.json` and the RSS and JSON feeds, and deploys them to Cloudflare Pages.

A nightly job re-checks ownership proofs, links and checksums and refreshes vote counts.
A separate job runs eligible ROMs headless and records benchmark numbers.

## Ownership proofs

The token is `jhi-verify-<issue number>`.

| Platform | Proof |
| --- | --- |
| GitHub | Open the issue from the account that owns the repo, or commit `.jaguar-homebrew-index` containing the token |
| Codeberg | Commit `.jaguar-homebrew-index` containing the token |
| itch.io | Put the token on the game or profile page |
| Own site | Serve the token at `/.well-known/jaguar-homebrew-index.txt` |
| Patreon | Sign in through the Worker and paste the attestation into the form |

After adding the token, comment `/verify` on the issue. A maintainer can comment `/approve` instead.

## Layout

| Path | Contents |
| --- | --- |
| `publishers/`, `entries/`, `benchmarks/` | Data files |
| `schema/` | JSON Schemas |
| `.github/ISSUE_TEMPLATE/`, `.github/workflows/` | Forms and automation |
| `scripts/` | Python 3 scripts, standard library only |
| `site/` | CSS and JS copied into the build |
| `workers/patreon-oauth/` | Patreon sign-in Worker |
| `specs/` | `CONTRACT.md` (interfaces and output files), `BENCHMARKS.md` |
| `tests/` | Offline unit tests |

## Run it locally

```sh
python3 -m unittest discover -s tests        # Python tests
(cd workers/patreon-oauth && node --test)    # Worker tests
python3 scripts/validate.py                  # validate all data files
bash scripts/build.sh                        # build the site and feeds into dist/
python3 -m http.server -d dist 8000          # preview at http://localhost:8000
```

## Going live

Repository settings:

- Actions > General > "Allow GitHub Actions to create and approve pull requests": on
- Variables: `SITE_URL`, `CF_PAGES_PROJECT`, and for benchmarks `BENCH_CMD`, `VJ_REF`
- Secrets: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `ATTESTATION_SECRET`
- Replace the placeholder owner in `.github/CODEOWNERS`

Cloudflare:

- Create a Pages project with the name in `CF_PAGES_PROJECT` (direct upload; the deploy workflow pushes `dist/`)
- Deploy `workers/patreon-oauth` and set its three secrets (see its README)

Before launch:

- Confirm the Patreon scopes and fields in the Worker against Patreon's API documentation
- Wire `BENCH_CMD` to the Virtual Jaguar headless runner once the profiler lands
- Delete the example fixtures
- Choose a licence for the code and one for the index data

## Feeds

| Path | Use |
| --- | --- |
| `/catalog.json`, `/catalog.min.json` | Every entry with its latest release, votes and benchmark summary |
| `/api/v1/entries/<publisher>/<slug>.json` | Full entry: all releases, variants, checksums, benchmark runs |
| `/publishers.json`, `/api/v1/publishers/<slug>.json` | Publishers |
| `/feed.xml`, `/feed.json` | Newest releases (RSS 2.0, JSON Feed 1.1) |
| `/publishers/<slug>/feed.xml`, `/feed.json` | One publisher's releases |
| `/llms.txt` | Plain-text description of the site and its data files |

## Credits

The layout follows Provenance-Emu/skins, the catalog behind emuskins.com. The games list that leads
each row with a measurement was inspired by Budfolk's Atari Jaguar Almanac (atari-jaguar.com);
no text, data or code from that site is used here.
