# Cache parity: the same prompt cache through every tool, measured side by side

A design, written on 2026-11-29. Nothing in it has run, and nothing was sent to write
it. It says how groundtruth measures, for one login or key and one model, whether the provider's prompt cache behaves
the same through the vendor's own client, through Pi, and through Pi with Provimux; how a difference is put on our
side or on the backend's; what it costs; where a fix goes; and what providers.dev needs to show it.

**The owner's ask** (2026-11-29): "we should have the same cache for all tools". The cache lives at the provider.
For the same login or key, the same model and the same prompt, every tool should hit the same. Where it does not, the
cause is what the tool sends (ours to fix, in Provimux, pi-provimux or pi-cache-keeper) or the backend itself (ours
to measure and to say plainly).

**Where each statement comes from.** *(run)*: groundtruth's raw files, named. *(src)*: source read for this design
at the versions of section 1.3. *(doc)*: a vendor's or a package's documentation. *(open)*: not established; the
task that settles it is named.

## 0. In short

- **A pair** is one route (a login or a key), one model and one lifetime setting. It is measured by **arms**: the
  vendor's own client, Pi straight to the provider, Pi through a scratch Provimux, and Pi as a long session with
  pi-cache-keeper through the same scratch Provimux.
- **Like for like**: one credential for every arm, the same **whole-prompt size** (within 3%), the same block
  shape, the same reasoning level, and **rounds**: one sample per arm primed within seconds of each other and
  checked at the same age within seconds of each other. Arms are compared round by round, never by totals, because
  misses on a best-effort backend come in bursts that hit every arm at once (section 1.1).
- **Prompt size is a stated dimension of every pair.** Every pair is measured at a realistic size (24,000 tokens,
  or the vendor client's own floor where that is larger), with every arm at that size; the vendor client's floor is
  named in every pair and measured apart where it is well below; and below that floor, where the vendor's client
  cannot go, Pi's arms are measured alone at two small sizes (section 3.2). A result is always "at N tokens".
- **The rule**: 12 rounds per age, then 24, then 48, until the pair is decided. "Different" is an exact sign test on
  the rounds where only one of two arms was warm (6 to 0, 8 to 1, 10 to 2, …), seen on two days. "Same" is at most
  0 such rounds each way of 12, 2 of 24, or 7 of 48: a difference of 30 points or more is then ruled out. Anything
  else is "not told apart", with its numbers (section 4).
- **The verdict per pair**: `same`, `ours` (with the request field that explains it, proven by an arm that changes
  only that field), `backend` (every arm agrees with the vendor's own client, and that client misses inside the
  lifetime the provider documents), or `open`.
- **What goes upstream is recorded for every gateway request** from the scratch Provimux's own request log, on its
  own port (never 8317 or 8787): the affinity header, the cache key, the lifetime asked, the cache marks, the tools
  and prefix fingerprints, `service_tier`, the response id, cache read and write. Only "equal / not equal", counts
  and hashes are published.
- **Today's evidence** (section 1.1): on the Codex plan with `gpt-6.2-sol`, at equal prompt size, Pi through
  Provimux is as warm as Codex CLI at 10 minutes, and the session id and cache key reach the backend unchanged.
  Pi's warm rate at 10 minutes follows the size of the whole prompt, **the same with and without the gateway**:
  4 of 10 at about 2.9k tokens, 8 of 10 at 8.4k, 6 of 6 at 24k. Codex CLI, whose prompt is 17k before any block,
  was warm 5 of 5 with the smallest block. The earlier gap was prompt size, not Provimux. The plan refuses
  `prompt_cache_options`; Provimux is right to remove it.
- **The cost**: one window at one size is 51 requests per arm (two ages, 12 rounds). On the Codex plan that is
  about 3.7 points of the weekly meter for four arms, at today's rate. The owner's part is one login (Claude Code,
  two minutes) and six decisions (sections 5 and 9).

## 1. What is known

### 1.1 The first like-for-like run (AB1 to AB3, 2026-11-29, branch `codex-cache-ab`)

`results/codex-cache-ab-2026-11-29/` on that branch *(run)*. Codex plan, `gpt-6.2-sol`, reasoning low, one login,
every sample its own session, checked once at 10 minutes. "Size" is the whole prompt at priming, as the backend
counts it.

| Round | Size per arm | Codex CLI | Pi direct, SSE | Pi direct, WebSocket | Pi + scratch Provimux | Pi + `thread-id` |
|---|---|---|---|---|---|---|
| AB1 | Codex CLI 24.3k, Pi 8.4k | 5 of 5 | 4 of 5 | 5 of 5 | 4 of 5 | 4 of 5 |
| AB2 | 24.2k in every arm | 3 of 3 | 3 of 3 | 2 of 3 | 3 of 3 | — |
| AB3 | Codex CLI 18.9k, Pi 2.9k | 5 of 5 | 2 of 5 | — | 2 of 5 | — |

AB3 is the third round (commit `2a7f757`). Codex CLI's own prompt is 17.2k tokens, so it cannot be made as small as
Pi's. Pi's two arms together, by the size of the whole prompt, same login, model, hour and method *(run)*:

| Pi's whole prompt | Warm at 10 minutes, direct and through Provimux together |
|---|---|
| about 2.9k tokens | 4 of 10 |
| about 8.4k tokens | 8 of 10 |
| about 24k tokens | 6 of 6 |

What the three rounds teach, and what this design keeps from each:

1. **The size of the whole prompt decides on this backend.** At 2.9k Pi misses three times in five, with the
   gateway and without it; at 24k it does not miss. So size is a dimension of every pair: arms are compared at
   equal whole-prompt size, a result names its size, and a run with `agent_gateway.py`'s default block of 700 words
   (S2, about 2.9k) says what a small prompt gets, not what a working session gets (section 3.2).
2. **The gateway changes nothing that matters here.** At 24k and at 2.9k, Pi through Provimux did what Pi direct
   did: over the 13 rounds of AB1 to AB3 the two differed in 2, once each way. Upstream, `Session-Id` and
   `prompt_cache_key` equalled Pi's session id in 14 of 14 (AB1) and 10 of 10 (AB2) requests.
3. **Misses come in bursts.** In AB1 three cold checks, one in each of three arms, were sent within 7 seconds from
   samples primed within the same 10 seconds; the Codex CLI check between them was warm. Five rounds primed in 90
   seconds are closer to two observations than to five. So rounds are spread in time and compared round by round.
4. **The upstream record must be taken before the gateway goes down.** AB1's log was deleted before its per-request
   questions arrived. The record is a step of the run, not a later command.
5. **The plan reports no cache write** (0 on every answer, primings included) and reads in steps of 128 tokens. A
   check is warm when the read covers the arm's own prompt and at least half of the block, never "more than 0":
   Codex CLI's cold check reads its shared prefix (13,952 tokens).
6. **One login can serve every arm with no step by the owner**: the access token of the harness's own Codex CLI
   login, handed to Pi and to the scratch gateway without its refresh token, so only Codex CLI can ever refresh it.
7. **The 12-hour lifetime is refused on the plan**: `prompt_cache_options: {"ttl": "12h"}` got HTTP 400,
   `prompt_cache_options is not supported on this model` (11:58:38 UTC, Pi direct, `ttl-probe.jsonl`). The same
   request on `gpt-6.1-terra` and `gpt-6.2-astra` got the same refusal on 2026-11-30
   (`results/codex-12h-2026-11-30/`).

Not settled by it: whether Codex CLI's small block survives because its prompt is large or because 14k of it is a
prefix every Codex CLI session shares and keeps hot; whether 8 of 10 at 8.4k differs from 6 of 6 at 24k at all
(these counts cannot tell); other days; other models and other routes; the live gateway's own settings (the scratch
one ran defaults).

### 1.2 What each tool sends that bears on a cache

Read from source, not measured. A pair's upstream record confirms each line or contradicts it.

