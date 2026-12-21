#!/usr/bin/env python3
"""Check a results folder for credentials before it is committed. Exits 1 when anything is found.

    python3 harness/scan_secrets.py results/<run folder> && git add results/<run folder>

It collects every secret-looking value this machine uses for the measurements (the client's key file, the
management key file, the login files and key and token fields of the CLIProxyAPI config, each when its variable
names it, and the value of CACHE_PROBE_KEY when it is set: a contributor's own key) and looks for them in the folder, plus the usual token
shapes, any e-mail address but office@providers.dev, home folder paths, pi session files
(a session file stores pi's whole system prompt, with the names and paths of the owner's skills; they stay local), and
an own client's state folder and session files (Claude Code, Codex CLI, Devin CLI, Muse Code: harness/clients.py; a
state folder holds the client's login, every one of its sessions and its settings). Values are never printed: a
finding names the file and the field the value came from, so it can be judged.

Model names are not secrets: model lists and the names in a login's `model_aliases` are skipped, because a run that
measured `devin/some-model` necessarily contains that name.

A value known only to a child process (META_API_KEY, the campaign's OpenRouter key: read from the Keychain straight
into the one process that needs it) cannot be read back at commit time. harness/probe.py and harness/night.py leave
its fingerprint instead (SHA-256, length and first six characters) in SCAN_FINGERPRINTS (when unset they write
~/.groundtruth/fingerprints.json, never in the repository), and the scan looks for them when SCAN_FINGERPRINTS names
that file. The state folder's path
(GROUNDTRUTH_CLIENT_HOME, and any path ending in a state folder's name) is searched for as a home path is. With
GROUNDTRUTH_CLIENT_HOME set, the owner's Claude Code token (<client-home>/claude-code/oauth-token) is searched for too,
in both modes; any `sk-...` shape is found whatever its source.

    python3 harness/scan_secrets.py --git <repository>    # every file a commit could take: staged, changed, untracked

    python3 harness/scan_secrets.py --own-clients --git .                    # the own-client night: no proxy file read
    python3 harness/scan_secrets.py --own-clients results/own-clients-<date> # its results with their console logs

    python3 harness/scan_secrets.py --credentials <file> [--credentials <file>…] <folder>   # a working-day run

--credentials takes its secrets from the named files only (the run's own credential files: <client-home>/keys.env,
or the plan's login), and reads no other source: no proxy file, no pi file, no environment variable, no fingerprint.
A file of NAME=value lines gives its values, a JSON file every string in it, any other file its whole content.

The scan opens no file under the home folder, and no gateway file, unless a variable names it. These have no default: unset or empty, the
source is not read (a named file that does not exist is skipped), and every other check still runs:
  SCAN_CLIENT_KEYS   the gateway's client keys (JSON)
  SCAN_KEYS_FILE     the management key file (NAME=value lines)
  SCAN_LOGINS        a glob of the gateway's login files (JSON)
  SCAN_CONFIG        the gateway's config (its key, token, secret and password fields)
  SCAN_FINGERPRINTS  the fingerprints of child-only values
The owner restores his full protection with (README, CONTRIBUTING):
  export SCAN_CLIENT_KEYS=~/.pi/agent/cliproxyapi.json
  export SCAN_KEYS_FILE=~/.cli-proxy-api/keys.txt
  export SCAN_LOGINS='~/.cli-proxy-api/*.json'
  export SCAN_CONFIG=/opt/homebrew/etc/cliproxyapi.conf
  export SCAN_FINGERPRINTS=~/.groundtruth/fingerprints.json

--own-clients reads no proxy or pi file (the night uses neither): its sources are the key variables of the shell and
the fingerprints the night left (Muse Code's key, from the Keychain item `groundtruth META_API_KEY`), and in a
folder it scans every console log under `logs`, ignored by git or not.

A `logs` folder is mostly local (a run's console output, never committed), but a campaign may force-add its usage
logs. So in a `logs` folder the files git tracks are scanned (staged ones included) and the others skipped; in a
folder that is not in a git work tree (the tree the pre-commit hook and CI export from the index, where every file is
about to be published) every file of it is scanned.
"""
import glob
import json
import os
import re
import subprocess
import sys

HOME = os.path.expanduser("~")


def named(var):
    """The path a variable names (a leading ~ expanded), or None when it is unset or empty: no default."""
    return os.path.expanduser(os.environ.get(var) or "") or None


