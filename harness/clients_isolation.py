"""The isolation of an own client (docs/own-clients.md, section 5): the folders it may be given and those it never is, its
login's token file and status, and what is redacted from its output. harness/clients.py starts the clients, makes their
throwaway HOME and holds the sandbox they run under."""
import json
import os
import re
import subprocess
import unicodedata


# Claude Code's token file in its state folder: the owner's `claude setup-token` token, alone (Claude.home_vars).
TOKEN_FILE = "oauth-token"
TOKEN_PREFIX = "sk-ant-oat"   # a Claude subscription's OAuth token; an API key is sk-ant-api


def read_token(state):
    """The token of <state>/oauth-token, or None when there is no such file. SystemExit, without the token, when the
    file is a link, not a regular file, not mode 600, empty, or not shaped like a subscription token. Never printed."""
    path = os.path.join(state, TOKEN_FILE)
    if not os.path.lexists(path):
        return None
    where = f"<client-home>/{os.path.basename(os.path.normpath(state))}/{TOKEN_FILE}"
    if os.path.islink(path) or not os.path.isfile(path):
        raise SystemExit(f"refused: {where} is a link or not a regular file")
    mode = os.stat(path).st_mode & 0o777
    if mode != 0o600:
        raise SystemExit(f"refused: the login file {where} has mode {mode:o}, not 600 (chmod 600 it; it is a secret)")
    with open(path) as f:
        token = f.read().strip()
    if not token:
        raise SystemExit(f"refused: {where} is empty")
    if not token.startswith(TOKEN_PREFIX) or any(c.isspace() for c in token):
        raise SystemExit(f"refused: {where} does not hold one Claude subscription token (one `{TOKEN_PREFIX}...` "
                         "line from `claude setup-token`, nothing else)")
    return token


# What a client's process gets of the caller's environment; everything else (API keys, base URLs, proxy settings,
# cache switches) never reaches it. A client adds the variables of its state folder and what the run sets. HOME is
# never the caller's: every client process gets a throwaway one (throwaway_home), so a client that ignores its state
# folder's variable writes under it, never under the owner's home folder. TMPDIR is never the caller's either: every
# client gets its own under <client-home> (throwaway_tmp), so no setting of the shell widens what it may write.
ALLOW = ("PATH", "USER", "LANG", "TERM")


def throwaway_home(state):
    """The HOME of every process of a client: <client-home>/home/<the state folder's name>, beside the state folder,
    the same for the owner's login and for every run of the night. On macOS the default keychain is found through
    HOME too, so under it there is none: a client that stores into the default keychain from there makes macOS ask
    to reset the owner's login keychain ("Keychain Not Found", 2026-11-29). Claude Code does exactly that (it always
    tries the Keychain first), so it is never started on macOS without the Keychain barrier (confine, no_keychain)."""
    return os.path.join(os.path.dirname(state.rstrip(os.sep)), "home", os.path.basename(state.rstrip(os.sep)))


def throwaway_tmp(state):
    """The TMPDIR of every process of a client: <client-home>/tmp/<the state folder's name> (mode 700)."""
    return os.path.join(os.path.dirname(state.rstrip(os.sep)), "tmp", os.path.basename(state.rstrip(os.sep)))


# Every client's everyday folders (pi's ~/.pi too): no state folder lies in any of them, whichever client it is for.
EVERYDAY = ("~/.claude", "~/.claude.json", "~/.codex", "~/.devin", "~/.muse", "~/.pi", "~/.config", "~/.local/share",
            "~/.local/state", "~/.cache", "~/Library/Application Support", "~/Library/Keychains")


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def in_git_checkout(path):
    """The work tree that holds `path` (a folder with .git above it), or None."""
    p = os.path.realpath(path)
    while True:
        if os.path.exists(os.path.join(p, ".git")):
            return p
        parent = os.path.dirname(p)
        if parent == p:
            return None
        p = parent


