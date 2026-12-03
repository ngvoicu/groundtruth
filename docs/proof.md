# The proof of a published value

Every value in `observed.json` says whether it meets the owner's bar, as a `proof` computed by
`scripts/build_observed.py` from the runs themselves. providers.dev reads it and decides none of it again.

```json
"proof": {"met": false, "clients_present": ["codex-cli", "pi"], "clients_missing": ["pi+cliproxyapi"],
          "reasons": ["client_missing: no run through pi+cliproxyapi meets the bar"]}
```

- `met`: the value meets the bar. True exactly when `reasons` is empty (and so `clients_missing` too).
- `clients_present`: the clients people use on the route that have a run of this value meeting the bar by itself.
- `clients_missing`: those that have none.
- `reasons`: why not, each `code: words`, the item's own first, then one `client_missing` per missing client.
- `not_applicable` (only where it applies): the clients the bar cannot ask for on this value, and why.

## The bar

A published value is a proof when all five hold (the owner's bar, `.specs/reliability-proof`, P1 to P5):

| # | Holds when | Reason codes when not |
|---|---|---|
| P1 | It is **measured**. A `known` lifetime (it follows from how requests are built) is not | `not_measured` |
| P2 | Each client people use on the route has a run of the value that meets P3 to P5, **each by itself**. On a login: the vendor's client (Claude Code, Codex CLI, Devin CLI, Muse Code, the Antigravity CLI), Pi direct where Pi has a provider for the login (the Claude and Codex logins), and Pi through Provimux. On a key: Pi direct and Pi through Provimux. groundtruth's own probe (`direct`, `cliproxyapi`) is measured, and is no such client | `not_a_client_people_use`, `client_missing` |
| P3 | **Recent and current**: measured on or after 2026-11-24, through Provimux 8.1.8 or later where it went through a gateway, with the versions of what sent it recorded (`tools`; `tools_missing` names any that is not) | `before_2026-11-24`, `old_gateway`, `versions_not_recorded` |
| P4 | At the **realistic size**: 24,000 tokens (32,000 on the Claude plan), within 3% either way (23,280 to 24,720; 31,040 to 32,960), with the size recorded (`prompt_tokens`). A run that records sizes but not the one its samples were primed at (the TypeScript probe records its control's priming and its checks' prompts, not a sample's priming; a Pi run of `harness/probe.py` whose primings report 3 tokens) is `size_not_established`, its reason naming what it records and what is missing; `size_not_recorded` only where it records none | `size_not_recorded`, `size_not_established`, `size_below_realistic`, `size_above_realistic` |
| P5 | **By the counting rules** (`docs/counting-rules.md`): the run counts and stands (a stale run a newer one retired does not, I6), no thin ages, no jump, and each documented lifetime checked exactly with the age after it, where a check there could change the value (below the run's first miss). A run whose own control read nothing ended there by the method and primed no sample: it is `stopped_at_cold_control` (naming the run it continues, whose checks it publishes), not `size_not_established`; a size it did record is still judged by P4 | `counting_rules`, `not_standing`, `stale`, `thin_ages`, `ages_jump`, `documented_age_unchecked`, `documented_ages_missing`, `stopped_at_cold_control` |

**A value** is a route, a model and the lifetime the request asked (`options`: `ttl`, `prompt_cache_retention`,
`prompt_cache_options.ttl`; none asked is the default). The clients' runs of one value are compared, whatever their
reasoning level or size; each run carries the proof of its value, with its own reasons first. A run that meets the
bar by itself on a value whose other clients do not is `met: false` with `client_missing`.

P5 is the counting rules as they stand (2 on-time checks an age). The plan's 4 checks an age on ladders (6 at the
edge) and 12 rounds in a comparison are how runs are made from 2026-12-02, not part of the bar a published run is
read by.

**Where the bar cannot apply** (`not_applicable`, the plan of 2026-12-01, section 1.1):
- the Claude login's default lifetime and its 5 minutes through Provimux: every cache mark through Provimux on a
  Claude login is written for 1 hour, so Pi through Provimux has no 5-minute value (`docs/cache-parity.md`, 2.2);
- the Devin CLI on Devin's GPT models: it reports no cached tokens.

## Windows and output limits

A `limits` row's proof is about the input window it bounds: measured since 2026-11-24 on the path that could cap
it, Pi through Provimux 8.1.8 or later, with a refusal that names or bounds the window. Only a refusal that says the
input passes the context window bounds it ("Your input exceeds the context window", "prompt is too long: N tokens >
M maximum", "maximum context length is N tokens"): a rate limit (429), a server error or a refusal of the request for
another reason bounds nothing (`no_window_refusal`), and so does a 400 that only mentions the window (a parameter it
refuses: "Unsupported parameter: context window cannot be configured"). The refusal must be the one at the published
bound: the request whose size `input_refused` is (its `refused_tokens` or `refused_stated` evidence), or the message
that names `context`. A refusal of a larger request (`refused_n`, `refused_kind`, which prove no number) proves nothing
about the bound and never makes the row `met`. A walk of `harness/limits.py` through a scratch Provimux
(`parity.py limits`, client `cliproxyapi`) is that path's request and stands for it; its first row's tags name the
gateway's version, joined by the walk's own model id (its evidence's `row_model`, `devin/swe-2-1` for the public
`swe-2-1`). Codes: `not_through_provimux`, `before_2026-11-24`, `old_gateway`, `no_refusal`, `no_window_refusal`. The output limit is published beside it and is not part of the row's proof.

## Client versions

`tools` names what sent a run's requests. What each client needs (`TOOLS_NEEDED`): Pi through Provimux `pi`,
`pi_provimux` and `provimux`; Pi direct `pi`; a vendor's client `client`; the probe `probe` (and the gateway's
version through a gateway). A version not recorded is null, and `tools_missing` says why.

A parity window records them itself from 2026-12-03 (`harness/parity.py`, its `versions` line: Pi, pi-provimux,
pi-cache-keeper, Provimux and the vendor's client, the numbers alone; a window that cannot name one sends nothing),
and the builder refuses a window of that date or later without them: every version the window's arms run (Pi for
Pi's arms and the long session, pi-provimux and Provimux for the arms through the scratch gateway, pi-cache-keeper for
the long session, the vendor's client for `own`), wherever the runner put its `start` line. An unknown or empty
version (`"unknown"`, `""`) is a missing one. A version is the number alone (`1.7.0`, `8.1.8-pmx.4`, Muse Code's
`1.4.25-R9361.1`), in a window's `versions` line, in `observed/parity-versions.json` and in a manifest's
`client_version` alike; a `client_version` that differs from the version the run records is refused. The windows
before it take their versions from
their run logs (`observed/parity-versions.json`: the window's private folder under `GROUNDTRUTH_CLIENT_HOME`, its
start line, each with where it was read); a version found nowhere is null with its reason.

Tests: `test/test_proof.py`.
