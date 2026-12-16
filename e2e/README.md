# Pi Stack E2E Suite (`groundtruth/e2e/`)

Isolated Linux Docker end-to-end integration tests exercising the real assembled stack:

- **`provimux`** Go gateway binary (built offline from a tagged ref)
- **`site`** (`providers.dev`) Cloudflare Worker handler (`scripts/serve-local.ts`) over `data/published/`
- **`pi-provimux`** and **`pi-cache-keeper`** `npm pack` `.tgz` tarballs extracted strictly outside `node_modules` (`ext-gateway` / `ext-keeper`)
- **`@earendil-works/pi-coding-agent`** + **`@earendil-works/pi-ai`** (`1.9.0` by default)

Offline tests run inside `--network none` with all 9 vendor LLM hosts plus `providers.dev` mapped to `127.0.0.1` and served by an ephemeral self-signed CA + HTTP/2 + HTTP/1.1 + WebSocket TLS fake on port `443`. Ports `8317` and `8787` are hard-refused, Docker never publishes ports (`-p`), and zero live paid LLM API requests are ever made.

## 1. Build `provimux` Offline

Build the static Linux arm64 binary from a `git archive` inside an offline (`--network none`) Go container using your local Go module cache:

```bash
./scripts/build-provimux.sh \
  --repo /path/to/provimux-repo \
  --ref <git-ref>
```

`--ref` is required: the suites read `/v1/provimux/readings/v3`, so it names a Provimux that serves it, and the two tarballs below are packs of `pi-provimux` and `pi-cache-keeper` that read `/api/v3` and speak `provimux:bridge:v4`.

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
docker build --build-arg PI_VERSION=1.9.0 -t pi-stack-e2e:1.9.0 .
IMAGE_NAME=pi-stack-e2e:1.9.0 BUILD_IMAGE=never ./scripts/run.sh
```

Or trigger a rebuild directly through `run.sh`:

```bash
BUILD_IMAGE=always PI_VERSION=1.9.0 ./scripts/run.sh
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
| `PI_VERSION` | `1.9.0` | Docker `ARG PI_VERSION` used when building the image. |
| `IMAGE_NAME` | `pi-stack-e2e:local` | Docker image tag run by `scripts/run.sh`. |
| `BUILD_IMAGE` | `auto` | `auto`, `always` (`1`/`true`), or `never` (`0`/`false`). |
| `MOUNT_SOURCE` | `1` | Mount `src/` and `tests/` read-only into `/app` so edits run without rebuilding the image. |

## Test Suites