# No default: only a file named explicitly is read (never a path under the home folder unless named).
OPT_IN = ("SCAN_CLIENT_KEYS", "SCAN_KEYS_FILE", "SCAN_LOGINS", "SCAN_CONFIG", "SCAN_FINGERPRINTS")
CLIENT_KEYS = named("SCAN_CLIENT_KEYS")
KEYS_FILE = named("SCAN_KEYS_FILE")
CONFIG = named("SCAN_CONFIG")
LOGINS = named("SCAN_LOGINS")
FINGERPRINTS = named("SCAN_FINGERPRINTS")
# Where harness/probe.py leaves a child-only value's fingerprint (remember): SCAN_FINGERPRINTS, or this file. The scan
# itself reads it only when SCAN_FINGERPRINTS names it.
REMEMBER_AT = FINGERPRINTS or HOME + "/.groundtruth/fingerprints.json"
# Anchored on the left, so "sk-" or "eyJ" in the middle of a long base64 blob (encrypted reasoning in session
# files) doesn't count.
TOKEN_SHAPES = re.compile(
    r"(?<![A-Za-z0-9_+/=-])("
    r"sk-[A-Za-z0-9_-]{20,}"
    r"|Bearer [A-Za-z0-9._-]{20,}"
    r"|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"
    r"|gt-[0-9a-f]{16,}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|ghp_[A-Za-z0-9]{36}"
    r"|AKIA[0-9A-Z]{16}"
    r")"
)
HOME_PATH = re.compile(r"(?<![A-Za-z0-9_}-])/(Users|home)/[A-Za-z0-9._-]+(?=/|[\"' \t\r\n):,;]|$)")  # a personal folder path names the account and the folder layout
# Live gateway account markers, raw provider object/item/org IDs, a client's session IDs (harness/workday_arms.py
# publishes the IDs of both kinds as their sha12 tags), and quota/rate-limit header/meter values.
# Checked everywhere outside the repository's own synthetic test suites and fixtures (test/, e2e/).
ACCOUNT_MARKER = re.compile(r"(?<![A-Za-z0-9._-])[as]\.[a-z2-7]{20}(?![A-Za-z0-9._-])")
PROVIDER_ID = re.compile(
    r"(?<![A-Za-z0-9_-])(?:"
    r"(?:resp|msg|req|wrksp|acct)_[A-Za-z0-9_-]{8,}"
    r"|(?:at|call|ctc|fc|rs)_[0-9a-f]{20,}"  # a Responses item's: hex only, words start the same way (at_least_...)
    r"|(?:chatcmpl|org)-[A-Za-z0-9_-]{8,}"
    r"|user_[A-Za-z0-9]{16,}"
    r")"
    r'|\\?"user_id\\?"\s*:\s*\\?"(?!\(redacted\)\\?"|user_\(redacted\)\\?")[^"\\]+\\?"'
)
SESSION_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}(?![0-9a-f])", re.I)  # a UUID
# Published with their session IDs before the scan knew them: these files only, at these places only.
PUBLISHED_WITH_SESSION_IDS = tuple("/results/" + f for f in (
    "harness-2026-11-07/H1.jsonl", "harness-2026-11-07/H3.jsonl", "harness-2026-11-07/H5.jsonl",
    "workday/2026-12-01-openai-api-gpt-6.2-astra/K/cache-keeper.jsonl",
    "workday/2026-12-01-openai-api-gpt-6.2-astra/KP/cache-keeper.jsonl",
    "workday/2026-12-01-openai-api-gpt-6.2-astra/N/cached-compaction.jsonl"))