def links_out(folder, allowed=None):
    """Symbolic links under `folder`, at any depth, whose target leaves it (or does not resolve). `allowed(rel, target)`
    names the links a client itself makes there (Codex's helpers): those, and only those, are left out."""
    real, out = os.path.realpath(folder), []
    for d, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            p = os.path.join(d, name)
            if os.path.islink(p) and not inside(os.path.realpath(p), real):
                rel = os.path.relpath(p, folder)
                if allowed and allowed(rel, os.path.realpath(p)):
                    continue
                out.append(rel)
    return sorted(out)


# Folders a sync service copies off the machine: no state folder, throwaway home or captured output lies in one.
CLOUD_SYNC = ("~/Library/Mobile Documents", "~/Library/CloudStorage", "~/Dropbox", "~/Google Drive", "~/OneDrive",
              "~/iCloud Drive")
CLOUD_PART = re.compile(r"^(?:Mobile Documents|CloudStorage|Dropbox(?: \(.*\))?|Google Drive|My Drive|OneDrive(?: - .*)?"
                        r"|iCloud Drive|com~apple~CloudDocs)$", re.I)


def in_cloud_sync(path, user_home):
    """The sync folder that holds `path`, or None: iCloud Drive, ~/Library/CloudStorage (Dropbox, Google Drive, OneDrive,
    Box), and the older ~/Dropbox, ~/Google Drive, ~/OneDrive*; a path component with one of their names counts too."""
    real = os.path.realpath(path)
    for d in CLOUD_SYNC:
        if within(path, user_home + d[1:]):
            return d
    for part in real.split(os.sep) + os.path.abspath(path).split(os.sep):
        if CLOUD_PART.match(part) or part.startswith("OneDrive"):
            return part
    return None


def ancestors(path):
    """`path` made real (links resolved, as far as it exists), then each folder above it, up to the root."""
    p = os.path.realpath(path)
    while True:
        yield p
        parent = os.path.dirname(p)
        if parent == p:
            return
        p = parent


def folded(path):
    """A path as a case-insensitive, normalization-insensitive disk (APFS, HFS+) compares it."""
    return unicodedata.normalize("NFC", path).casefold()