| File | Coverage |
| --- | --- |
| `tests/00-harness-self.test.ts` | Container guard, forbidden ports, `--network none` egress block, `preload.mjs`, child env sanitization, TLS/h2/h1/WS/zstd fake, offline `provimux` boot. |
| `tests/01-providers-dev-catalog.test.ts` | Flagship `/api/v3/` shards across `provimux`, `pi-provimux`, standalone Keeper, and paired Pi; conditional regimes; `304` revalidation & `503` fail-open; skew single-retry & offline/503 disk fallback. |
| `tests/02-mixed-accounts.test.ts` | Provimux single-model alias alongside 6 direct vendor accounts at real default URLs; zero key/header bleed; byte-identical decoded request bodies; `models.json` `modelOverrides` sync & mode preservation; `cacheWarming: "idle"` ownership; `cli.js` subprocess smoke run. |
| `tests/03-bridge-coalescing.test.ts` | `provimux:bridge:v4` in both load orders; single `/meta` & shard fetch; `0600` cache files; standalone Keeper/gateway caches; `--api-key` `rebindPending` hold & settlement; `force`/`shouldCommit` forwarding; wrong-key fail-closed; `/v1/models` protocol negotiation (`3`, `406`, native). |
| `tests/04a-routing-and-receipts.test.ts` | Equal-priority synthetic Claude OAuth + fallback API key; SSE & JSON receipt stripping; `included` to `usage_credits` transition; Bolt Savings v2; tool-call 2-request/2-receipt count; OAuth refresh on `platform.claude.com`; upstream spoof stripping; missing correlation, SSE EOF, & Codex WS drop fail-closed; `unattributed_ordinary` clearing; marker stability across `kv.db` restart. |
| `tests/04b-keeper-pin-and-compaction.test.ts` | Guarded `POST /v1/provimux/keeper/messages` `200`/`412`/`400` and post-restart `412` (`0` fallback calls); pooled alias refusal; unregistered/replayed one-shot permit block; `unpinned_responses` warming; full cached compaction in both extension load orders. |
| `tests/05-isolation-and-lifecycle.test.ts` | Same-process multi-folder SDK host with shared `EventBus` & copied `sessionId`; reload during in-flight fetch isolation; `Symbol.for` runtime container hygiene; zero `PI_CACHE_RETENTION` mutation; Codex WS socket partitioning; pinned live URLs on second `modelRuntime.login()`; credentials store immutability & mode preservation. |
| `tests/06-live-site-canary.test.ts` | Live `https://providers.dev/api/v3` `$0` canary (`PDEV_SOURCE=live` only) with `ETag`/`304`, `/api/v2` answering `404`, strict parse across `provimux` and both extensions, and `preload.mjs` check for `0` non-loopback vendor connects. |
| `tests/07-readings-fallback.test.ts` | Provimux readings fallback (`/v1/provimux/readings/v3`) when providers.dev is unreachable; `PI_OFFLINE=1`; #7: the installed tarballs hold the verified `readings/` manifest (`src/fixtures/readings-shared.sha256`) on both sides, the main-branch mirror rule, so pack both from `main`. |
| `tests/08-readings-manifest.test.ts` | Host, no Docker. The manifest check refusing a missing, extra, divergent (one byte) or stale file and a malformed manifest; `pi-provimux` `main` and `pi-cache-keeper` `main` holding the manifest, which is byte-identical to both packages' copies. |
| `tests/09-readings-release-compat.test.ts` | Host, no Docker. The candidate pair (both `main` by default), unpacked from git and booted together in Pi 1.9.0 over `provimux:bridge:v4` against in-process gateway (`/v1/provimux/readings/v3`) and providers.dev (`/api/v3`) answers: the manifest on both sides, every fixture shard held to both packages' own v3 validators, reading-name registration, the readings fallback with its format-2 cache (the v2 copy removed), and Tier 3 (`models.dev` / `pi.dev`) paid keep-warm refusal. |

## Host Checks Without Docker (`08`, `09`)

`08` and `09` run with Node alone, beside sibling `pi-provimux` and `pi-cache-keeper` git checkouts (`../pi-provimux` and `../pi-cache-keeper` from the repository root, or `PI_PROVIMUX_REPO` / `PI_CACHE_KEEPER_REPO`). They read tags and branches with `git archive`, make no npm or network request, and skip what needs a checkout when there is none (inside the container):

```bash
node --test --test-concurrency=1 tests/08-readings-manifest.test.ts tests/09-readings-release-compat.test.ts
```

`READINGS_MAIN_REF` (default `main`) is the ref `08` compares in both checkouts; `CANDIDATE_GATEWAY_REF` / `CANDIDATE_KEEPER_REF` (default `main`) the candidate pair of `09`. `HEAD` names each checkout's own current commit, for a pair of branches under review.

Two rules, kept apart:

- **The `main` mirror** (`07` #7, `08`): every shared `readings/*.ts` is byte-identical in both packages and listed with its SHA-256 in `src/fixtures/readings-shared.sha256`, the same file as `pi-provimux/test/readings-shared.sha256` and `pi-cache-keeper/tests/readings-shared.sha256`; only `identity.ts` (each package's) and `fallback.ts` (`pi-provimux` only) are left out. A change to a shared file updates the file in both packages and the three manifests together.
- **The candidate pair** (`09`): the two refs under test, unpacked from git, must hold the manifest and work together end to end. Released packages read `/api/v2`, which the site now answers with `404`, and pair over `provimux:bridge:v3`, which the candidates no longer speak, so no released pair is checked.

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