QUOTA_HEADER_VALUE = re.compile(
    r'"(?:x-codex-[^"]*(?:used-percent|reset-after-seconds|reset-at|window-minutes)'
    r'|anthropic-ratelimit-[^"]*)"\s*:\s*"?[0-9]'
    r'|"(?:reading_first|reading_last|reading_fresh|projected_reading|projected_week_points)"\s*:\s*[0-9]',
    re.I,
)
SYNTHETIC_TEST_DIRS = frozenset({"test", "e2e"})
# Any e-mail address, except the project's own public one.
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PUBLIC_EMAILS = {"office@providers.dev"}
# A contributor's own key, read from the environment variable the probe reads it from (never printed).
KEY_ENVS = ("CACHE_PROBE_KEY", "META_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")
# An own client's state folder (<client-home>/<client id>, harness/clients.py) or the probe's temporary folders.
STATE_FOLDERS = {"claude-code", "codex-cli", "devin-cli", "muse-code", "antigravity-cli", "pi-provimux"}
STATE_PATH = re.compile(r"(?:/[^\s\"'/]+)+/(?:" + "|".join(sorted(STATE_FOLDERS)) + r")(?=[/\s\"']|$)")
SESSION_DB = re.compile(r"\.(?:db|sqlite|sqlite3|db-wal|db-shm|sqlite-wal|sqlite-shm)$", re.I)
# A client's own files: its login and its session records.
# The names are refused wherever the file lies (a copy outside a state folder too), in the staged tree and in the
# working tree alike.
CLIENT_FILES = {".claude.json": "Claude Code's settings file",
                ".credentials.json": "a client's login file (Claude Code)",
                "oauth-token": "Claude Code's token file (claude setup-token)",
                "auth.json": "a client's login file (Codex CLI, Muse Code)",
                "credentials.toml": "a client's login file (Devin CLI)",
                "history.jsonl": "a client's history", "session_index.jsonl": "a client's session index (Codex CLI)",
                "fingerprints.json": "the fingerprints of child-only values"}
CLIENT_FILE_SHAPES = [
    (re.compile(r"^rollout-.*\.jsonl$"), "a Codex CLI session file"),
    (re.compile(r"^export-[0-9a-f]+\.json$"), "a Devin CLI export"),
    (re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.jsonl$"),
     "a session file (Claude Code, Muse Code: named by its session id)"),
    (re.compile(r"^\d{3}-(?:start|check)-[a-z]+\.txt$"), "a smoke run's raw output (kept under <client-home> only)"),
]
CLIENT_CONTENT = [
    (re.compile(r'"schema_version"\s*:\s*"ATIF'), "a session export (ATIF: the whole conversation)"),
    (re.compile(r'"parentUuid"\s*:.*"sessionId"\s*:|"sessionId"\s*:.*"parentUuid"\s*:'), "a Claude Code session file"),
    (re.compile(r'"type"\s*:\s*"session_meta"'), "a Codex CLI session file"),
]


def client_findings(path, text):
    """Why a file is an own client's state or session file, or []."""
    parts = path.split(os.sep)
    found = []
    folders = sorted(STATE_FOLDERS.intersection(parts[:-1]))
    if folders:
        found.append(f"inside a client's state folder ({folders[0]}): never committed")
    if any(p.startswith("groundtruth-") for p in parts[:-1]):
        found.append("inside a probe's temporary folder")
    name = parts[-1]
    if SESSION_DB.search(name) or text.startswith("SQLite format 3"):
        found.append("a session database")
    if any(EMAIL.search(p) for p in parts):
        found.append("an e-mail address in its name")
    if name in CLIENT_FILES:
        found.append(CLIENT_FILES[name])
    for shape, what in CLIENT_FILE_SHAPES:
        if shape.match(name):
            found.append(what)
    for shape, what in CLIENT_CONTENT:
        if shape.search(text):
            found.append(what)
    return found


def collect():
    """value -> where it was found (a file kind and a field path, never the value)."""
    secrets = {}
    where = [""]

    def add(value, path=""):
        if isinstance(value, str) and len(value) >= 16 and " " not in value and not value.startswith(("http", "/", "~")) \
                and not value.endswith(".json") and not re.fullmatch(r"[\w.+-]+@[\w.-]+", value) \
                and not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.+Z-]+", value):
            secrets.setdefault(value, where[0] + path)

    def walk(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{path}.{key}")
        elif isinstance(node, list):
            for value in node:
                walk(value, path + "[]")
        elif not re.search(r"model_aliases\[\]\.(name|alias)$|excluded_models\[\]$|(^|\.)models?(\[\])?(\.(id|name|alias|slug))?$|model_ids\[\]$", path):
            add(node, path)

    text = read_named("SCAN_CLIENT_KEYS", CLIENT_KEYS)
    if text is not None:
        where[0] = "client key file"
        walk(json.loads(text))
    text = read_named("SCAN_KEYS_FILE", KEYS_FILE)
    if text is not None:
        where[0] = "management key file"
        for line in text.splitlines():
            if "=" in line:
                add(line.split("=", 1)[1].strip(), " " + line.split("=", 1)[0].strip())
    text = read_named("SCAN_CONFIG", CONFIG)
    if text is not None:
        # key, token, secret and password fields, without needing a YAML parser
        where[0] = "config"
        for m in re.finditer(r"^\s*-?\s*([\w-]*(?:key|token|secret|password)[\w-]*):\s*[\"']?([^\"'\s#]+)", text, re.I | re.M):
            add(m.group(2), " " + m.group(1))
    for name in KEY_ENVS:
        where[0] = f"environment variable {name}"
        add(os.environ.get(name))
    for path in glob.glob(LOGINS) if LOGINS else ():
        text = read_named("SCAN_LOGINS", path)
        if text is None:
            continue
        try:
            where[0] = "login file (" + os.path.basename(path).split("-")[0] + ")"
            walk(json.loads(text))
        except ValueError:
            pass
    if not _client_home_opt_out():
        client_home_tokens(secrets)
    return secrets


def _is_disabled_path(val):
    v = (val or "").strip()
    return v == "/nonexistent" or v.startswith("/nonexistent/")


def _client_home_opt_out():
    """True when the caller disabled SCAN_* file reads with /nonexistent sentinels."""
    return _is_disabled_path(os.environ.get("SCAN_CLIENT_HOME")) or all(
        _is_disabled_path(os.environ.get(v)) for v in OPT_IN
    )


def read_named(var, path):
    """The text of the file a variable names (a pipe or /dev/stdin too), or None when the variable is unset or nothing is
    there. Any other error stops the scan, naming the variable, never the content."""
    if not path:
        return None
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError:
        sys.exit(f"{var} names a file that cannot be read")


def client_home_tokens(secrets):
    """The owner's Claude Code token (`claude setup-token`) in <client-home>/claude-code/oauth-token, when
    GROUNDTRUTH_CLIENT_HOME is set and the file is there: searched for, never printed."""
    home = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    if not home or _is_disabled_path(home):
        return
    try:
        with open(os.path.join(home, "claude-code", "oauth-token")) if home else open(os.devnull) as f:
            value = f.read().strip()
    except OSError:
        value = ""
    if len(value) >= 16 and " " not in value:
        secrets.setdefault(value, "Claude Code's token file (<client-home>/claude-code/oauth-token)")
    # The measuring setup's Muse login (plan/muse-login.md): its minted key, access and device tokens, searched for
    for path in glob.glob(os.path.join(home, "muse-code", "meta-login", "meta-*.json")) if home else ():
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        for k in ("api_key", "access_token", "dca_token"):
            v = d.get(k) if isinstance(d, dict) else None
            if isinstance(v, str) and len(v) >= 16 and " " not in v:
                secrets.setdefault(v, f"the measuring Muse login file (<client-home>/muse-code/meta-login), {k}")


def fingerprint(value):
    import hashlib
    return {"sha256": hashlib.sha256(value.encode()).hexdigest(), "len": len(value), "prefix": value[:6]}


def remember(value, what, path=None):
    """Leave the fingerprint of a value only a child process knows, for the scan at commit time (never the value)."""
    path = path or REMEMBER_AT
    if not value or len(value) < 12:
        return
    try:
        with open(path) as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = []
    fp = {**fingerprint(value), "what": what}
    if all(k["sha256"] != fp["sha256"] for k in known):
        known.append(fp)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(known, f)
        os.chmod(path, 0o600)


def fingerprints():
    text = read_named("SCAN_FINGERPRINTS", FINGERPRINTS)
    try:
        return [k for k in json.loads(text) if len(k.get("prefix", "")) == 6 and k.get("len", 0) >= 12] if text else []
    except ValueError:
        return []


def fingerprint_hits(text, known):
    import hashlib
    hits = []
    for k in known:
        i = text.find(k["prefix"])
        while i != -1:
            if hashlib.sha256(text[i:i + k["len"]].encode()).hexdigest() == k["sha256"]:
                hits.append(k.get("what", "a child-only value"))
                break
            i = text.find(k["prefix"], i + 1)
    return hits


def git_files(repo):
    """Every file a commit could take: tracked (staged or changed) and untracked, not ignored."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(["git", "-C", repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                         capture_output=True, text=True, env=env)
    if out.returncode:
        sys.exit(f"{repo}: git ls-files failed: {out.stderr.strip()}")
    for p in sorted(set(out.stdout.split("\0")) - {""}):
        path = os.path.join(repo, p)
        if os.path.islink(path) or os.path.isfile(path):  # a link is yielded unread: main() checks where it points
            yield path


def tracked(folder):
    """The files under `folder` that git tracks (relative paths), or None when `folder` is in no git work tree."""
    # Without the GIT_* variables a hook runs with (GIT_DIR, GIT_INDEX_FILE…): they would answer for the repository
    # being committed to, not for the folder (the hook scans an exported tree outside it).
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        return subprocess.run(["git", "-C", folder, *args], capture_output=True, text=True, env=env)
    if git("rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        return None
    out = git("ls-files", "-z", "--", ".")
    if out.returncode:
        sys.exit(f"{folder}: git ls-files failed: {out.stderr.strip()}")
    return {os.path.normpath(p) for p in out.stdout.split("\0") if p}


def files_in(target, all_logs=False):
    """Every file to scan under `target`: `logs` folders only for what git tracks (or all of it outside git, or with
    `all_logs`: the own-client night's console logs, which stay local)."""
    if os.path.isfile(target):
        # a single file is scanned too (os.walk yields nothing for one, which would pass it unread)
        yield target
        return
    for root, dirs, names in os.walk(target):
        # A linked folder is never walked (os.walk does not follow one): it is yielded, and main() reports a link to
        # outside the scanned folder. A `logs` link too: walking it would follow it.
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for d in links:
            yield os.path.join(root, d)
        logs = [d for d in dirs if d == "logs" and d not in links]
        # A work-* folder is ignored by git, but in a tree exported from the index everything is about to be published.
        dirs[:] = [d for d in dirs if d not in ("logs", ".git", "node_modules")]
        for name in names:
            yield os.path.join(root, name)
        for d in logs:
            folder = os.path.join(root, d)
            keep = None if all_logs else tracked(folder)
            for sub, subdirs, subnames in os.walk(folder):
                subdirs[:] = [s for s in subdirs if s not in (".git", "node_modules")]
                for name in subnames:
                    path = os.path.join(sub, name)
                    if keep is None or os.path.normpath(os.path.relpath(path, folder)) in keep:
                        yield path


def collect_own():
    """The own-client night's sources: only the key variables of this shell (KEY_ENVS). The proxy's and pi's files
    (SCAN_CLIENT_KEYS, SCAN_KEYS_FILE, SCAN_CONFIG, SCAN_LOGINS) are never opened: the night uses neither. Muse Code's
    key, read from the Keychain item `groundtruth META_API_KEY` at the night's go, is found by the fingerprint the
    night left (SCAN_FINGERPRINTS)."""
    secrets = {}
    for name in KEY_ENVS:
        value = os.environ.get(name)
        if isinstance(value, str) and len(value) >= 16 and " " not in value:
            secrets.setdefault(value, f"environment variable {name}")
    # The weekly night's API keys (harness/weekly.py): `NAME=value` lines in $G/keys.env, never printed.
    home = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    try:
        with open(os.path.join(home, "keys.env")) if home else open(os.devnull) as f:
            for line in f:
                name, _, value = line.strip().partition("=")
                value = value.strip().strip('"')
                if len(value) >= 16 and " " not in value:
                    secrets.setdefault(value, f"the night's keys file, {name}")
    except OSError:
        pass
    if not _is_disabled_path(os.environ.get("SCAN_CLIENT_HOME")):
        client_home_tokens(secrets)
    return secrets


def collect_files(paths):
    """A run's sources: only the credential files named (--credentials). NAME=value lines give their values, a JSON
    file every string in it, any other file its whole content. A file that is missing gives nothing."""
    secrets = {}

    def add(value, origin):
        if isinstance(value, str):
            value = value.strip().strip('"')
            if len(value) >= 16 and " " not in value:
                secrets.setdefault(value, origin)

    def walk(node, origin):
        if isinstance(node, dict):
            for v in node.values():
                walk(v, origin)
        elif isinstance(node, list):
            for v in node:
                walk(v, origin)
        else:
            add(node, origin)

    for path in paths:
        origin = f"the run's credential file {os.path.basename(path)}"
        try:
            with open(path, errors="ignore") as f:
                text = f.read()
        except OSError:
            continue
        try:
            walk(json.loads(text), origin)
            continue
        except ValueError:
            pass
        lines = [x for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")]
        if lines and all("=" in x for x in lines):
            for x in lines:
                name, _, value = x.partition("=")
                add(value, f"{origin}, {name.strip()}")
        else:
            add(text, origin)
    return secrets


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    own = sys.argv[1] == "--own-clients"
    if own:
        del sys.argv[1]
        if len(sys.argv) < 2:
            sys.exit(__doc__)
    creds = []
    while len(sys.argv) > 2 and sys.argv[1] == "--credentials":
        creds.append(sys.argv[2])
        del sys.argv[1:3]
    if creds and own:
        sys.exit("--credentials and --own-clients do not go together")
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    secrets = collect_files(creds) if creds else collect_own() if own else collect()
    known = [] if creds else fingerprints()
    client_home = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    paths = {p for p in (client_home, client_home and os.path.realpath(client_home))
             if p and len(p) > 4 and not _is_disabled_path(p)}
    hits = files = 0
    args = sys.argv[1:]
    if args[0] == "--git":
        targets = [(args[1], list(git_files(args[1])))]
    else:
        for target in args:
            if not os.path.exists(target):
                sys.exit(f"{target}: no such file or folder")
        targets = [(t, None) for t in args]
    for target, listed in targets:
        # The folder (or, with --git, the repository) a link may point into; a link out of it is not followed.
        base = os.path.realpath(target)
        is_repo_root = os.path.isfile(os.path.join(base, "harness", "scan_secrets.py"))
        for path in (listed if listed is not None else files_in(target, all_logs=own)):
            # Every candidate's full real path (every link on it followed, a parent folder's too) must be inside the
            # scanned root, or it is not opened: a link to a home credential file would be read as result content. A
            # results folder should hold no such link, so it is a finding. With --git too: git stores a link as its
            # target path, never the target's content.
            real = os.path.realpath(path)
            if real != base and not real.startswith(base.rstrip(os.sep) + os.sep):
                files += 1
                hits += 1
                print(f"{path}: a link to outside the scanned folder (not followed)")
                continue
            if os.path.isdir(path) or not os.path.exists(path):
                continue  # a linked folder inside the scanned one (its files are scanned where they are), or a dangling link
            files += 1
            text = open(path, errors="ignore").read()
            found = []
            origins = sorted({origin for value, origin in secrets.items() if value in text})
            if origins:
                found.append("a value from " + "; ".join(origins[:4]))
            if TOKEN_SHAPES.search(text):
                found.append("something shaped like a token")
            if any(m.group(0).lower() not in PUBLIC_EMAILS for m in EMAIL.finditer(text)):
                found.append("an e-mail address")
            if HOME_PATH.search(text):
                found.append("a home folder path")
            if any(p in text for p in paths) or STATE_PATH.search(text):
                found.append("a state folder's path")
            for what in fingerprint_hits(text, known):
                found.append(f"the value of {what} (a child-only value, by its fingerprint)")
            if "pi-sessions" in path.split(os.sep):
                found.append("a pi session file (holds the whole system prompt: skill names, folder paths)")
            rel = os.path.relpath(path, target) if os.path.isdir(target) else os.path.basename(path)
            in_synthetic = is_repo_root and rel.split(os.sep, 1)[0] in SYNTHETIC_TEST_DIRS
            if not in_synthetic:
                if ACCOUNT_MARKER.search(text):
                    found.append("a raw gateway account marker")
                if PROVIDER_ID.search(text):
                    found.append("a raw provider identifier")
                # an own-client night's console logs name its sessions and stay local (files_in, `all_logs`)
                console_log = own and listed is None and "logs" in rel.split(os.sep)
                if SESSION_ID.search(text) and not console_log and not real.endswith(PUBLISHED_WITH_SESSION_IDS):
                    found.append("a client's session id")
                if QUOTA_HEADER_VALUE.search(text):
                    found.append("a quota or rate-limit header value")
            found += client_findings(rel, text)
            if found:
                hits += 1
                print(f"{path}: {', '.join(found)}")
    if not files:
        sys.exit("nothing was scanned")
    unset = [] if creds else [v for v in OPT_IN if not os.environ.get(v) and not (own and v != "SCAN_FINGERPRINTS")]
    if unset:
        print("not read (no variable names them): " + ", ".join(unset), file=sys.stderr)
    print(f"{files} files scanned against {len(secrets)} credentials: {'CLEAN' if not hits else str(hits) + ' file(s) with findings'}")
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
