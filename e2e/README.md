# Pi Stack E2E Suite (`groundtruth/e2e/`)

Isolated Linux Docker end-to-end integration tests exercising the real assembled stack:

- **`provimux`** Go gateway binary (built offline from a tagged ref)
- **`site`** (`providers.dev`) Cloudflare Worker handler (`scripts/serve-local.ts`) over `data/published/`
- **`pi-provimux`** and **`pi-cache-keeper`** `npm pack` `.tgz` tarballs extracted strictly outside `node_modules` (`ext-gateway` / `ext-keeper`)
- **`@earendil-works/pi-coding-agent`** + **`@earendil-works/pi-ai`** (`1.11.0` by default)

Offline tests run inside `--network none` with all 9 vendor LLM hosts plus `providers.dev` mapped to `127.0.0.1` and served by an ephemeral self-signed CA + HTTP/2 + HTTP/1.1 + WebSocket TLS fake on port `443`. Ports `8317` and `8787` are hard-refused, Docker never publishes ports (`-p`), and zero live paid LLM API requests are ever made.

## 1. Build `provimux` Offline

Build the static Linux arm64 binary from a `git archive` inside an offline (`--network none`) Go container using your local Go module cache:

```bash
./scripts/build-provimux.sh \
  --repo /path/to/provimux-repo \
  --ref <git-ref>
```

`--ref` is required: the suites read `/v1/provimux/readings/v3`, so it names a Provimux that serves it (8.1.25-pmx.3 or later), and the two tarballs below are packs of `pi-provimux` (which reads the gateway's readings alone) and `pi-cache-keeper` (the gateway's models' readings through the bridge, `/api/v3` for Pi's own routes) that speak `provimux:bridge:v5`.

Outputs `e2e/.artifacts/provimux-linux-arm64` (gitignored) and records the exact resolved commit in `provimux-linux-arm64.sha256ref`. Pass `--force` to rebuild unconditionally, or `--out <path>` to write elsewhere.

## 2. Pack Extension Tarballs Cleanly

To avoid leaving files in your extension working trees, pack from a clean `git archive` into gitignored `e2e/.artifacts/`:

```bash
mkdir -p .artifacts
ART_DIR="$(pwd -P)/.artifacts"
TMP_PACK="$(mktemp -d)"
git -C /path/to/gateway-repo archive HEAD | tar -xf - -C "$TMP_PACK"
(cd "$TMP_PACK" && npm pack --pack-destination "$ART_DIR")
rm -rf "${TMP_PACK:?}"
```

Repeat for `pi-cache-keeper` into `.artifacts/`.

## 3. Build / Rebuild the Docker Image (Pi Upgrade Testing)

`scripts/run.sh` builds `pi-stack-e2e:local` automatically on first run (`BUILD_IMAGE=auto`). To test against a newer Pi release without editing `package.json`, override `PI_VERSION`:

```bash
docker build --build-arg PI_VERSION=1.11.0 -t pi-stack-e2e:1.11.0 .
IMAGE_NAME=pi-stack-e2e:1.11.0 BUILD_IMAGE=never ./scripts/run.sh
```

Or trigger a rebuild directly through `run.sh`:

```bash
BUILD_IMAGE=always PI_VERSION=1.11.0 ./scripts/run.sh
```

## 4. Run the Offline Suite (`PDEV_SOURCE=local`, `--network none`)

```bash
SITE_DIR=/path/to/site \
PI_PROVIMUX_TGZ=.artifacts/pi-provimux-<version>.tgz \
PI_CACHE_KEEPER_TGZ=.artifacts/pi-cache-keeper-<version>.tgz \
./scripts/run.sh
```

Run a single test file by passing its container-relative path:

```bash
SITE_DIR=/path/to/site \
PI_PROVIMUX_TGZ=.artifacts/pi-provimux-<version>.tgz \
PI_CACHE_KEEPER_TGZ=.artifacts/pi-cache-keeper-<version>.tgz \
./scripts/run.sh tests/03-bridge-coalescing.test.ts
```

Test files execute sequentially (`--test-concurrency=1`) because the TLS vendor fake binds `127.0.0.1:443` inside the container. In local mode, `06-live-site-canary.test.ts` is skipped automatically.

## 5. Run the `$0` Live Canary (`PDEV_SOURCE=live`)