def same_folder(a, b):
    """Whether `a` and `b` are one folder: by filesystem identity (device and inode) when both exist, else by their
    real paths compared as such a disk compares them (`.CODEX` names `.codex` there)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return folded(os.path.realpath(a)) == folded(os.path.realpath(b))


def within(path, folder):
    """Whether `path` is `folder` or lies inside it: `path` and every folder above it compared with `folder`
    (same_folder), so neither a link, nor a case or normalization spelling, nor a folder not made yet escapes."""
    return any(same_folder(p, folder) for p in ancestors(path))


def everyday_folder(path, user_home):
    """The everyday folder (EVERYDAY) that `path` is or lies in, `~` when it is the home folder itself, else None."""
    if same_folder(path, user_home):
        return "~"
    return next((d for d in EVERYDAY if within(path, user_home + d[1:])), None)


def check_folder(what, path, root, user_home):
    """A folder the run writes to, checked before anything is made in it: outside every everyday folder (compared as
    real folders, never as spellings: everyday_folder), every folder a sync service copies off the machine, the
    repository and any Git checkout."""
    real = os.path.realpath(path)
    if everyday_folder(path, user_home):
        raise SystemExit(f"{what} is an everyday folder of a client (or inside one)")
    sync = in_cloud_sync(path, user_home)
    if sync:
        raise SystemExit(f"{what} is inside a folder a sync service copies off this computer ({sync}): use a local "
                         "folder such as ~/groundtruth-clients")
    if within(path, root):
        raise SystemExit(f"{what} is inside the repository")
    checkout = in_git_checkout(real)
    if checkout:
        raise SystemExit(f"{what} is inside a Git checkout")


def check_private(what, path, mode=0o700):
    """A folder (mode 700) or a login file (mode 600) of the night: the owner's, not a link, and nobody else's to read."""
    st = os.lstat(path)
    import stat as S
    if S.S_ISLNK(st.st_mode):
        raise SystemExit(f"{what} is a link: refused")
    if st.st_uid != os.getuid():
        raise SystemExit(f"{what} belongs to another user: refused")
    if S.S_IMODE(st.st_mode) != mode:
        raise SystemExit(f"{what} has mode {S.S_IMODE(st.st_mode):o}, not {mode:o}: run `chmod {mode:o}` on it "
                         "(docs/own-clients-RUN.md, step 1)")


# A client's login file, wherever in its state folder the client keeps it: mode 600, never a link.
LOGIN_NAMES = {".credentials.json", "auth.json", "credentials.toml", "oauth-token"}


def login_files(state):
    out = []
    for d, dirs, files in os.walk(state, followlinks=False):
        out += [os.path.join(d, n) for n in files + dirs if n in LOGIN_NAMES]
    return sorted(out)


def login_ok(client, code, out, err):
    """None when the status output shows the login the route needs (a subscription, never an API key), else why not."""
    text = f"{out or ''}\n{err or ''}"
    if code:
        return f"the status command exited {code}"
    if client.harness == "claude":
        try:
            st = json.loads(out)
        except ValueError:
            return "the status output is not JSON"
        # The token of CLAUDE_CODE_OAUTH_TOKEN (read_token) shows as authMethod `oauth_token` (2.1.332's
        # `auth status`: `claude.ai` is a stored login, `api_key` a key). Anything else means another credential.
        method = str(st.get("authMethod") or "")
        if not st.get("loggedIn"):
            return "not logged in"
        if st.get("apiKeySource"):
            return "an API key is in use, not the Claude subscription's token"
        if method != "oauth_token":
            return (f"logged in with {method or 'an unknown method'}, not the subscription token of "
                    f"<client-home>/claude-code/{TOKEN_FILE}")
        if st.get("apiProvider") not in (None, "firstParty", "anthropic"):
            return f"routed through {st.get('apiProvider')}, not Anthropic"
        return None
    if client.harness == "codex":
        if re.search(r"api[ _-]?key", text, re.I):
            return "logged in with an API key, not a ChatGPT plan"
        if not re.search(r"logged in using chatgpt", text, re.I):
            return "the status does not say 'Logged in using ChatGPT'"
        return None
    if client.harness == "devin":
        # Read with every control character removed (C0, C1 and the escape sequences of both). The first line is one
        # of the accepted login lines and mentions no API, token, key, PAT or personal access; every other line is a
        # section header or a labelled line of DEVIN_SECTIONS / DEVIN_FIELDS (a label's value may be anything), and no
        # label names a key, a token, a PAT or a personal access. Nothing may be hidden in escape sequences. Anything
        # else is refused and shown to the owner as it reads once cleaned. The exit code alone is never a login.
        plain = strip_controls(text)
        lines = [line.strip() for line in plain.splitlines() if line.strip()]
        shown = json.dumps(plain.strip()[:300])
        if len(DEVIN_REFUSED.findall(CONTROLS.sub("", text))) > len(DEVIN_REFUSED.findall(plain)):
            return f"the status hides a mention of an API, a token, a key, a PAT or a personal access: {shown}"
        if lines and DEVIN_REFUSED.search(lines[0]):
            return f"the status mentions an API, a token, a key, a PAT or a personal access: {shown}"
        for line in lines[1:]:
            m = DEVIN_LABELLED.fullmatch(line)
            if m and DEVIN_SECRET_LABEL.search(m.group(1)):
                return f"the status has a label naming a key, a token, a PAT or a personal access: {shown}"
        if not lines or not DEVIN_LOGGED_IN.fullmatch(lines[0]):
            return ("the status does not begin with one of `Logged in`, `Logged in.`, `Logged in as <one word>`, "
                    f"`Logged in (via Devin|browser|web|oauth)`: {shown}")
        for line in lines[1:]:
            m = DEVIN_LABELLED.fullmatch(line)
            if not m or not ((m.group(1) in DEVIN_SECTIONS and not m.group(2))
                             or m.group(1) in DEVIN_FIELDS):
                return f"the status has a line that is not one Devin prints for a subscription login: {shown}"
        return None
    if re.search(r"api[ _-]?key", text, re.I):
        return "the status names an API key"
    return None


# The Devin CLI's status (whole lines, after strip_controls): its first line, then only these section headers (bare)
# and labelled lines, as Devin CLI 3000.14 prints them for a browser (subscription) login.
DEVIN_LOGGED_IN = re.compile(r"Logged in(?:\.| as \S+| \(via (?:Devin|browser|web|oauth)\)\.?)?")
DEVIN_SECTIONS = frozenset({"Credentials", "User", "Account", "Team settings"})
DEVIN_FIELDS = frozenset({"File", "API server", "Devin webapp", "Devin API",
                          "Name", "Email", "User ID",
                          "Tier", "Plan", "Team ID", "Team membership", "Enterprise", "Telemetry",
                          "Allowed models", "MCP servers", "Sandbox", "Fetched at"})
DEVIN_LABELLED = re.compile(r"([^:]+?)\s*:(?:\s*(.*))?")
DEVIN_REFUSED = re.compile(r"api|token|key|\bpat\b|personal\s*access", re.I)
DEVIN_SECRET_LABEL = re.compile(r"token|key|\bpat\b|personal\s*access", re.I)
# Escape sequences (7-bit: ESC [ ... final, ESC ] ... BEL/ST, ESC + one; 8-bit: CSI 0x9b, OSC 0x9d ... ST 0x9c), then
# every remaining control character but the newline: C0 (0x00-0x1f), DEL and C1 (0x80-0x9f).
ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x9b[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
                     r"|\x9d[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?|\x1b[@-Z\\-_]")
CONTROLS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def strip_controls(text):
    return CONTROLS.sub("", ESCAPES.sub("", text or ""))


# What never reaches a public file from a client's output: a value of a secret variable of the client's environment,
# a folder of the run (home, state folder, temporary folders), a token shape, an e-mail address.
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|AUTH|COOKIE|CREDENTIAL", re.I)
TOKEN_SHAPE = re.compile(r"(?<![A-Za-z0-9_+/=-])(sk-[A-Za-z0-9_-]{16,}|Bearer [A-Za-z0-9._-]{16,}|eyJ[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_.-]{16,})")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
HOME_PATH = re.compile(r"/(?:Users|home)/[^/\s\"']+")
OPAQUE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])")


class Redactor:
    def __init__(self, env=None, paths=()):
        env = env or {}
        paths = [p for p in paths if p and p != os.sep]
        self.secrets = sorted({v for k, v in env.items() if SECRET_NAME.search(k) and v and len(v) >= 8}, key=len, reverse=True)
        self.paths = sorted({os.path.realpath(p) for p in paths if p} | {p for p in paths if p}, key=len, reverse=True)

    def __call__(self, text):
        text = text or ""
        for v in self.secrets:
            text = text.replace(v, "<secret>")
        for i, p in enumerate(self.paths):
            text = text.replace(p, "<folder>")
        text = TOKEN_SHAPE.sub("<token>", text)
        text = EMAIL.sub("<e-mail>", text)
        text = HOME_PATH.sub("<home>", text)
        return OPAQUE.sub("<opaque>", text)

    def scrub(self, text):
        """The secret values (as they are, and as JSON writes them), the run's folders and any home-folder path: for a
        public record or a console log, whose other fields (session ids, model names) must stay readable."""
        text = text or ""
        for v in self.secrets:
            text = text.replace(v, "<secret>").replace(json.dumps(v)[1:-1], "<secret>")
        for p in self.paths:
            if len(p) > 1:
                text = text.replace(p, "<folder>").replace(json.dumps(p)[1:-1], "<folder>")
        return HOME_PATH.sub("<home>", text)


MODEL_TEXT = re.compile(r"[A-Za-z0-9._:/@+-]{1,100}")


def model_text(name):
    """A model id as a public record may hold it, or None (no model evidence): a reply naming anything else names no
    model."""
    return name if isinstance(name, str) and MODEL_TEXT.fullmatch(name) else None


def write_private(path, text):
    """A new file, mode 600, never through a link (O_NOFOLLOW) and never over an existing one (O_EXCL)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)


def _run(argv, env, cwd, stdin, timeout):
    p = subprocess.run(argv, cwd=cwd, env=env, stdin=stdin if stdin is not None else subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr
