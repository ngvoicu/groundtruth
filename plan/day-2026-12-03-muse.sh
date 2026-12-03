#!/bin/bash
# Thursday 3 December 2026: the Muse subscription's measuring day (EET, Bucharest). The Muse models providers.dev lists
# on `meta-subscription` (muse-spark-1.3, muse-ember-1.0, muse-wonder-1.0), through Muse Code itself and through Pi and
# a scratch Provimux, side by side. Every entry keeps the day rule (harness/day.py, harness/parity.py): it starts from
# 08:00 to 20:00 and is planned to end by 20:30; nothing is sent after 20:30. Scratch gateways only, ports 18500 to
# 18599 (never 8317 or 8787); CONSENSFLOW_* and CF_* unset for every runner.
#
#   plan/day-2026-12-03-muse.sh dry          # every entry's own dry run at its planned time: nothing is sent
#   plan/day-2026-12-03-muse.sh list         # the entries
#   plan/day-2026-12-03-muse.sh go M1        # one entry, for real (at its time)
#
# Before anything: the owner's one step, plan/muse-login.md (the measuring setup's own Muse login, one file under
# <client-home>/muse-code/meta-login, mode 600). Until it is there every entry that sends is refused.
#
# One account (the Muse subscription): its parity windows one after another (each takes the login's lock: a second
# one is refused while the first runs); the Muse Code ladders side by side after them (three models, one client).
#   M0       the smoke window: the baselines of the three arms only (the key works, the model ids, one model call per
#            Muse Code turn, the scratch gateway's record of Meta's requests)
#   M1-M3    cache parity at the realistic size (24k), default lifetime, 12 rounds, ages 5 and 30 minutes (Meta
#            documents no lifetime for its default, `in_memory`), arms: `own` Muse Code (the reference), `gw` Pi with
#            pi-provimux through the scratch gateway on Provimux's defaults (no added cache rule: the live
#            configuration's 24-hour rule is not copied), `session` Pi as a user runs it, a long session with
#            pi-cache-keeper, through the same gateway
#   MC-*     Muse Code alone, a ladder from 2.5 minutes to 1 hour (4 per age, 6 at 2.5, 5 and 7.5): does it cache
#            the conversation at all today, or only its own system prompt? Two cold controls end a ladder after five
#            requests, and that is the answer
#   L24-*    Meta's long setting (`prompt_cache_retention: 24h`, documented on Responses): `gw` asks it, ages 1, 4
#            and 8 hours, 24 hours and the next age (26 hours) the next morning. Muse Code cannot ask it (its binary
#            has no such field). Fri 4 Dec from 08:00 with checks on Sat 5 Dec to about 11:00: harness/parity.py holds
#            the window overnight since 2026-12-03 (nothing sent from 20:30 to 08:00)
set -uo pipefail
cd "$(dirname "$0")/.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
export GROUNDTRUTH_CLIENT_HOME="$G"
OWN=results/own-clients-2026-12-03
OUT=results/muse-2026-12-03
# Released code only, the released pair of 2026-12-02. Pi's extensions: the npm packages pi-provimux 105.0.13 and
# pi-cache-keeper 0.12.1 (npm's latest on 2026-12-02 after that release), installed as Pi installs a package
# (npm install <pkg>@<version> --prefix <folder> --legacy-peer-deps) into a folder of their own for this day.
pinned() { echo "$G/pi-extensions-2026-12-03/$1/node_modules/$1"; }
# The scratch gateways: Provimux 8.1.8-pmx.4 (0bff7cce1), a copy of the darwin_aarch64 binary from the GitHub release
# v8.1.8-pmx.4, its archive checked against the release's checksums.txt (sha256 0f3935f6...c8f9df); not Homebrew's,
# not the one on PATH, not a checkout.
PMX="$G/bin/provimux-v8.1.8-pmx.4"
# Muse Code pinned too: a copy of its launcher and of the 1.4.25-R9361.1 binary (the installed one on 2026-12-02), in a
# folder of its own that goes first on PATH. With MUSE_NO_AUTO_UPDATE=1 (harness/clients.py) the launcher runs that
# binary and never updates it, whatever the owner's own Muse Code does during the day.
MUSE_VERSION=1.4.25-R9361.1
MUSEPATH="$G/bin/muse-$MUSE_VERSION.path"
PAR="python3 harness/parity.py --route meta-subscription --extension $(pinned pi-provimux) --cache-keeper $(pinned pi-cache-keeper) --provimux $PMX"
PROBE="python3 harness/probe.py --harness muse --client-home $G --out $OWN"
# The re-runs' reference: the gateway's arm, and why (a text with spaces: passed apart from $cmd, which the
# entries word-split; the entries that name `--reference` get it)
REF_WHY="Muse Code caches its own system prompt but never the conversation (run H5 of 2026-11-07; today its controls were cold, at 0 or only its own ~32k prefix: all three models at low, Spark and Ember also at high): its cold controls are recorded, the window compares against gw"
refwhy() { case "$1" in *"--reference "*) printf '%s\n' --reference-why "$REF_WHY" ;; esac; }
MC_AGES="10m,15m,20m,30m,60m"   # with 2.5, 5 and 7.5 minutes, always added (6 checks each: --edge)