Checks read-only static JSON on `https://providers.dev/api/v3` (and that `/api/v2` answers `404`) while disabling external DNS inside the container (`--dns 127.0.0.1`), pinning `providers.dev` to its host-resolved IPv4 via `--add-host`, keeping **all 9 vendor LLM hosts mapped to `127.0.0.1`**, refusing any target other than `tests/06-live-site-canary.test.ts`, and recording every Node socket connect via `src/harness/preload.mjs`:

```bash
PI_PROVIMUX_TGZ=.artifacts/pi-provimux-<version>.tgz \
PI_CACHE_KEEPER_TGZ=.artifacts/pi-cache-keeper-<version>.tgz \
npm run test:live-site
```

## Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `PDEV_SOURCE` | `local` | `local` (`--network none` + `siteWorker`) or `live` (`06-live-site-canary.test.ts` only; Docker bridge with `--dns 127.0.0.1`, `providers.dev` pinned via `--add-host`, all 9 vendor hosts still mapped to `127.0.0.1`). |
| `PROVIMUX_BIN` | `.artifacts/provimux-linux-arm64` | Host path to the Linux `provimux` binary mounted read-only at `/opt/bin/provimux`. |
| `SITE_DIR` | *(unset)* | Host path to the `site` checkout containing `scripts/serve-local.ts` and `data/published/`, mounted read-only at `/opt/site`. |
| `PI_PROVIMUX_TGZ` | *(unset)* | Host path to the packed `pi-provimux` `.tgz` tarball (or unpacked dir); alias: `E2E_GATEWAY_EXT`. |
| `PI_CACHE_KEEPER_TGZ` | *(unset)* | Host path to the packed `pi-cache-keeper` `.tgz` tarball (or unpacked dir); alias: `E2E_KEEPER_EXT`. |
| `PI_VERSION` | `1.11.0` | Docker `ARG PI_VERSION` used when building the image. |
| `IMAGE_NAME` | `pi-stack-e2e:local` | Docker image tag run by `scripts/run.sh`. |
| `BUILD_IMAGE` | `auto` | `auto`, `always` (`1`/`true`), or `never` (`0`/`false`). |
| `MOUNT_SOURCE` | `1` | Mount `src/` and `tests/` read-only into `/app` so edits run without rebuilding the image. |

## Test Suites

