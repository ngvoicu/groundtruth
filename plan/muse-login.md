# The measuring setup's own Muse login (the owner's one step)

One login, apart from your daily Muse Code, that gives the measuring setup its own Muse Code key. It takes about two
minutes and a browser tab. It leaves one file, `meta-<your e-mail>-<hash>.json` (mode 600), in `<client-home>/muse-code/meta-login`
(`<client-home>` is `~/groundtruth-clients`), and nothing anywhere else.

**Why not `muse login`.** On macOS Muse Code 1.4.25 saves its login in the Keychain first and in a file only when the
Keychain refuses. Under the measuring setup's separate home folder that is the "Keychain Not Found / Reset To
Defaults" dialog Claude Code caused on 29 November. So the login is made by the released Provimux instead
(`-meta-login`, the same Meta device login Muse Code makes, with Muse Code's own client id). It mints the Muse Code key
your subscription applies to and writes it to a file. Muse Code then gets that key as `META_API_KEY`, the credential
Muse Code uses first.

**What it does not touch.** Your Muse Code (`~/.config/muse`, the Keychain) is not run or read. Your running gateway
and its configuration are not used: the command is a separate copy of Provimux 8.1.8-pmx.3 with a three-line
configuration of its own, it opens no port, and macOS's sandbox refuses it any write under your home folder outside
`<client-home>/muse-code`.

## Before: one look (optional, 10 seconds)

Open dev.meta.ai, then **API keys**, and note the keys listed. This shows afterwards whether the login made a key of its
own.

## The commands

Paste these into Terminal:

```bash
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
L="$G/muse-code/meta-login"; W="$G/muse-code/login-run"
mkdir -p "$L" "$W/home" "$W/tmp" && chmod 700 "$G/muse-code" "$L" "$W"
printf 'config-version: 8\noauth:\n  auth-dir: "%s"\n' "$L" > "$W/config.yaml"
env -i PATH=/usr/bin:/bin HOME="$W/home" TMPDIR="$W/tmp" WRITABLE_PATH="$W" \
  /usr/bin/sandbox-exec -p "(version 1)(allow default)(deny file-write* (subpath \"$HOME\"))(allow file-write* (subpath \"$G/muse-code\"))" \
  "$G/bin/provimux-v8.1.8-pmx.3" -config "$W/config.yaml" -meta-login -no-browser
```

**What you will see:**

```
Starting Meta (Muse) authentication...

To authenticate, please visit:
https://auth.meta.com/...

Then enter this code: ABCD-EFGH
Waiting for authorization...
```

Open the link in your browser, where you are signed in to Meta. Check that the code matches, then approve. The
Terminal then says `Meta authentication successful`, `Authentication saved to …/muse-code/meta-login/meta-….json` and
`Authenticated as <your e-mail>`. The link expires after about 15 minutes. If it expires, run the last command again.

## The check (prints no key)

```bash
chmod 600 "$L"/meta-*.json
python3 - "$L" <<'PY'
import glob, json, os, sys
fs = glob.glob(os.path.join(sys.argv[1], "meta-*.json"))
print("login files:", len(fs))
for f in fs:
    d = json.load(open(f))
    k = str(d.get("api_key") or "")
    print("mode", oct(os.stat(f).st_mode & 0o777), "| minted key:", "yes" if k and not k.startswith("dca:") else "NO",
          "| subscription active:", d.get("is_subs_active"))
PY
```

Expected: `login files: 1`, then `mode 0o600 | minted key: yes | subscription active: True`. If the subscription is
not active on the key, the measuring runs refuse to start, so that nothing is billed pay-as-you-go. Then tell the chief.

Then, from the groundtruth checkout: `plan/day-2026-12-03-muse.sh dry` should say `credential: ... present` and
send nothing.

## After: two looks

1. **dev.meta.ai → API keys.** If a new key is listed, it is the measuring setup's own key. If the list did not change,
   Meta handed the same Muse Code key to both logins. Say which: it decides how to revoke (below).
2. **Your daily Muse Code**, used as usual. If it asks you to log in again, or says your login is no longer saved, the
   new login replaced your daily key. Run `muse login` as usual and tell the chief: the measuring login and your daily
   one cannot then be held at the same time.

## How to revoke it

- **The file** (the measuring setup then stops at once; every window refuses to start):
  `rm -rf "$G/muse-code/meta-login" "$G/muse-code/login-run"` (with `G` as in the commands above). Each measuring window
  removes its own copy of the credential when it ends.
- **At Meta.** If the login made a key of its own (look 1 above), delete that key under dev.meta.ai → API keys.
  Otherwise do not: it is your daily Muse Code key too. Instead, close the device session: Accounts Center → Password
  and security → Where you're logged in → the Muse Code session of the login's date and time → Log out.