# id | start | group | what | the command (without --go / --dry-run)
ENTRIES=(
  "V|07:55|M|Versions: Muse Code, Provimux, pi-provimux, pi-cache-keeper (local files only, nothing sent)|VERSIONS"
  "M0|08:00|M|Smoke: the three arms' baselines, Muse Spark 1.3|$PAR --model muse-spark-1.3 --smoke"
  "M1|08:20|M|Parity at 24k, Muse Spark 1.3, 5 and 30 min|$PAR --model muse-spark-1.3"
  "M2|09:25|M|Parity at 24k, Muse Ember 1.0, 5 and 30 min|$PAR --model muse-ember-1.0"
  "M3|10:30|M|Parity at 24k, Muse Wonder 1.0, 5 and 30 min|$PAR --model muse-wonder-1.0"
  # The re-runs of 2026-12-03: M0-M3 at 08:00-10:30 stopped in ~10 s (gw: no baseline): pi-provimux 105.0.13
  # registers the Muse models through a Meta login with no thinking levels (only `off`) and refused `pi -p --thinking
  # low` before sending anything. The re-runs: own arm --reasoning-effort low as planned; Pi arms no reasoning field
  # (--pi-thinking none: no --thinking, no defaultThinkingLevel); reference gw (REF_WHY); one at a time, by hand.
  "M0r|13:00|M|Re-run, Pi no level: smoke, Muse Spark 1.3|$PAR --model muse-spark-1.3 --pi-thinking none --smoke"
  "M1r|13:10|M|Re-run, Pi no level: parity at 24k, Muse Spark 1.3, 5 and 30 min|$PAR --model muse-spark-1.3 --pi-thinking none --reference gw"
  "M2r|14:15|M|Re-run, Pi no level: parity at 24k, Muse Ember 1.0, 5 and 30 min|$PAR --model muse-ember-1.0 --pi-thinking none --reference gw"
  "M3r|15:20|M|Re-run, Pi no level: parity at 24k, Muse Wonder 1.0, 5 and 30 min|$PAR --model muse-wonder-1.0 --pi-thinking none --reference gw"
  # The evening of 2026-12-03 (owner, 16:10: "measure everything, even now"), after Meta's 429 of 13:55 (retry-after
  # 14,681 s, lifted about 18:00): Spark again, reference gw, as M2r and M3r ran: Pi's arms ask
  # no level (--pi-thinking none), so Pi applies its default: no field on the first request, effort medium on every
  # later one (pi-provimux learns the model's levels from the first answer); the end line counts them (efforts_sent).
  # The sizing reads a priming's own request (a priming answered with a tool call is primed again: M1r 12:02).
  "CHK|18:01|M|The account check before M1e: one gw baseline through the scratch gateway (smoke, arm gw only)|$PAR --model muse-spark-1.3 --pi-thinking none --arms gw --reference gw --smoke"
  "M1e|18:05|M|Evening re-run, Pi no level: parity at 24k, Muse Spark 1.3, 5 and 30 min|$PAR --model muse-spark-1.3 --pi-thinking none --reference gw"
  "MC-spark|11:35|M|Muse Code ladder, Spark 1.3 (2.5 min to 1 h)|$PROBE --model muse-spark-1.3 --ages $MC_AGES --edge 2.5m,5m,7.5m --label MC-spark"
  "MC-ember|11:35|M|Muse Code ladder, Ember 1.0 (2.5 min to 1 h)|$PROBE --model muse-ember-1.0 --ages $MC_AGES --edge 2.5m,5m,7.5m --label MC-ember"
  "MC-wonder|11:35|M|Muse Code ladder, Wonder 1.0 (2.5 min to 1 h)|$PROBE --model muse-wonder-1.0 --ages $MC_AGES --edge 2.5m,5m,7.5m --label MC-wonder"
  # L24 (2026-12-03 evening; the overnight window built that day): one process per window from Friday's primings to
  # Saturday's checks (1, 4, 8 hours on Friday; 24 and 26 hours on Saturday), nothing sent from 20:30 to 08:00. gw
  # alone (Muse Code cannot ask 24 hours), no level asked (Pi's default, as the day's windows). One per pair of days: a window holds the Muse login's lock of
  # its start date until its last check, so a second Muse window that day is refused; and no offset keeps a second
  # window's bursts apart from the first's (24- and 26-hour checks two hours apart). Armed: Spark, Fri 4 Dec 08:00.
  "L24-spark|08:00|L|24h asked through the gateway, Spark 1.3 (Fri 4 Dec; checks Sat 5 Dec to 10:27)|$PAR --model muse-spark-1.3 --lifetime 24h --pi-thinking none"
  "L24-ember|08:00|L|24h asked through the gateway, Ember 1.0 (not armed: a pair of days of its own)|$PAR --model muse-ember-1.0 --lifetime 24h --pi-thinking none"
  "L24-wonder|08:00|L|24h asked through the gateway, Wonder 1.0 (not armed: a pair of days of its own)|$PAR --model muse-wonder-1.0 --lifetime 24h --pi-thinking none"
)

muse_pinned() {   # the pinned Muse Code folder holds the launcher and the one binary of MUSE_VERSION
  [ -x "$MUSEPATH/muse" ] && [ -x "$MUSEPATH/muse-bin-$MUSE_VERSION" ] \
    && [ "$(cat "$MUSEPATH/.muse-version" 2>/dev/null)" = "$MUSE_VERSION" ]
}

versions() {   # mode: dry prints, go writes $OUT/versions.json; reads local files and runs `--version`, sends nothing
  local mode=$1 muse pmx pmxsum pp ck
  if muse_pinned; then
    local t; t=$(mktemp -d "${TMPDIR:-/tmp}/muse-version.XXXXXX")
    muse=$(env -i PATH="$MUSEPATH:/usr/bin:/bin" HOME="$t" TMPDIR="$t" XDG_CONFIG_HOME="$t/config" XDG_DATA_HOME="$t/data" \
           XDG_STATE_HOME="$t/state" XDG_CACHE_HOME="$t/cache" MUSE_NO_AUTO_UPDATE=1 \
           /usr/bin/sandbox-exec -p "(version 1)(allow default)(deny file-write* (subpath \"$HOME\"))" \
           "$MUSEPATH/muse" --version 2>/dev/null | head -1)
    rm -rf "${t:?}"
  else muse="not pinned: $MUSEPATH is missing or not $MUSE_VERSION"; fi
  pmx=$("$PMX" -version 2>&1 | sed -n 's/.*Provimux Version: \([^ ]*\).*Commit: \([0-9a-f]*\).*/\1 (\2)/p' | head -1)
  pmxsum=$(shasum -a 256 "$PMX" 2>/dev/null | cut -d' ' -f1)
  pp=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['version'])" "$(pinned pi-provimux)/package.json" 2>/dev/null)
  ck=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['version'])" "$(pinned pi-cache-keeper)/package.json" 2>/dev/null)
  local json
  json=$(python3 -c 'import json,sys; print(json.dumps(dict(zip(["muse_code","provimux","provimux_sha256","pi_provimux","pi_cache_keeper"], sys.argv[1:])), indent=1))' \
         "${muse:-unknown}" "${pmx:-unknown}" "${pmxsum:-unknown}" "${pp:-unknown}" "${ck:-unknown}")
  if [ "$mode" = dry ]; then echo "$json"
  else mkdir -p "$OUT" && echo "$json" > "$OUT/versions.json" && echo "written: $OUT/versions.json"; fi
}

muse_key() {   # the measuring key, read by the hand-off (its checks: one private file, the subscription active)
  python3 -c 'import sys; sys.path.insert(0, "harness"); import handoff as H; print(H.read_login("meta-subscription", sys.argv[1]).access)' "$G"
}

run_entry() {   # mode (dry or go), the entry
  local mode=$1 id at group what cmd
  IFS='|' read -r id at group what cmd <<< "$2"
  echo "== $id  $at  [$group]  $what"
  if [ "$mode" = go ] && [ "$cmd" != VERSIONS ] && ! muse_pinned; then
    echo "$id: $MUSEPATH does not hold Muse Code $MUSE_VERSION: refused"; return 2
  fi
  case "$cmd" in
    VERSIONS) versions "$mode" ;;
    *harness/parity.py*)
             local why=(); while IFS= read -r w; do why+=("$w"); done < <(refwhy "$cmd")
             if [ "$mode" = dry ]; then PATH="$MUSEPATH:$PATH" $cmd ${why[@]+"${why[@]}"} --dry-run --at "$at" 2>&1 \
                                         | grep -E "arms:|reference:|thinking level|ages:|requests|scratch gateway|credential|gateway rules|^  at |overnight|--go|refused|REFUSED"
             else PATH="$MUSEPATH:$PATH" $cmd ${why[@]+"${why[@]}"} --go; fi ;;
    *harness/probe.py*)
             if [ "$mode" = dry ]; then
               [ -d "$G/muse-code/meta-login" ] || echo "  credential: <client-home>/muse-code/meta-login is not there yet (plan/muse-login.md): --go would be refused"
               PATH="$MUSEPATH:$PATH" $cmd --dry-run --at "$at" 2>&1 | grep -E "samples|planned to end"
             else
               local key; key=$(muse_key) || { echo "$id: no measuring Muse key: refused"; return 2; }
               PATH="$MUSEPATH:$PATH" META_API_KEY="$key" $cmd
             fi ;;
  esac
}

case "${1:-}" in
  list) for e in "${ENTRIES[@]}"; do IFS='|' read -r id at group what _ <<< "$e"; echo "$at  $group  $id  $what"; done | sort ;;
  dry)  for e in "${ENTRIES[@]}"; do run_entry dry "$e"; done ;;
  go)   e=$(printf '%s\n' "${ENTRIES[@]}" | grep "^${2:?an entry id}|") || { echo "no entry $2"; exit 2; }
        run_entry go "$e" ;;
  *)    echo "usage: $0 list | dry | go <id>"; exit 2 ;;
esac