| File | Coverage |
| --- | --- |
| `tests/00-harness-self.test.ts` | Container guard, forbidden ports, `--network none` egress block, `preload.mjs`, child env sanitization, TLS/h2/h1/WS/zstd fake, offline `provimux` boot. |
| `tests/01-providers-dev-catalog.test.ts` | Flagship `/api/v3/` shards across `provimux`, `pi-provimux`, standalone Keeper, and paired Pi; conditional regimes; `304` revalidation & `503` fail-open; skew single-retry & offline/503 disk fallback. |
| `tests/02-mixed-accounts.test.ts` | Provimux single-model alias alongside 6 direct vendor accounts at real default URLs; zero key/header bleed; byte-identical decoded request bodies; `models.json` `modelOverrides` sync & mode preservation; `cacheWarming: "idle"` ownership; `cli.js` subprocess smoke run. |
| `tests/03-bridge-coalescing.test.ts` | `provimux:bridge:v5` in both load orders; the gateway's readings asked once (`/meta` and each shard) for both extensions, a direct Pi route's from providers.dev into Keeper's own copy; `0600` single-generation cache files; standalone Keeper (`cache-keeper-readings.json`) and gateway (`provimux-readings.json`, from the gateway alone) caches; `--api-key` `rebindPending` hold & settlement; `force`/`shouldCommit` forwarding to the gateway's readings; wrong-key fail-closed; `/v1/models` protocol negotiation (`3`, `406`, native). |
| `tests/04a-routing-and-receipts.test.ts` | Equal-priority synthetic Claude OAuth + fallback API key; SSE & JSON receipt stripping; `included` to `usage_credits` transition; Bolt Savings v2; tool-call 2-request/2-receipt count; OAuth refresh on `platform.claude.com`; upstream spoof stripping; missing correlation, SSE EOF, & Codex WS drop fail-closed; `unattributed_ordinary` clearing; marker stability across `kv.db` restart. |
| `tests/04b-keeper-pin-and-compaction.test.ts` | Guarded `POST /v1/provimux/keeper/messages` `200`/`412`/`400` and post-restart `412` (`0` fallback calls); pooled alias refusal; unregistered/replayed one-shot permit block; `unpinned_responses` warming; full cached compaction in both extension load orders. |
| `tests/05-isolation-and-lifecycle.test.ts` | Same-process multi-folder SDK host with shared `EventBus` & copied `sessionId`; reload during in-flight fetch isolation; `Symbol.for` runtime container hygiene; zero `PI_CACHE_RETENTION` mutation; Codex WS socket partitioning; pinned live URLs on second `modelRuntime.login()`; credentials store immutability & mode preservation. |
| `tests/06-live-site-canary.test.ts` | Live `https://providers.dev/api/v3` `$0` canary (`PDEV_SOURCE=live` only) with `ETag`/`304`, `/api/v2` answering `404`, strict parse across `provimux` and both extensions, and `preload.mjs` check for `0` non-loopback vendor connects. |
| `tests/07-gateway-readings.test.ts` | The readings from the Provimux gateway alone (`/v1/provimux/readings/v3`, `provimux-readings.json`): providers.dev, healthy and newer, never asked; the gateway's bytes verbatim with `304` revalidation; an older gateway copy kept out; `503` unavailable/disabled, `/meta` `404`, `500`, refused and a missing shard leave the held copy and never reach providers.dev; Keeper's route split (gateway models over the bridge, a direct Pi route from providers.dev into `cache-keeper-readings.json`); a `/gw` sub-path and a refused off-origin redirect; `PI_OFFLINE=1`; #8: the installed tarballs hold the verified `readings/` manifest (`src/fixtures/readings-shared.sha256`) on both sides, the main-branch mirror rule, so pack both from `main`. |
| `tests/08-readings-manifest.test.ts` | Host, no Docker. The manifest check refusing a missing, extra, divergent (one byte) or stale file and a malformed manifest; `pi-provimux` `main` and `pi-cache-keeper` `main` holding the manifest, which is byte-identical to both packages' copies. |
| `tests/09-readings-release-compat.test.ts` | Host, no Docker. The candidate pair (both `main` by default), unpacked from git and booted together in Pi 1.11.0 over `provimux:bridge:v5` against in-process gateway (`/v1/provimux/readings/v3`) and providers.dev (`/api/v3`) answers: the manifest on both sides, every fixture shard held to both packages' own v3 validators, reading-name registration from the gateway's readings alone with its format-2 cache (earlier versions' copies left as they were), the keep-warm gate by lifetime source, the gateway's readings failing without providers.dev being asked, and Keeper's direct Pi route read from providers.dev into `cache-keeper-readings.json`; each package's newest release and an older one beside the other candidate, in both load orders; and Keeper's own tests that need a `pi-provimux` checkout beside it, run on both candidates' trees with none skipped. |
| `tests/10-cross-repo-contracts.test.ts` | Host, no Docker. Verifies `scripts/check-contracts.mjs` in standalone mode (groundtruth pin checked, absent siblings skipped), `--require-siblings` failure, and a synthetic 4-sibling workspace covering `sync-readings-shared.mjs --check`, all 5 `examples.json` copies, and the `provimux:bridge:v5` directional `tsc --noEmit` probe. |

## Host Checks Without Docker (`08`, `09`)

`08` and `09` run with Node alone, beside sibling `pi-provimux` and `pi-cache-keeper` git checkouts (`../pi-provimux` and `../pi-cache-keeper` from the repository root, or `PI_PROVIMUX_REPO` / `PI_CACHE_KEEPER_REPO`). They read tags and branches with `git archive`, make no npm or network request, and skip what needs a checkout when there is none (inside the container):

```bash
node --test --test-concurrency=1 tests/08-readings-manifest.test.ts tests/09-readings-release-compat.test.ts
```

`CANDIDATE_GATEWAY_REF` and `CANDIDATE_KEEPER_REF` select the package refs for `08` and `09`. Unset refs default to `main`. To override the shared default for `08`, set `READINGS_MAIN_REF`. `HEAD` names each checkout's own current commit, for a pair of branches under review.

Two rules, kept apart:

- **The `main` mirror** (`07` #8, `08`): every shared `readings/*.ts` is byte-identical in both packages and listed with its SHA-256 in `src/fixtures/readings-shared.sha256`, the same file as `pi-provimux/test/readings-shared.sha256` and `pi-cache-keeper/tests/readings-shared.sha256`; only `identity.ts` (each package's) and `fallback.ts` (`pi-provimux`'s gateway readings client) are left out. A change to a shared file updates the file in both packages and the three manifests together.
- **The candidate pair** (`09`): the two refs under test, unpacked from git, must hold the manifest and work together end to end. The partial upgrade cases pair each candidate with the other package’s newest release, which must work with it, and with an older one, whose incompatible bridge must stay detached. After a release, name its tag there: a test fails while the checkout has a higher `vX.Y.Z` tag than the one named, or no tags at all.

To compare both source checkouts and all three manifests without writing, run `node scripts/sync-readings-shared.mjs --check` from `e2e/` (pass `--manifest <file>` to verify against an alternate manifest). `--check` compares against the committed manifest so unexpected extra `.ts` files in either `readings/` directory fail with their exact path. Use `--from ppmx` or `--from pck` to copy the shared files from that package to the other and regenerate the manifests. Both modes accept `--ppmx <dir>` and `--pck <dir>` for alternate checkout roots. This developer tool is independent of extension builds and installs.

To run the full cross-repo contract check from `e2e/`, run `node scripts/check-contracts.mjs` (pass `--require-siblings` in paired CI so absent sibling checkouts fail instead of skipping, and `--workspace <dir>` when siblings live outside the parent directory). It prints the exact commit SHA exercised for each checkout, runs `sync-readings-shared.mjs --check`, checks all five `examples.json` copies against `harness/reading-examples.pin.json` byte-for-byte, and runs a `tsc --noEmit` directional assignability probe across `provimux:bridge:v5` (`Host.ProvimuxBridgeV5`, `ConfirmedTurnOutcomeEvent`, `KeeperTurnOutcome`, Keeper `discover` -> Host, and Host `ready` -> Keeper).

### In CI

`.github/workflows/cross-repo-contracts.yml` checks out `main` of all five repositories side by side, every day at 06:15 UTC and by hand (`gh workflow run cross-repo-contracts.yml`), installs `e2e/`'s dependencies from its lockfile (`npm ci`), and runs, with no credential and no provider request:

1. `check-contracts.mjs --require-siblings`;
2. suites `08`, `09` and `10`, where a skipped test fails the job;
3. the site's `npm run data`, which builds its API v3 files;
4. Provimux's `cmd/provimux-entry-hosts -check`: its table of API hosts (`entry_hosts_gen.go`) against the `api_key_hosts` of the `meta.json` just built, through a manifest made for that file (the one Provimux commits pins the dataset the table was last reviewed on);
5. the site's `npm run check:clients` with `--header-only`: the API v3 files, and the built `examples.json` against each client's copy;
6. `harness/listed_schema.py listed.json --max-age-days 2`, also when a step before it failed: no provider's list in `listed.json` is older than 2 days (`docs/discovery.md`). `ci` does not check the age.

A failed daily run opens one issue, "cross-repo-contracts: daily run failed", and the next daily run that succeeds closes it. A run by hand does neither.

The site's client check does not compare the values `pi-provimux` and `pi-cache-keeper` show with the site's. That needs a gateway (`--provimux <binary>`), and such a run also fails while Provimux's catalog lacks a model the site lists, or while the site names an older Provimux release than the one given. Run it by hand from the site before a release.

## Typecheck, Lint & `scan_secrets.py` Rules

```bash
npm run typecheck
npm run lint
```

Before committing to `groundtruth`, every tracked file must pass `harness/scan_secrets.py` unchanged:

- **No token-shaped literals** (assemble synthetic keys dynamically with `.join("-")`; do not commit JWT blobs or long bearer strings).
- **Only public email allowed**: `office@providers.dev` (assemble synthetic emails via `["label", "synth.invalid"].join("@")`).
- **No local home folder paths** in tracked files or docs.
- **No client credential filenames** committed (`auth` credential files are created only inside ephemeral `/tmp` sandboxes).
- **No client state-folder path suffixes** (unpack extension tarballs to `ext-gateway` and `ext-keeper` rather than a path ending with the gateway package folder name).

Run the exact CI export scan from the repository root:

```bash
TMP_TREE="$(mktemp -d)"
git checkout-index -a --prefix="$TMP_TREE/"
python3 harness/scan_secrets.py "$TMP_TREE"
rm -rf "${TMP_TREE:?}"
```