| Route | The vendor's client | Pi direct | Pi through Provimux, what changes upstream |
|---|---|---|---|
| Codex plan | Session id as `prompt_cache_key` and `session-id`; `thread-id`; no lifetime; a warm-up request at session start; WebSocket *(src, Provimux `client-parity.md`)* | Session id as `prompt_cache_key`, `session-id` and `x-client-request-id`; `originator: pi`; no lifetime; SSE or WebSocket *(src, pi-ai `openai-codex-responses.js`)* | Key and `Session-Id` forwarded; `originator` and User-Agent replaced by Codex's; `prompt_cache_options`, `prompt_cache_retention`, `previous_response_id`, `generate` removed; `store: false` forced; **an `image_generation` tool appended to `tools`** unless switched off; pi-provimux puts a developer message first for `gpt-*` *(src)* |
| Claude login | 1 hour inside the plan's included usage, 5 minutes in overage; `CLAUDE_CODE_PROMPT_CACHE_TTL` chooses; `X-Claude-Code-Session-Id` *(doc)* | Marks on the last tool, the system blocks and the last message; no lifetime unless `PI_CACHE_RETENTION=long` (then `1h`); Claude Code's identity line with a login token; **message threads** when the address is `api.anthropic.com`: only the new messages are sent *(src, pi-ai `anthropic-messages.js`)* | Pi's system prompt replaced by Claude Code's identity and moved into the messages; a billing line in `system[0]` that changes with every request; marks completed (at most 4); **every mark without a lifetime becomes `1h`**, whatever the overage state; no message threads (the address is the gateway's) *(src, `claude_executor_execute.go`, `claude_executor_cloaking.go`)* |
| Devin | Nothing a user can set; a keepalive and a daemon *(doc)* | No Devin provider in Pi | Pi's session id mapped to one UUID used as session and cascade id; no cache field; no keepalive *(src)* |
| Anthropic key | — | As on the login, without the identity line | Marks pass; no upgrade to `1h` (a key is not treated as Claude Code); an explicit `1h` passes *(src; run: K1)* |
| OpenAI key | — | `prompt_cache_key`; with retention long, `prompt_cache_options.ttl: "30m"` or `prompt_cache_retention: "24h"` *(src)* | A caller's string `prompt_cache_options.ttl` is put back for an API key (commit `1554d56`); `mode`, breakpoints and `prompt_cache_retention` stay removed *(src)* |
| OpenRouter key | — | `x-session-id`; Anthropic marks | A mark added to the last system and last message when the caller has none; `1h` only when the caller asked; `X-Session-Id` from the client *(src, `helps/openrouter.go`)* |

Three more things change a long session and not a `pi -p` run *(src)*:

- **pi-cache-keeper** sets `PI_CACHE_RETENTION=long` in any session with an interface (the terminal and RPC modes,
  not `-p`) unless its `cacheRetention` setting is `short`; on OpenAI's own Responses API it then also replaces
  `prompt_cache_key` by a key per working folder and adds a 12-hour breakpoint. Its own keep-warm is off by default
  and re-sends only the Claude Messages and plain OpenAI formats: through Provimux, only Claude models.
- **Pi's own warmer** (`cacheWarming: "idle"`, the default) re-sends for any model that declares a cache lifetime.
  pi-cache-keeper writes lifetimes from providers.dev into Pi's `models.json`, which switches that warmer on for
  Provimux's models.
- **A WebSocket reused inside one Pi process** carries `previous_response_id`; pi-provimux keeps it for 30 minutes.

The owner's Pi today *(read from his settings, names and values only)*: `cacheWarming: "idle"`, `transport:
"websocket-cached"`, pi-cache-keeper with `cacheRetention: "short"` and `keepWarmMinutes: 0`. groundtruth's runs so
far used `pi -p`, warming off, SSE. So no run so far measured Pi the way he uses it; the fourth arm does.

### 1.3 Versions read

Pi 1.7.0 (installed; the packages' `node_modules` hold 1.6.0), pi-provimux 105.0.8, pi-cache-keeper 0.10.8,
Provimux `v8.1.8-pmx.1` (`0fb41cc64`), Codex CLI 0.172.0, groundtruth `138c7ed` (the harness) and `8fd7bd8` (the
`tools` field of `observed.json`, added while this was written). Provimux's checkout is `providers.dev/provimux`.

## 2. Routes, models and arms

### 2.1 The arms

| Id | Arm | How it runs | Kind |
|---|---|---|---|
| `own` | The vendor's own client | `harness/clients.py`'s driver: Claude Code, Codex CLI, Devin CLI, in its state folder under `$G`, a new session per sample, resumed once | the reference on a login |
| `pi` | Pi straight to the provider | `pi -p`, Pi's own provider for the route, a recorder extension, warming off | the reference on a key |
| `gw` | Pi through Provimux | `pi -p` with pi-provimux, to the scratch gateway, warming off, SSE (as `agent_gateway.py` and AB1's arm d) | ours |
| `session` | Pi as a long session with pi-cache-keeper, through Provimux | one `pi --mode rpc` process per sample that stays open from priming to check, with pi-provimux and pi-cache-keeper and the owner's cache settings (section 3.7) | ours |
| `x-<name>` | An explaining arm | one of the above with one field changed (section 4.3) | proof only |

`$G` is `GROUNDTRUTH_CLIENT_HOME`. Every Pi arm gets its own agent folder, home and temporary folder under the
window's scratch folder in `$G`, and runs under `sandbox-exec` as `agent_gateway.py` does. Nothing under `~/.pi`,
`~/.claude` or `~/.codex` is written; the owner's cache settings are read from `~/.pi/agent/settings.json` (three
keys by name: `cacheWarming`, `transport`, `cacheKeeper`) and recorded in the run's first line.

### 2.2 The pairs

The models are those released in the 31 days before the window (the rule and the sources of `harness/plan.py`,
`docs/weekly-night.md`) plus the owner's daily ones. Daily is read, not guessed: his Pi's answers of the last 14
days, by model *(read 2026-11-29: counts only)*: `claude-opus-5-5` about 45,000, `claude-fable-5-2` about 9,200,
`gpt-6.1-terra` about 2,400, nothing else above 100. The list lives in `plan/parity.json` and is the chief's to edit.

| Route | Models | Arms | Lifetime settings | Ages |
|---|---|---|---|---|
| `claude-subscription` | `claude-fable-5-2` (released 2026-11-09), `claude-opus-5-5` (daily) | `own` Claude Code, `pi`, `gw`, `session` | `1h`: all four. `5m`: `own` and `pi` only (through Provimux Pi cannot ask for 5 minutes on a login, section 6) | `1h`: 55 and 65 min. `5m`: 4 and 6.5 min |
| `codex-subscription` | `gpt-6.2-sol`, `gpt-6.2-astra` (2026-11-17), `gpt-6.1-terra` (daily) | `own` Codex CLI, `pi`, `gw`, `session` | none can be asked | 5 and 30 min (30 a plain age: the plan documents no lifetime, 10) |
| `devin` | `swe-2-1`, and what the 31-day rule gives on the day | `own` Devin CLI, `gw`, `session`. No `pi`: Pi has no Devin provider | none | 5 and 20 min, or 4 and 6.5 min for a model Devin serves from Anthropic |
| `anthropic-api` | `claude-fable-5-2`, `claude-opus-5-5` | `pi` (reference), `gw`, `session` | `5m` and `1h` | as the login |
| `openai-api` | `gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6.1-terra` | `pi`, `gw`, `session` | the default (30 minutes documented) | 5 and 25 min |
| `openrouter` | `anthropic/claude-opus-5.5` (in the owner's daily use through the gateway), `anthropic/claude-fable-5.2` | `pi`, `gw`, `session` | `5m` | 4 and 6.5 min |

- **Sizes.** Every row above is measured at the sizes of section 3.2: the realistic size with every arm, the
  vendor client's floor, and the small sizes with Pi's arms only.
- **Ages.** Two per pair: one inside the shortest lifetime any arm can have, and one where a difference in lifetime
  or eviction shows (just past a documented lifetime, or a pause of 20 minutes where none is documented). The
  control at 30 seconds comes first in every arm. A parity run does not measure a lifetime curve: that stays the
  ladder runs' work.
- **Which keys.** The three key routes are those of `observed.json` and of `$G/keys.env`. Which keys the owner's
  Provimux really holds was not read (its configuration is not read here, and nothing is sent to port 8317): the
  first task lists them from the gateway's own account list, by a person, and the table is cut or grown to it.
- **Not in.** `meta-subscription` and `antigravity`: not among the logins named in the ask. The Claude login in
  overage: it costs money to reach (Provimux `client-parity.md`, P-1). A Sign in with ChatGPT credential: none exists.
- **Lifetimes on Anthropic**, per arm:

  | Arm | Asks by default | Set to 5 minutes by | Set to 1 hour by |
  |---|---|---|---|
  | Claude Code | 1 hour inside the plan, 5 minutes in overage | `CLAUDE_CODE_PROMPT_CACHE_TTL=5m` | `=1h` |
  | Pi direct | 5 minutes (marks without a lifetime) | the default | `PI_CACHE_RETENTION=long` |
  | Pi through Provimux, login | 1 hour (Provimux writes it) | not possible today | the default |
  | Pi through Provimux, key | 5 minutes | the default | `PI_CACHE_RETENTION=long` |
  | The long session | as pi-cache-keeper's `cacheRetention` says (`long` by default, `short` in the owner's settings) | `short` | `long` |

  What each arm asks **by default** is read from its baseline request's upstream record and published with the pair;
  it needs no samples.

## 3. Like for like

### 3.1 One credential

Every arm of a pair uses the same account, through the same login or key.

- **A login**: the own client's login in its state folder (`$G/codex-cli`, `$G/claude-code`, `$G/devin-cli`). Just
  before a window the client's own status command runs there (it refreshes the token), then the **access token only**
  is handed to Pi (`pi`: in its agent folder's `auth.json`, never in its environment) and to the scratch gateway (a
  credential file), both with an empty refresh token, mode 600. Only the own client can ever refresh the login. Claude's is the
  owner's `claude setup-token` token in `$G/claude-code/oauth-token` (5.4): Claude Code gets it as
  `CLAUDE_CODE_OAUTH_TOKEN`, Pi and the gateway get the same token, and there is no refresh token anywhere. The token is never
  printed or logged, and its copies are removed when the window ends (after a crash, by `gateway-down`). Proven for Codex (AB1 to AB3); for Claude and
  Devin it is *(open)* until the first smoke run, and the fallback is a one-time login of the scratch gateway by the
  owner (section 5.4).
- **A key**: from `$G/keys.env` into Pi's `auth.json` and into the scratch gateway's configuration (mode 600, removed
  after).
- A sample counts only when one account of the intended kind answered its priming and its check
  (`X-Provimux-Account` through the gateway; the login the token belongs to elsewhere). An answer from a key on a
  login's arm ends the window.

### 3.2 The same prompt

- **Size is the whole prompt**, as the provider counts it at priming: the tool's own prompt and tools (its
  **baseline**, sent first, with no block) plus the block. On the Codex plan the warm rate follows it (1.1), so it
  is a dimension of every pair, stated with every result, and every arm of a comparison has the same.
- **The sizes of a pair.** `F`, the **vendor client's floor**, is the largest baseline among the pair's arms plus a
  700-word block (about 1,700 tokens, the smallest block the harness has used), rounded up to the next 1,000: no
  like-for-like comparison with that client exists below it.

  | Size | Whole prompt | Arms | What it is for |
  |---|---|---|---|
  | `real` | 24,000 tokens (inside the 10k to 25k of a working session, and AB2's size); `F` where `F` is larger | every arm | **The pair's verdict.** Required for every pair |
  | `floor` | `F` | every arm | The smallest size at which the tools can be compared. Named in every pair; measured only where `F` is **below** three quarters of `real` (else `real` stands for it, and the pair says so) |
  | `small` | 2,900 and 8,400 tokens (Pi's own prompt plus 700 and 3,000 words: S2's size and AB1's) | `pi` and `gw` only; `gw` alone on Devin | Below the vendor client's floor: whether size matters on this route, and whether the gateway adds anything where it does. The rows say "the vendor's client cannot be this small" |

  On the Codex plan `F` is about 18k to 19k (Codex CLI's baseline: 17.2k in AB1, 15,677 tokens with `gpt-6.1-terra` in
  the first real window, which gives `F` = 18,000, exactly three quarters of `real`), so `real` at 24k stands for it:
  at three quarters the two sizes are too close to be worth a window of their own (the chief's decision of
  2026-11-29; the rule was "at most three quarters" before). On a key route there is no
  vendor client: `F` is Pi's floor, which is the `small` row's 2,900. Claude Code's and the Devin CLI's baselines are
  not known before their first run; the window computes `F` and decides the `floor` row from it.
- **Hitting the size.** Each arm's block is sized so that its priming prompt is within 3% of the size's target: the
  control's priming gives the arm's tokens per word, and a control that lands outside 3% is primed once more, in a
  new session, at the corrected length. An arm still outside 3% stops the window before any sample is primed. (AB2
  held 24,100 to 24,350 in every arm, with word counts chosen by hand.) The run records, per arm and size, the
  baseline, the block's words and the priming size.
- **Why the totals and not the blocks.** The cache entry's size is what a backend can evict by, and AB3 shows it
  does. The blocks therefore differ in length between arms (Codex CLI 3,000 words, Pi 9,700 in AB2). That is the
  stated difference; the block's generator, position and wording are the same.
- **A size is its own row, with its own counts and its own result** by the rule of section 4. Rows of different
  sizes are never added together. The `small` sizes ride in the pair's first window as two more samples per round
  for `pi` and `gw`, at one age (the older one).
- **Shape.** The block is `harness/probe.py`'s priming prompt (the first line that names the measurement, the
  instruction, the block of random words; `--filler list` where a model refuses random words). It is the first user
  message. The check is one resume with `Reply with OK only. Do not use any tools.`. The same model variant and the
  same reasoning level (low) in every arm.
- **What cannot be equal**: each tool's own system prompt and tool list (the baseline), and through the gateway the
  parts Provimux adds (section 1.2). They are recorded as fingerprints (section 3.6), not hidden.
- **The lifetime runs carry their size too.** `harness/agent_gateway.py`'s default block is 700 words: a run made
  with it (S2: about 2.9k tokens) is a small-prompt result. Its default moves to the realistic size, and every Pi
  run in `observed.json` states its whole-prompt size (task P12).

### 3.3 Rounds, interleaved in one window

- A **round** primes one sample per arm and per age, back to back, the arm order rotated each round. Each sample is
  checked once when it reaches its age, so a round's checks of one age fall within seconds of each other.
- Rounds start at least **120 seconds** apart, so 12 rounds span at least 22 minutes and a burst touches one or two
  rounds, not all.
- A window is 12 rounds of one pair: the baselines and controls (about 3 minutes), 22 minutes of priming, then the
  older age. About 50 minutes for ages of 5 and 20 minutes, 95 minutes for 55 and 65.
- One window measures one pair. Two pairs on the same login never overlap (the per-client lock of `night.py`).

### 3.4 What counts

As `harness/probe.py`, `agent_gateway.py` and `codex_cache_ab.py`, unchanged:

- A check is **warm** when its cache read covers the arm's baseline and at least half of the block.
- A check **counts** when its priming and itself were one model request each, answered by the requested model, by
  the same account, over the arm's transport, and it is not late (`age × 1.1 + 90 s`). In the `session` arm the
  keep-warm requests between priming and check are expected and recorded apart; the check itself is one request.
- A check is sent once. A failed one is lost.
- The control first, at 30 seconds, per arm; a cold one gets one more in a fresh session; an arm whose both
  controls are cold has no observable cache, and the pair says so for that arm.
- A round counts **for a comparison of two arms** when both arms' samples of that age count.
- Every sample that does not count stays in the file with its reason.

### 3.5 The scratch gateway

One per window, generalised from `codex_cache_ab.py`'s `gateway-up`:

- `provimux -config <scratch>/config.yaml -local-model`, bound to `127.0.0.1` on a free port from 18500 to 18599.
  **Ports 8317 and 8787 are refused in code**, as `FORBIDDEN_PORTS` is today.
- Its own folder under the window's scratch folder: configuration, `oauth.auth-dir`, `server.kv-store.path`,
  logs (`WRITABLE_PATH`), a client key made for the window. `observability.logs.request-log: true`.
- One credential. So the gateway's choice between accounts plays no part (section 9).
- **Settings.** Provimux's defaults, plus the owner's request-shaping settings where he allows it (decision 5):
  the run itself copies these keys, and no other, from the live configuration into the scratch one:
  `requests.payload`, `upstream.codex`, `upstream.claude`, `client.codex`, `client.claude`,
  `multimedia.disable-image-generation` and `routing.session-affinity*`. It prints nothing of them and records the
  keys' names and one hash. It never reads `api-keys`, `access`, `oauth`, `management`, `server` or a proxy address:
  the file is read line by line and every line of another section (or of another key of a copied section) is
  dropped as it is read, before anything parses or keeps it (`read_request_settings`).
  Without that yes, the scratch gateway runs defaults and the pair's record says "default settings".
- Down at the end, always: the process, then the credential and the client key. The request log holds prompts,
  account ids and unmasked response headers: the run never deletes it, and it never leaves the scratch folder under
  `$G` (the owner's machine); only the public projection of 3.6 is published (section 10).

**The versions of a window** (from 2026-12-03). Before its first round a window writes a `versions` line into its
raw file: the version number of every client its arms run, `pi` (`pi --version`, run as the Pi arms run it),
`pi_provimux` and `pi_cache_keeper` (the extensions' `package.json`), `provimux` (the scratch gateway's
`-version`) and the vendor's client (`codex_cli`, `claude_code`, `devin_cli`, `muse_code`: `--version`, the number
alone). A window that cannot name one of them sends nothing. The line is numbers only and stays in the public
projection; `scripts/build_observed.py` takes each arm's `tools` from it and refuses a window of that date or later
without it (docs/proof.md).

**Limits through a scratch gateway** (`parity.py limits`). A login's input window and output limit are walked by
`harness/limits.py` through a scratch Provimux of their own, never the live one: the same gateway as a window's `gw`
arm (this section; the login's access token through `harness/handoff.py`, no refresh token), on a port from 18500
to 18599, with the day rule, the Team vs Solo lock and the login's lock as a window, and down at the end whatever
happens. Each walk's first row is tagged with the route, the client (`cliproxyapi`), the gateway's version and the
login, so that the builder can say which gateway capped it.

    python3 harness/parity.py limits --route devin --model claude-opus-5-5 --format messages \
        --lo 990000 --hi 1010000 --check-lo --wide-lo 500000 --out results/<folder> --dry-run --at 09:00

`harness/agent_gateway.py` takes its gateway the same way (`--gateway-port`, 18500 to 18599): it is no longer wired
to the live gateway (8317). `harness/ports.py` holds the two forbidden ports and the scratch range, and
`test/test_ports.py` checks that every runner refuses 8317 and 8787 (discovery alone reads the owner's Provimux's
model lists: docs/discovery.md), `codex_cache_ab.py setup --dry-base-url` among them, and that no code in any folder
names them as an address in any spelling of this Mac (`localhost`, `127.0.0.1`, `[::1]`, `0.0.0.0`) or sets them as a
port. The historical scripts under `results/` that sent to 8317 stay as the record of what was sent, and each refuses
before it does anything (its first statement). The guard reads each file whatever its formatting: as tokens (a flag and
its value on separate lines, a comment between them), Python as its syntax tree and a shell script as the shell splits
it.

**One way to send, and redirects** (from 2026-12-03). A checked starting address is not enough: an answer can
redirect, and urllib and Node's `fetch` (Pi's direct transport) follow by default. So:
- every HTTP request the Python of `harness/`, `scripts/` and `results/` makes goes through `ports.open_url`: no
  proxy, no redirect followed (a 3xx is an error; no endpoint the harness reads redirects), and the port checked on
  the connection urllib builds, after its own parsing and unquoting (`127.0.0.1%3A8317` is refused).
  `test/test_port_guard.py` fails on any other way of sending (urlopen, build_opener, http.client, requests, a
  socket's connect, curl); the exemptions are named there: `harness/ports.py` itself, `harness/discover.py` (the
  owner's discovery) and one historical script that refuses first;
- every process the harness starts (Pi in every arm, the vendors' clients, a scratch Provimux) runs under
  `sandbox-exec` with `ports.sandbox_rules()`: macOS refuses it any connection to 8317 or 8787, whatever the host and
  however it got there. The harness runs only on macOS: elsewhere each such arm refuses to start
  (`ports.require_mac`);
- the TypeScript probe sends with `fetchGuarded` (`src/ports.ts`: the same rule, only a same-origin 307 or 308
  followed); `agent_gateway.py`'s relay passes no 3xx on (502); the stand-ins never redirect.

A limits walk writes one file per model directly in `--out`, the id's `/` written `--` (`devin/swe-2-1` ->
`devin--swe-2-1.jsonl`).

### 3.6 The upstream record

For every model request that passed the scratch gateway, one row, written by the run from the gateway's request log
**before the gateway goes down**. The log has the client's request, then every upstream attempt's request with its
final headers and body, then the errors, then every attempt's answer *(src, `request_logger_format.go`)*. A retried
request is one row: the final attempt's request and status, and the number of attempts.

```json
{"sample": "…", "arm": "gw", "role": "prime | check | control | baseline | keep-warm",
 "upstream": {"path": "/backend-api/codex/responses", "transport": "sse | websocket"},
 "affinity": {"header": "session-id", "present": true, "equals_client_session": true, "same_as_priming": true},
 "cache_key": {"field": "prompt_cache_key", "present": true, "equals_client_session": true, "same_as_priming": true},
 "lifetime": {"asked": null, "field": null, "marks": 0, "mark_places": []},
 "previous_response_id": false,
 "fingerprints": {"tools": "sha12:…", "system": "sha12:…", "prefix_same_as_priming": true},
 "changed_by_gateway": {"added": ["tools[image_generation]"], "removed": ["prompt_cache_options"], "replaced": ["originator"]},
 "service_tier": {"asked": null, "answered": "default"},
 "response_id": "sha12:…",
 "usage": {"input": 24215, "cache_read": 24064, "cache_write": 0, "cache_write_5m": null, "cache_write_1h": null},
 "account": "codex-login-1", "auth_kind": "oauth"}
```

- `affinity.header`: `session-id` (Codex), `X-Claude-Code-Session-Id` (Claude), `X-Session-Id` (OpenRouter), the
  session field of Devin's call. `lifetime.field`: `cache_control.ttl`, `prompt_cache_options.ttl` or
  `prompt_cache_retention`; `asked` is `5m`, `1h`, `30m`, `12h`, `24h` or null. `mark_places` names where the marks
  sit (`system[-1]`, `tools[-1]`, `messages[-1]`).
- `fingerprints`: hashes of the tool list and of the system part as sent upstream, and whether the part of the
  request before the new turn is byte for byte the priming's. A cache cannot hit a prefix that changed; this is
  where a line that varies per request (the Claude billing line) or an added tool shows.
- `changed_by_gateway`: field names only, the difference between what Pi sent the gateway and what the gateway sent
  on. This is the list an `ours` verdict picks its cause from.
- **Published**: field names, equal or not equal, counts, enumerated values, hashes of ids, the plan's meter
  percentages. **Never**: a session id, a cache key, a response id, an account id, a header's value, a prompt, a
  line of any configuration.
- **The arms that do not pass the gateway.** `pi`: the body fields come per request from the recorder extension
  (Pi's hook sees the payload, not the headers); the headers come from one dry run per window to a local sink, as
  AB2 did. `own`: what the client's own output and session files show (session or thread id, model, usage, the
  lifetime written where the client reports it) and the source reading of 1.2, named as such. An own client is not
  sent through a recording relay: with another address it is no longer the vendor's client as shipped.
- **Devin** is weaker: Provimux logs a rebuilt JSON of the call, not the bytes, without the session token and the
  turn counter *(src, `helps/devin_wire.go`)*. Its row has the usage, the account and the session mapping only.

### 3.7 The long session

- One `pi --mode rpc` process per sample: the priming message, then idle until the age, then the check, then exit.
  RPC counts as a session with an interface, so pi-cache-keeper behaves as in the terminal *(src)*.
- Loaded: pi-provimux and pi-cache-keeper from the workspace's checkouts, versions recorded. Settings: the owner's
  three cache keys (2.1). A pair's lifetime setting overrides `cacheKeeper.cacheRetention` and says so.
- Recorded apart: every request between priming and check (role `keep-warm`), with its cache read; pi-cache-keeper's
  own `warm` and `data` records from its `cache-keeper.jsonl` (event, action, verdict; no content); whether the check
  carried `previous_response_id`.
- What it answers: whether the session Pi's owner really runs gets the cache the bare arms get; at an age past the
  lifetime, whether something kept the cache warm, with how many requests, and how many of those hit.
- pi-cache-keeper compacts before expiry only from 140,000 tokens; a window's prompts are far below, and the run
  sets `compactBeforeExpiry: false` to be sure.

## 4. The verdict

### 4.1 Same or different: the rule and the numbers

For two arms X and R (the reference) and one age, over the `n` rounds that count for both:

- `b`: rounds where R was warm and X cold. `c`: rounds where X was warm and R cold. Rounds where both were warm or
  both cold say nothing about a difference and are not used. A burst that makes both cold costs nothing.
- **Different**: the exact two-sided sign test on `b` against `c` gives p ≤ 0.05. The smallest splits: 6 to 0,
  8 to 1, 10 to 2, 12 to 3, 13 to 4. And the rounds come from at least **two days**, with the same direction on each.
- **Same**: `b` and `c` are each at most **0 of 12**, **2 of 24** or **7 of 48**. The 97.5% upper bound of either
  one-way rate is then 26.5%, 27.0% and 27.8%: a difference of 30 points in the share of warm checks is ruled out.
- **Not told apart**: anything else at 48 rounds, a `different` not confirmed on two days in one direction
  included. It is published with `b`, `c` and `n`; it is not "same".
- **The stages.** 12 rounds (one window). Decided: stop. Otherwise 12 more on another day (24). Otherwise 24 more in
  two windows (48). A "different" at 12 rounds is a candidate until the second day.
- A pair of arms is `same` when every age is same, `different` when any age is.

What the rule does, computed exactly for these stages (`q`: the chance per round that only one arm is warm, each
way, when nothing differs; `d`: a real difference, R warm and X cold more often than the reverse):

| The truth | Says same | Says different | Not told apart | Rounds, on average |
|---|---|---|---|---|
| Nothing differs, `q` = 0 (a cache that holds: Anthropic inside its lifetime) | 100% | 0% | 0% | 12 |
| Nothing differs, `q` = 5% | 99.1% | 0.6% | 0.3% | 26 |
| Nothing differs, `q` = 10% | 81% | 2.4% | 17% | 39 |
| Nothing differs, `q` = 20% | 4% | 4.9% | 91% | 47 |
| `d` = 30 points (35% against 5%) | 0.5% | 93% | 6% | 32 |
| `d` = 30 points (30% against 0) | 2.3% | 97.7% | 0% | 27 |
| `d` = 20 points (25% against 5%) | 8% | 68% | 24% | 39 |
| `d` = 10 points (15% against 5%) | 58% | 22% | 21% | 40 |
| X never warm where R is (S2 against CX1, as first read) | 0% | 100% | 0% | 12 |

The table leaves out the two-day condition, which only makes a "different" rarer and adds its second window. On
the Codex plan today `q` was between 5% and 10% (Codex CLI and Pi through Provimux: one round of 8 apart).

So: a wrong "different" is under 5 in 100 on one day and far rarer on two; a wrong "same" is under 3 in 100 when
the real difference is 30 points or more; **a difference of 10 points cannot be told at these numbers**, and the
pages must not read "same" as "identical". On a backend as noisy as `q` = 20%, the arms cannot be told apart at all
with 48 rounds; that is itself the result (the backend's cache is too irregular to compare tools on).

Why rounds and a sign test, and not Fisher's test on totals as Provimux's `client-parity.md` section 6 proposed:
totals treat samples as independent, and AB1 shows they are not. Within a round both arms meet the same minute.

### 4.2 Short of the documented lifetime

Only for a pair with an **expected lifetime**: the lifetime the provider documents for the model on its API, or the
safe value of the counted direct run on the provider's key route in `observed.json`. The plan file names it with its
source, or says none (Devin's own models).

The reference arm **falls short** when, at an age inside that lifetime, it missed at least **2 of 12**, **3 of 24**
or **5 of 48** counted checks. A cache that holds 97 times in 100 gives that by chance in 4.9%, 3.4% and 1.4% of
runs.

### 4.3 Per pair

| Verdict | When | What is shown |
|---|---|---|
| `same` | Every arm of ours is `same` as the reference, and the reference does not fall short | The arms' counts; the request differences seen, as "no effect seen" |
| `backend` | Every arm of ours is `same` as the reference, and the reference falls short | The reference arm's counts beside the expected lifetime and its source. **The proof is the vendor's own client behaving the same.** On a key route, and at a size the vendor's client cannot reach, the reference is Pi direct and the pair says "shown without the vendor's client" |
| `ours` | An arm of ours is `different` from the reference, on two days, **and** an explaining arm that changes one request field is `same` as the reference | The field, where it is fixed, and after the fix the new measurement |
| `open` | A `different` with no explaining arm yet; or not told apart; or no observable cache in the reference | The numbers and what is missing |

**The explaining arm** is what turns "different" into "ours with the request difference that explains it". It is an
arm of ours with one field of `changed_by_gateway` (or one difference of 1.2) undone, measured in the same rounds:

- on Pi's side by the recorder extension, which can add or change one header or body field (as `thread-id` was added in
  AB1's arm e and the 12-hour lifetime in its probe);
- on the gateway's side by one payload rule or one setting in the scratch configuration (Provimux applies payload
  rules last, to the final request).

When no single field closes the gap, the pair stays `open`; nothing is fixed on a guess.

**The pair's verdict is the `real` row's.** The `floor` and `small` rows carry their own result by the same rule,
shown beside it. A `small` row has no vendor client in it, so it can say `same` (the gateway adds nothing at that
size), `ours` or `open`, and whether Pi direct falls short there; it never says `backend` on the vendor client's
word. Where the reference falls short at a small size and not at `real`, the pair says the cache depends on the
prompt's size, with both rows' counts.

A difference in what is **asked** needs no samples to be reported: if two arms ask for different lifetimes by
default (2.2), the pair says so from the baseline records, whatever its counts.

## 5. The cost and the calendar

### 5.1 Requests

Per window at one size, with `A` arms and two ages: `3A` (baseline, control priming, control check) + `A × 2 ages ×
12 rounds × 2` = **51 requests per arm**. The two `small` sizes add 52 requests each for `pi` and `gw` together (one
age), in the first window only unless they go on by the rule. A measured `floor` row is a window of its own. The long
session adds its keep-warm requests. A pair decided at 12 rounds costs one window; one that goes to 48 costs four.

| Route | Per pair, first window: `real` + `small` | Pairs | First windows, all pairs | Sizes |
|---|---|---|---|---|
| `codex-subscription` | 204 (4 arms) + 104 | 3 models | 924 | `real` 24k; `F` about 19k, not measured apart; `small` 2.9k and 8.4k |
| `claude-subscription` | `1h`: 204 + 104; `5m`: 102 + 52 (`pi` alone) | 2 models × 2 | 924 | `real` 24k or `F`; `F` not known before Claude Code's first baseline |
| `devin` | 153 (3 arms) + 52 (`gw` alone) | `swe-2-1` and the day's new ones | 205 each | `real` 24k or `F`; `F` not known before the Devin CLI's baseline |
| `anthropic-api` | 153 + 104 | 2 models × 2 | 1,028 | `real` 24k; `small` 2.9k and 8.4k |
| `openai-api` | 153 + 104 | 3 models | 771 | the same |
| `openrouter` | 153 + 104 | 2 models | 514 | the same |

A route where the first pair's `small` rows show no effect of size (expected on Anthropic, whose cache holds for
its lifetime) drops them for its other pairs; the table is the most it can be.

**The request cap** (`--max-requests N`, added 2026-12-16). These counts, and the dry run's, are estimates: they
count one control priming and one re-send an arm, and a control primed again at its corrected length, or a second
control after a cold one, adds up to 3 an arm (a window planned at 27 requests can send 28). With `--max-requests`,
every request is counted before it is booked or sent, request N+1 is never sent, and a priming is sent only while its
check's request is still free. At the cap the rounds prime nothing more, the primed samples are still checked, and the
window ends stopped with `request_cap` (`max_requests`, `requests_sent`, `requests_refused_by_cap`) in its end line.
It holds Pi direct arms only: the recorder ends each `pi -p` before a second provider request (`GT_MAX_CALLS=1`), and
`--go` refuses any other arm with the flag. The dry run states the estimate, the controls' worst case and the cap
apart.

### 5.2 Quota and money

- **Codex plan.** The 111 requests before AB3 moved the weekly meter from 32% to 34% at 8k to 24k tokens a request: about
  0.018 points a request; AB3's 39 requests, most of them at 2.9k, did not move it. One `real` window of 204
  requests is about **3.7 points**, and its `small` rows well under one more; all three models once, about 13
  points; the Codex plan is noisy, so most pairs will need the second day, and some the third and fourth windows:
  up to about 45 points over the weeks it is spread across. This is an estimate from one afternoon.
- **Claude plan.** Not known: Claude Code's request size and the plan's meter are read in the first smoke run (12
  requests), and the window's cost is projected from it before anything is primed. A 1-hour write costs twice a
  5-minute one at list price.
- **Devin.** Not known in credits; the smoke run's first requests give it. The window's schedule stays under the
  36 requests in 60 seconds and 270 in 15 minutes of `docs/own-clients.md` (a round is at most 6 primings in 2
  minutes).
- **Keys.** About 1.8 million tokens written and as many read per pair and window at 24k, and 0.3 million more for
  the `small` rows. The run prints its
  estimate at providers.dev's prices before it sends anything, as the weekly night does, and writes the ledger. The
  owner's rule of 2026-11-26 holds: no cap on money, and he is told first.
- **Every window prices itself** (as amended after the review, section 10: a fresh reading before the setup, the
  projection before the controls and against the 60% ceiling too). It reads the plan's meter where the backend
  gives one (Codex: `x-codex-primary-used-percent`; Claude: the unified rate-limit headers in the gateway's log,
  their exact reading *(open)*), projects the window, and does not prime when the projection passes the share the
  owner gave (decision 2). It stops at any quota, limit, wait or overage sign, as `agent_gateway.py` does.

### 5.3 The calendar

- **Never during a Team vs Solo round: apart in time.** A window starts only from 08:00 to 20:00 local and must be
  planned to end by 20:30; `--go` refuses otherwise, the window sends nothing after 20:30 and adds no rounds that
  would end later. Team vs Solo's rounds start at 22:00. `--go` also refuses while the round's lock folder exists
  (`team-vs-solo/runs/real-run.lock`, taken by `runner/round.mjs` for every real run), and looks again before every
  request; a watcher looks for it every 5 seconds as a backstop (section 10).
  A window is also not started on a login within 6 hours before a round planned on that login (the chief's
  calendar; the round needs the quota).
- **Never across the weekly night** (Mondays 23:00 to Tuesday 11:30, Bucharest) on the Codex and Devin logins: the
  window takes `night.py`'s per-client lock and is refused while the night holds it.
- **The Claude plan is the owner's working tool** (about 54,000 of his Pi's answers in 14 days were Claude's). Its
  windows were first to run in his night hours (00:00 to 07:00), which met no part of the day; on 2026-11-29 the
  owner lifted that limit ("measure anytime"). A Claude window now keeps the daytime rule alone, like the others:
  it starts from 08:00 to 20:00 and ends by 20:30 local, and its share of the meter (5 points of the weekly meter a
  week, decision 2) stays. Hours for a route, should he give them again, are one key in `OWNER_LIMITS`
  (`night_hours`, `harness/parity.py`), checked together with the daytime rule (`allowed_hours`). Never in overage
  (the run ends at a first 5-minute write where 1 hour was asked, as `tier-changed` does today).
- **Order of the windows**: section 8. Each is started by hand with `--go`; none is scheduled by a timer.
- **Two days per verdict** means a pair takes at least two calendar days when its first window does not decide it.

### 5.4 What the owner does, once

1. **The Claude token, made by the owner with `claude setup-token`** (about 2 minutes, a browser window; the owner's
   decision of 2026-11-29). Claude Code's own login cannot be used: on macOS it writes a login to the Keychain first,
   whatever its folder (docs/own-clients.md, section 1), and under the harness's throwaway home macOS then offers to
   reset the login keychain. The token lives a year and is kept in one file of groundtruth's, mode 600:

   ```bash
   export G="$HOME/groundtruth-clients"        # your GROUNDTRUTH_CLIENT_HOME
   mkdir -m 700 -p "$G/claude-code"
   claude setup-token                          # your everyday Claude Code, in your own terminal; a browser opens
   ```

   It prints a token starting `sk-ant-oat01-`. Save it alone in the file, without echoing it into your history:

   ```bash
   (umask 077; pbpaste > "$G/claude-code/oauth-token")   # after copying the token it printed
   chmod 600 "$G/claude-code/oauth-token"
   python3 harness/night.py --date <today> login claude
   ```

   `login claude` runs no login: it takes the date's snapshot when there is none, then checks the file (a regular
   file, mode 600, one `sk-ant-oat` token, nothing else) and runs Claude Code's status with the token as
   `CLAUDE_CODE_OAUTH_TOKEN`, in the harness's folders, sandbox and Keychain barrier. It worked when it says
   `login claude: done; the token file <client-home>/claude-code/oauth-token is there, mode 600, and Claude Code's
   status shows it as the subscription login (oauth_token)`. It never prints the token. Anything else names what is
   wrong (no file, mode, not one token, or the status: another login or an API key) and nothing is done. No
   Keychain dialog appears at any step; if one ever does, press **Cancel**, never "Reset To Defaults". To end it,
   revoke the token in claude.ai's settings and delete the file.
2. **Nothing for Codex**: the login is in `$G/codex-cli`. **Nothing for the keys**: `$G/keys.env` holds the three.
3. **Devin, only if the token hand-off fails** in its smoke run: one login of the scratch gateway's own, kept in
   `$G/parity-gateway/` (mode 700) between windows. The same fallback exists for Claude.
4. **Six decisions** (section 9). No step recurs.

## 6. Where a difference of ours is fixed

| The difference is in | Fixed in |
|---|---|
| What the gateway changes between Pi's request and the provider: the affinity header, the cache key, a lifetime added or removed, the cache marks, an added tool, the identity it presents, which account a conversation gets | **Provimux**: its code where the change is built in; the owner's configuration where a payload rule or a setting does it |
| What Pi sends because of how its model was registered: the request format (Claude Messages or Codex Responses), the model's flags, the transport, the developer message for `gpt-*`, `service_tier` | **pi-provimux** |
| What a long session adds: the longer lifetime, keep-warm requests, a rewritten cache key, the lifetimes that switch Pi's warmer on | **pi-cache-keeper** |
| What Pi itself sends | Not ours. A Pi setting where one exists, set or documented by pi-provimux; otherwise reported to Pi. Provimux can still undo it upstream, and then it is a Provimux fix |

Every fix follows the rule of Provimux's `client-parity.md` section 4.1: it makes our request **ask for the cache the
vendor's client asks for**, never look more like that client.

**The size effect on the Codex plan is not ours to fix**: it is the same with and without the gateway (1.1). What
is ours is to state it (section 7) and to stop measuring working sessions with a small prompt (P12).

**Candidates known from reading, none measured.** Each is an explaining arm waiting for a `different`; none is
changed before one.

| # | Difference | Route | Would be fixed in |
|---|---|---|---|
| 1 | Provimux appends an `image_generation` tool, so the tool list differs from Pi direct's | Codex plan | Provimux (`multimedia.disable-image-generation`, or not for a caller that sent none) |
| 2 | Pi direct sends message threads to `api.anthropic.com`; through the gateway it sends whole requests | Claude login, Anthropic key | pi-provimux (a model flag), if the direct arm proves better |
| 3 | Provimux asks 1 hour on a Claude login always; Claude Code asks 5 minutes in overage | Claude login | Provimux (P-1 of `client-parity.md`, deferred) |
| 4 | Through Provimux Pi cannot ask for 5 minutes on a Claude login | Claude login | Provimux, only if the owner wants the choice |
| 5 | pi-cache-keeper asks for the longer lifetime in a session and not in `pi -p` | every Anthropic route | pi-cache-keeper's documentation; no change to requests |
| 6 | pi-cache-keeper replaces the cache key by one per folder on OpenAI's own Responses API | OpenAI key, Pi direct only | pi-cache-keeper |
| 7 | A reused WebSocket carries `previous_response_id`, which Provimux removes on the HTTP path | Codex plan, long session | Provimux or pi-provimux, by what the session arm shows |
| 8 | A conversation can move between accounts when `routing.session-affinity` is off (Provimux's default) | every login with two accounts | Provimux's default, or the owner's configuration. Not measurable with one credential (section 9) |

**`prompt_cache_options` on the Codex plan: Provimux keeps removing it.** On the 12-hour probe's evidence the plan's backend
refuses the field itself with HTTP 400 (2026-11-29, `gpt-6.2-sol`, `ttl: "12h"`; 2026-11-30, `gpt-6.1-terra` and
`gpt-6.2-astra`, `results/codex-12h-2026-11-30/`). If Provimux passed it, every
request of a client that sets it would fail where it is answered today. Codex CLI sends none, so removing it is also
what parity asks. Three things stay to do, none of them a code change:

- record the refusal in `observed.json`'s `known` section (route `codex-subscription`, dated, with the run file);
- send the same single request again in the first window of every new GPT model on the plan (public reports say
  the field was accepted with `ttl: "30m"` on 2026-11-09 and 2026-11-17; `30m` is the default and asks for nothing);
- only if a `12h` request is one day **answered**: measure a 12-hour arm before Provimux changes, and pass the
  field for a login only when that arm is warmer.

For an OpenAI API key Provimux already passes the caller's `ttl` (commit `1554d56`); the `openai-api` pair checks
it in the upstream record.

## 7. What providers.dev needs

Only the data. How it is shown is the frontend's (the site's redesign of the cache evaluations section and what follows it).

A window gives the site two different things, kept apart (rewritten 2026-11-30; this section said before that a
parity run was never a `cache` run and fed no safe value, which no longer holds):

1. **Lifetimes, in `cache`: what the safe value is read from.** Each arm of a window that is one client as it ships,
   `own` (the vendor's client), `pi` (Pi straight to the provider) and `gw` (Pi through Provimux), is a `cache` run of
   its own, with its client named, read by the counting rules like every other run (`docs/counting-rules.md`;
   README, `parity_arm`). Its checks are the window's counted samples; its value is the counting rules', and it feeds
   the entry's safe value by the usual order of kinds: on a login the vendor's own client first, then `direct` (Pi
   direct is client `pi`, kind `direct`), then `proxy`. A window's ages are its pair's, around the documented
   lifetime: the runner's dense-ladder refusal (`require_dense`) is not applied to a parity plan, and the builder
   tests the runs from their youngest age instead of 2.5 minutes. The builder's jump mark (U2) reads them as any
   run. The long-session arms (`session`, `session-keepwarm`) are not published in `cache`: their keep-warm
   requests are no lifetime.
2. **The comparison of clients, in `parity`: the verdict of section 4.** `same`, `different`, `undecided` per arm
   and age, and the pair's `same`, `ours`, `backend` or `open`, say whether our clients get the cache the vendor's
   client gets. They are not a safe value and change none: at 60 minutes Fable 5.2's 10 rounds of 10 warm in every
   arm leave the rule undecided (12 rounds needed), while the counting rules count the age (two on-time checks).
   This list is still to build (P11). The site's import lets an unknown top-level key through today and ignores it,
   so publishing it breaks nothing before the site reads it.

One `parity` entry per route, model, lifetime setting **and size**:

```json
{"id": "parity-2026-12-03/codex-sol",
 "route": "codex-subscription", "model": "gpt-6.2-sol", "options": {"reasoning": "low"}, "lifetime": null,
 "days": ["2026-12-03", "2026-12-05"],
 "size": "real", "prompt_tokens": 24000, "vendor_floor_tokens": 19000,
 "reference": "codex-cli",
 "expected": {"lifetime_s": 1800, "source": "documented"},
 "arms": [
   {"arm": "own", "client": "codex-cli", "asks": {"lifetime": null, "affinity": "session-id", "cache_key": true},
    "control": {"warm": 2, "total": 2},
    "checks": [{"age": "5m", "age_s": 300, "warm": 21, "total": 24}, {"age": "20m", "age_s": 1200, "warm": 20, "total": 24}],
    "not_counted": 0},
   {"arm": "gw", "client": "pi+cliproxyapi", "asks": {"lifetime": null, "affinity": "session-id", "cache_key": true},
    "upstream": {"requests": 102, "affinity_equal": 102, "cache_key_equal": 102, "prefix_same_as_priming": 48},
    "changed_by_gateway": ["tools[image_generation]", "originator"],
    "control": {"warm": 2, "total": 2}, "checks": ["…"], "not_counted": 1,
    "against_reference": [{"age_s": 300, "rounds": 24, "only_reference_warm": 2, "only_arm_warm": 1, "result": "same"}],
    "result": "same"}],
 "keep_warm": {"arm": "session", "requests": 0, "hit": 0},
 "verdict": "backend",
 "cause": null,
 "fix": null,
 "source": ["results/parity-2026-12-03/codex-sol.jsonl", "results/parity-2026-12-03/codex-sol-upstream.jsonl"],
 "note": null}
```

What the frontend needs from it, per route and model:

1. `verdict`: one of `same`, `ours`, `backend`, `open`. The site has a fixed sentence per value; groundtruth writes
   no sentence (the site's rule: a page prints fields, it generates no verdict text).
2. `days`, `reference`, and the size: `size` (`real`, `floor` or `small`), `prompt_tokens` (the whole prompt every
   arm of the entry had) and `vendor_floor_tokens` (null where there is no vendor client). The entries of one
   route, model and lifetime at different sizes belong together on the page, the `real` one first; a `small` entry
   has no own-client arm and its `reference` is `pi`.
3. Per arm: `client`, `checks` (the shape `cache` runs already have), `result` against the reference with its
   rounds and the two one-way counts, what the arm `asks`, and `tools`: the keys every `cache` run carries since
   `8fd7bd8` (`pi`, `pi_provimux`, `provimux`, `transport`, `cache_warming`, `probe`), with two more inside `parity`,
   `pi_cache_keeper` and `own_client` (the vendor client's version), null where an arm has none.
4. For `ours`: `cause` = `{"field": "…", "where": "provimux | pi-provimux | pi-cache-keeper", "shown_by": "<arm id>"}`
   and `fix` = `{"in": "…", "version": "…", "measured_again": "<parity id>"}` once it exists.
5. For `backend`: `expected` and the reference arm's counts; and whether it was shown by the vendor's own client
   (`reference` is an own client) or without one.
6. `keep_warm` for the long session.
7. For the lifetime evaluations the page already shows: the whole-prompt size of every Pi run (`prompt_tokens` on a
   `cache` run of `agent_gateway.py`, from P12), so that a small-prompt evaluation such as S2 reads as one.
8. `source` and `note`, for the folded part.

Client ids: `own` arms keep their ids (`codex-cli`, `claude-code`, `devin-cli`); `gw` is `pi+cliproxyapi`; `pi` is
Pi direct, in `cache` too (kind `direct`); `pi+cliproxyapi+session` exists only inside `parity`.

`scripts/build_observed.py` builds `parity` from `observed/manifest.json` (a `parity` list: id, files, route, model,
options, size, reference, expected, and for `ours` the cause) and the raw files, with the rule of section 4 from one
module shared with the run. It refuses: a `verdict` the counts do not give; `ours` without an explaining arm that is
`same`; `backend` without an expected lifetime; an arm whose priming size is outside 3% of the entry's
`prompt_tokens`; two sizes added into one entry; a `real` entry below the vendor client's floor; a `different`
resting on one day; a gateway arm with fewer upstream rows than requests.

## 8. The order of the work

Each task with its test.

| # | Task | Where | Its test |
|---|---|---|---|
| P0 | Land `codex-cache-ab` (`1cc2ec7`, with AB3) on `main` | groundtruth | The commit hook passes; the README's tables match the three `.jsonl` files (a script counts them) |
| P1 | `harness/parity_rule.py`: the rule of section 4 as pure functions (`compare(rounds)`, `falls_short(checks, expected)`, `verdict(pair)`) | groundtruth | Table tests: every threshold of 4.1 and 4.2; the nine rows of 4.1's table recomputed to one decimal; the 13 rounds of `gw` against `pi` in AB1 to AB3 as an arithmetic fixture (1 and 1: not decided, never `different`); a `different` on one day stays a candidate |
| P2 | `harness/parity.py`: the plan file, arms as drivers (`own` from `clients.py`, `pi` and `gw` from `codex_cache_ab.py`), the sizes of 3.2 (`F` computed from the baselines, the `floor` row decided from it, sizing to 3%), rounds, the scratch gateway, the guards (ports, the Team vs Solo lock, the night's lock, the meter), `--dry-run` | groundtruth | No network: a stand-in provider on loopback and stand-in clients. A window of 3 arms × 12 rounds ends with every sample accounted for; ports 8317 and 8787 are refused; a lock folder that appears mid-window stops the sending; an arm 4% off its size stops before priming; a stand-in client with a 17k baseline gets `F` = 19k and no separate `floor` row, one with 9k gets it, and one whose `F` is exactly 18k (three quarters of `real`) does not; the settings copier takes the named keys only (a secret planted in any other section of a fixture configuration never reaches the scratch one); `--dry-run` sends nothing |
| P3 | The credential hand-off for Codex, Claude and Devin; `night.py login claude` back | groundtruth | The scratch credential never holds a refresh token (a test reads the file the code writes); it is gone after `gateway-down`, also after a crash; no token in any log line (the secret scan over a full stand-in window) |
| P4 | The upstream record (3.6) from the gateway's log, and its public projection | groundtruth | Fixture logs of the three formats (made by a scratch Provimux against the stand-in provider): equal and not-equal cases, an added tool, a removed field, a changed prefix; no session id, key, response id or header value in any published row |
| P5 | The long-session arm (`pi --mode rpc`, the owner's three settings, keep-warm rows) | groundtruth | Against the stand-in: a session whose stand-in warmer fires twice records two `keep-warm` rows and one counted check; a check with two model requests is not counted |
| R1 | Review by the other model family | groundtruth | Its findings closed |
| P6 | The Codex windows: `gpt-6.2-sol` first (with the `small` rows and the one `prompt_cache_options` request), then `gpt-6.1-terra`, then `gpt-6.2-astra` | a run | Every gateway request has its upstream row; at least 10 of 12 rounds count per comparison; the pair has a result by the rule or goes to its second day |
| P7 | The Claude windows, after the owner's login: `claude-opus-5-5` at `1h`, then `5m`, then `claude-fable-5-2` | a run | As P6; the lifetime each arm writes is the one the pair asked (Claude Code and the gateway report it) |
| P8 | The Devin window: `swe-2-1` | a run | As P6; the Devin CLI reported cached tokens in its control, or the pair says the own client measured nothing |
| P9 | The key windows: Anthropic, OpenAI, OpenRouter, after the keys the gateway holds are listed | a run | As P6; the ledger matches the estimate within what the replies report |
| P10 | Each `ours`: the explaining arm, the fix in its repository, review, release, the pair measured again | Provimux, pi-provimux or pi-cache-keeper | The pair's new entry is `same`, and names the fix's version |
| P11 | `build_observed.py`'s `parity` section and the manifest entries; then the site reads it | groundtruth, then the site | The builder's refusals of section 7, one test each; `observed.json` rebuilt equals the committed one |
| P12 | `agent_gateway.py`: the block sized to a whole-prompt target (default the realistic size) instead of 700 words; the whole-prompt size recorded in the start line and carried by `build_observed.py` into each of its `cache` runs (`prompt_tokens`, null on older files that give none; S1, S2 and the other runs of 2026-11-27 get theirs from their own priming usage) | groundtruth | A stand-in run with a 1.2k baseline primes within 3% of the target; `observed.json` carries the size on every `agent_gateway` run; S2's reads about 2,850 |

P1, P4 and P12 do not depend on each other and can be built side by side. P6 needs P1 to P4 and the review; P7 also P3's
Claude part and the owner's login; the `session` arm (P5) can join from the second Codex window.

## 9. The owner's decisions, and what is not proven

**Decisions.**

1. **Is "same" the rule of 4.1** (a difference of 30 points ruled out; 12, 24 or 48 rounds; a "different" on two
   days)? Recommended: yes. A tighter "same" (15 points) needs about 100 rounds per age and four times the quota.
2. **How much of each plan's meter parity may use.** Recommended: Codex up to 10 points of the weekly meter a week,
   and no window started above 60% used; Claude up to 5% of the weekly meter a week (at night at first; any hour of
   the day since 2026-11-29); Devin one window,
   then decide from what it cost.
3. **The realistic size.** Recommended: 24,000 tokens for every pair (the vendor client's floor where that is
   larger): it is inside the 10k to 25k of a working session, above Codex CLI's floor, and the size AB2 already
   ran at. A second realistic size (about 10k) would double the `real` windows; the `small` row at 8.4k covers that
   ground for Pi's arms.
4. **The models.** Recommended: the table of 2.2. The Codex plan's three models cost the most; if one must wait, it
   is `gpt-6.2-astra` (it holds its cache best in every earlier run).
5. **May the run copy the request-shaping settings of the live `provimux.conf`** (the seven keys of 3.5, no
   credential, nothing printed) into the scratch gateway? Recommended: yes. Without it the pairs say what
   Provimux's defaults do, not what the owner's gateway does; M-4 of the earlier design asked the same for the
   payload rules.
6. **The long session with the owner's settings or with pi-cache-keeper's keep-warm on.** Recommended: his settings
   first (keep-warm is off in them), and keep-warm on as one more row for the Claude pairs only, where the
   extension can act.

**Not proven.**

| Question | Settled by |
|---|---|
| Whether Codex CLI's cache survives at 10 minutes because its prompt is large or because 14k of it is a prefix shared by every session | Not by these arms: Codex CLI cannot be run without its prefix. Pi at 24k against Codex CLI at 24k (the `real` row) says whether size alone is enough |
| Whether size matters on any route but the Codex plan, and on its other models | Each route's `small` rows, in its first window |
| Whether Pi at 8.4k (8 of 10) is short of Pi at 24k (6 of 6) | The Codex pairs' `small` and `real` rows, 12 rounds and more each |
| Whether today's Codex result holds on another day | P6's second day |
| Whether the access-token hand-off works for a Claude login and for Devin, in Pi and in Provimux | P3's smoke runs; else the one-time gateway login |
| Whether the gateway's log holds every upstream request of a WebSocket session as it does over SSE | P4's fixtures and P5 |
| Which response headers give the Claude plan's meter on an answered request | P7's smoke run |
| Whether the owner's gateway keeps a conversation on one account (`routing.session-affinity`), and what happens when it does not | Not by a scratch gateway with one credential. `agent_gateway.py`'s runs on the live gateway recorded one account per run on 2026-11-27 |
| What the vendor's client sends, per request | Not recorded: read from source and documentation. A recording relay would change the client |
| What Devin's service receives, byte for byte | Not from Provimux's log (3.6) |
| Whether Anthropic leaves the per-request billing line out of the cached prefix | The Claude pair's upstream fingerprints against its cache reads (earlier runs were warm through 55 minutes, so it does not break the cache) |
| Whether Pi's message threads change the cache | The Claude pairs' `pi` against `gw` |
| Why the Codex plan misses at random at all | Only OpenAI |

## 10. After the review (2026-11-29)

The review by the other model family (R1) found the window not ready. What changed, with the chief's decisions:

- **The Team vs Solo lock reaches idle sessions.** A watcher thread looks for the lock every 5 seconds whatever the
  window is doing; when it appears it wakes the window and kills every child of the window's process (Pi's sessions
  and runs, the own clients, the scratch gateway); the window ends as stopped. Since the second review it is the
  backstop: windows and rounds are kept apart in time (below), and a few bytes in flight at that moment are accepted.
- **At most 24 long-session processes open at once.** The session arms take only the rounds that fit, spread over the
  window (`fit_sessions`); the other arms keep every round. The cost: a Claude or Anthropic 1-hour window with both
  session arms (6 processes a round, all open at 55 minutes) gives them 4 rounds of 12, so their 12 rounds take 3
  windows (24 take 6); with one session arm, 8 of 12 (2 windows). The Codex plan (5 and 30 minutes) and Devin keep all
  12. A capped arm's comparison is over its own rounds and never extends the window.
- **The meter covers the whole window.** A fresh reading before the setup (the Codex plan: the usage endpoint Codex
  CLI's status reads); the projection before the controls and before every block of rounds, against the week's share
  and the 60% ceiling; saved readings expire at the provider's reset time; on a route whose meter header is not known
  (Claude) the first window is the smoke run, and every request sent is recorded in the ledger (since the second
  review: on disk before it is sent, as the client counts it); a 1-hour window ends
  at a 5-minute write (the own client's 5-minute and 1-hour writes are kept).
- **The upstream record is complete or says so.** A window is complete when every priming and every check it sent
  through the gateway has its row, sample by sample; otherwise its result says "upstream incomplete". Keep-warm and
  other extra rows are recorded and decide nothing. A WebSocket connection is split into its requests from Provimux's
  timelines (`api.websocket.request` and the frames after it, paired with the client's `websocket.request`); a
  connection that cannot be split marks the session arm "not split" and does not fail the window.
- **Accounts and routes.** Over the WebSocket the account marker is read from each turn's `response.created`; an
  answer without one, or a check named by another account than its priming, does not count. Devin's gateway arms ask
  for `devin/swe-2-1`, the id the gateway registers.
- **Ages.** The ChatGPT plan and Devin's GPT models document no lifetime of their own: OpenAI's 30 minutes is kept for
  the OpenAI API and OpenRouter's `openai/*` only. The Codex pairs are checked at 5 and 30 minutes, 30 a plain age;
  they have no expected lifetime, so their verdict is `same`, `ours` or `open`, never `backend`.
- **The rule ends at 48 rounds**: a split the sign test calls different but not confirmed is "not told apart" there.

**After the second review (2026-11-29, evening): the runner does less.** The second review found three blockers, all
in machinery that tried to be exact in hard corners. The chief's decision: delete rather than perfect.

- **The day.** A window starts only from 08:00 to 20:00 local and must be planned to end by 20:30; `--go` refuses
  otherwise. It sends nothing after 20:30 and adds no rounds that would end later. Team vs Solo's rounds start at
  22:00, as the board schedules them. The watcher stays as the backstop.
- **The meter.** Each request's ledger row is written to disk before the request is sent; what the client reports
  beyond it (a baseline of 2 model calls, a long session's keep-warm requests) is a second row once it answers. A
  window killed before its end leaves its rows, and is charged its requests at the plan's rate. The meter is read
  before and after each window: when the provider's reset fell inside the window, the two readings are of two periods
  and are not subtracted; the window is charged its projected cost, in the new period. The fresh reading before
  setup and the 60% ceiling are as built.
- **The upstream record.** Complete means every priming and every check has its row. A retry is one row, with the
  final attempt's status and the number of attempts.

**What the runner does not do.** It has no gate: nothing stands between the scratch gateway and the provider, and
parity is kept apart from Team vs Solo by the clock, with the watcher as a backstop. It never deletes the gateway's
logs: they stay, private, in the window's scratch folder under `$G` on the owner's machine, and only the public
projection is published. It counts retries and does not itemise them: one row per request, its final status and its
number of attempts. It runs windows only from 08:00 to 20:30 local, on every route; the Claude plan's night hours
were lifted by the owner on 2026-11-29 (5.3), so a Claude window starts in the day like the others.

## 11. After the first real window (2026-11-29)

The first real window (the Codex plan, `gpt-6.1-terra`, `real` at 24k; results on the branch
`parity-results-2026-11-29`) found four faults in the runner. What changed:

- **The account of a WebSocket answer.** Provimux names the answering account at the top level of the turn's
  `response.created` frame (`{"type": "response.created", "provimux_account": …, "response": {…}}`); the recorder read it
  only inside `response`, so no answer of the `session` arm was named and none of its 30 samples counted. The recorder
  reads both places now, with the auth kind. And a gateway arm's answer that still reaches the window unnamed is named
  by the gateway's own record of it (its request log, read in memory: `Window.name_accounts`) before the window decides
  whether to extend and before it ends; a priming and a check named by two accounts still do not count. Its test
  fixture is made from the window's own private records and logs, every identifying value replaced
  (`test/fixtures/parity_window/`), so it has the real shape: a hand-made fixture with the marker inside `response`
  had passed.
- **A WebSocket connection over HTTP upstream is split.** Provimux sent the long session's turns upstream over HTTP:
  the log has the turns in the downstream timeline and one numbered `API REQUEST n` and `API RESPONSE n` per upstream
  attempt, each with its timestamp. An attempt belongs to the latest turn sent before it (as over a WebSocket
  upstream), so the connection is split into its turns, and its rows say `sse` upstream.
- **The baseline is recorded as a baseline**, by its sample, never by its text (its prompt ends in the check's words;
  through the gateway a developer message comes first, so it was read as a check).
- **Extension.** A window is extended only for comparisons that have counted rounds and are short of them. An arm
  with samples and not one counted stops the extension of the whole window and is reported `broken` in the window's
  end, with the reason most of its samples gave: more rounds cannot make it count.
- **The meter.** Each answer that carries the meter's header moves its last reading, and a `meter-reading` row records
  each new reading as it comes; the window's end row has the first and last readings. (Only Pi direct's answers carry
  the header on the Codex plan: Codex CLI reports none, and Provimux does not pass the plan's headers on.)
- **The floor window**: measured apart only where `F` is **below** three quarters of `real` (section 3.2).
- **A replay**: `harness/parity.py replay --scratch <G>/parity/<window>` judges a window's records again with the
  runner as it is (its `raw.jsonl` and the gateway's logs, read only), and prints counts and comparisons, `session`
  against `gw` included. Sends nothing. Replayed, the first window's 30 session samples all count; over rounds 0 to 11,
  `session` against `gw` is same at 5 minutes (n 12, b 0, c 0) and undecided at 30 minutes (n 12: the session check
  read 0 tokens twice where `gw` was warm).

## 12. The OpenAI key (2026-11-30)

- **The key routes' scratch gateway** (P9), built for the OpenAI key: the key from `<G>/keys.env` goes into the
  scratch configuration only, as one `api-keys.codex` group on `https://api.openai.com/v1` (removed with the
  configuration at `gateway-down`). `gw` and `session` run there; the Anthropic and OpenRouter keys still wait.
- **Codex cloaking.** Provimux up to `v8.1.8-pmx.1` sent an API-key request with Codex's `originator` and
  `User-Agent`, and OpenAI refused every one for an organisation with the API-credits benefit (HTTP 400
  `codex_byok_restricted_by_api_credit_promo`). `v8.1.8-pmx.2` cloaks no API key unless its entry opts in; the
  scratch gateway runs it as shipped (`--provimux <binary>`; its version and commit are in the window's `gateway`
  line). A route may still add settings of its own (`gateway_add` in the plan); none does.
- **12 hours** are asked by the recorder (`GT_CACHE_TTL`, `prompt_cache_options.ttl`) on `pi` and `gw`; OpenAI
  answers `ttl: "12h"` and writes 12 hours on GPT-6.2 Sol, GPT-6.2 Astra and GPT-6.1 Terra.
- **The planned end is the last check** (`planned_span_s`): the setup (180 s), the rounds 120 s apart, the last
  round's primings (60 s), the oldest age and the last answer (30 s). It was the oldest age x 1.1 plus 15 minutes,
  which refused any 12-hour window of the day. The lateness rule of a check (age x 1.1 + 90 s) is unchanged: it says
  whether a check counts, not when the window ends. `--dry-run --at HH:MM` says how many rounds fit the day
  (`rounds_that_fit`). A window keeps the computer awake (`caffeinate -i -w`).

## 13. The Muse subscription (2026-12-02)

`meta-subscription` is in (the owner: "we have subscription"). What is new, and what stays open:

- **One credential, the owner's one step** (plan/muse-login.md): the released Provimux's `-meta-login` writes the minted
  Muse Code key to `<client-home>/muse-code/meta-login/` (mode 600). Muse Code's own login is never run: on macOS
  it is kept in the Keychain first. harness/handoff.py gives the key to Muse Code as `META_API_KEY`, and to the scratch
  gateway as one Meta credential without its device token, so the gateway cannot mint another key. A key on which
  Meta did not mark the subscription active (`is_subs_active`) is refused: it would be billed pay-as-you-go.
- **Arms**: `own` Muse Code (reference), `gw`, `session`. There is no `pi` arm: Pi has no Meta provider of its own here.
- **No added cache rule**: the route keeps the scratch gateway on Provimux's defaults (`gateway_settings: default` in
  the plan), because the live configuration's payload rule asks Meta for 24 hours on every Muse request.
- **Lifetimes**: Meta documents none for its default (`in_memory`), so 5 and 30 minutes are plain ages. `24h`
  (`prompt_cache_retention`, Responses) is asked by the recorder on `gw` (GT_CACHE_RETENTION). Muse Code 1.4.25 cannot
  ask it: its binary has no such field. A lifetime may now have its own reference arm (`reference`): `gw` for `24h`.
  The 24-hour age and the next one (26 hours) fall on the next morning. `parity.py --go` refuses such a lifetime
  (`overnight`) until a window can send nothing from 20:30 to 08:00 and keep its sessions overnight. The dry run
  prints each age's check times.
- **What the gateway changes** (Provimux 8.1.8-pmx.3's Meta executor, from its source): Muse Code's identity headers,
  and, unless the client sent `X-Tbh-Session-Id` itself, a new session id on every request (`X-Tbh-Session-Id`,
  `X-Meta-Ai-Gateway-Session-Id`). Muse Code keeps one id per session. If Meta routes its cache by session, that alone can make `gw` and `session` differ from `own`. The
  upstream record shows the headers by name.
