"""The working-day arms' pins (docs/benchmark/working-day.md, section 3.3: released packages only): resolving each to one
exact released version with its integrity, refusing settings that load anything else, and downloading a release asset
from GitHub's hosts only. harness/workday_arms.py installs them."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import ports as PT  # noqa: E402

PI_PACKAGE = "@earendil-works/pi-coding-agent"      # Pi itself, from npm, into the run's folder
PROVIMUX_REPO = "ngvoicu/provimux"                  # Provimux's released binaries: GitHub releases, by tag
RELEASE_HOSTS = frozenset({
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
})
REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})
MAX_RELEASE_REDIRECTS = 5
# Arm C: the vendor's own client per route, and the npm package it is installed from (section 1.2). OpenRouter has
# none. On the OpenAI key the Codex CLI is attempted at every run (OpenAI refused it on 2026-11-30 and 2026-12-01).
OWN_CLIENT = {"claude-subscription": "claude", "anthropic-api": "claude", "codex-subscription": "codex",
              "openai-api": "codex"}
CLIENT_PACKAGE = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}
CLIENT_ID = {"claude": "claude-code", "codex": "codex-cli"}

EXACT = re.compile(r"^\d+\.\d+\.\d+$")
PROVIMUX_TAG = re.compile(r"^v?\d+\.\d+\.\d+(-pmx\.\d+)?$")


# --- the pins (section 3.3: released packages only) -----------------------------------------------------------------

class Pin:
    """One released thing a run installs: name, exact version, kind (npm, binary, client), integrity, the arms that
    use it; for a binary, where it is downloaded from."""

    def __init__(self, name, version, kind, integrity=None, used_by=(), url=None):
        self.name, self.version, self.kind, self.integrity = name, version, kind, integrity
        self.used_by, self.url = sorted(set(used_by)), url

    def json(self):
        return {"name": self.name, "version": self.version, "kind": self.kind, "integrity": self.integrity,
                "used_by": list(self.used_by)}

    def __repr__(self):
        return f"Pin({self.name}@{self.version})"


def not_exact(version, kind="npm"):
    """Why `version` is not one exact released version, or None. Refused: a range, a dist-tag, a path, a URL, a
    commit, a pre-release (npm). A Provimux tag is its own scheme (8.1.8-pmx.3): exact, released when GitHub says so."""
    if not isinstance(version, str) or not version.strip():
        return "no version"
    v = version.strip()
    if any(c in v for c in "^~<>=*| ") or re.search(r"(^|\.)[xX](\.|$)", v):
        return f"{v!r} is a range"
    if "/" in v or v.startswith(("file:", "link:", "git", "http", ".")):
        return f"{v!r} is a path or a URL"
    if re.fullmatch(r"[0-9a-f]{7,40}", v):
        return f"{v!r} is a commit"
    if kind == "binary":
        return None if PROVIMUX_TAG.match(v) else f"{v!r} is not a released tag"
    if "-" in v or "+" in v:
        return f"{v!r} is a pre-release"
    if not EXACT.match(v):
        return f"{v!r} is a dist-tag or not a version"
    return None


def npm_view(spec):
    """The registry's answer for `name@version` (version, dist.integrity, dist-tags), or None when it has none."""
    env = {k: v for k, v in os.environ.items() if k != "GT_KEY"}
    p = subprocess.run(["npm", "view", spec, "version", "dist.integrity", "dist-tags", "--json"], env=env,
                       capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
    if p.returncode or not p.stdout.strip():
        return None
    d = json.loads(p.stdout)
    if isinstance(d, list):          # several versions matched: a range
        return {"several": True}
    return d


def github_releases(repo=PROVIMUX_REPO):
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=20",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "groundtruth"})
    with PT.open_url(req, timeout=30) as r:
        return json.load(r)


def platform_asset():
    import platform
    osname = {"darwin": "darwin", "linux": "linux"}.get(sys.platform, sys.platform)
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "amd64", "amd64": "amd64"}[platform.machine().lower()]
    return f"{osname}_{arch}.tar.gz"


def resolve_npm(name, wanted=None, view=npm_view):
    """One npm package's pin: `wanted` (exact) or the registry's `latest`, with its dist.integrity."""
    if wanted is not None:
        why = not_exact(wanted)
        if why:
            raise SystemExit(f"pins: {name}: {why}: refused")
        version = wanted
    else:
        tags = (view(name) or {}).get("dist-tags") or {}
        version = tags.get("latest")
        why = not_exact(version)
        if why:
            raise SystemExit(f"pins: {name}: the registry's latest, {why}: refused")
    d = view(f"{name}@{version}")
    if not d or d.get("several") or d.get("version") != version:
        raise SystemExit(f"pins: {name}@{version} is not a released version on the registry: refused")
    integrity = d.get("dist.integrity") or (d.get("dist") or {}).get("integrity")
    if not integrity:
        raise SystemExit(f"pins: {name}@{version} has no dist.integrity: refused")
    return Pin(name, version, "npm", integrity)


def resolve_provimux(wanted=None, releases=github_releases, asset_suffix=None):
    """The released Provimux by tag (GitHub: not a draft, not a pre-release), its asset for this machine and that
    asset's sha256 as GitHub states it."""
    suffix = asset_suffix or platform_asset()
    rel = [r for r in releases() if not r.get("draft") and not r.get("prerelease")]
    if wanted is not None:
        why = not_exact(wanted, "binary")
        if why:
            raise SystemExit(f"pins: provimux: {why}: refused")
        tag = wanted if wanted.startswith("v") else "v" + wanted
        rel = [r for r in rel if r.get("tag_name") == tag]
        if not rel:
            raise SystemExit(f"pins: provimux {tag} is not a released tag: refused")
    if not rel:
        raise SystemExit("pins: no released Provimux: refused")
    r = rel[0] if wanted is not None else max(rel, key=lambda x: x.get("published_at") or "")
    assets = [a for a in r.get("assets") or [] if a.get("name", "").endswith(suffix)]
    if not assets or not (assets[0].get("digest") or "").startswith("sha256:"):
        raise SystemExit(f"pins: provimux {r.get('tag_name')} has no asset {suffix} with a sha256: refused")
    a = assets[0]
    return Pin("provimux", r["tag_name"].lstrip("v"), "binary", a["digest"], url=a.get("browser_download_url"))


def pins_problems(pins):
    """Every pin's reason not to be exact and released with an integrity; [] when all are."""
    out = []
    for p in pins:
        why = not_exact(p.version, p.kind)
        if why:
            out.append(f"{p.name}: {why}")
        if p.kind in ("npm", "binary") and not p.integrity:
            out.append(f"{p.name}@{p.version}: no integrity")
    return out


# --- one level, one settings file (section 1.2) ---------------------------------------------------------------------

LEVEL_KEY = re.compile(r"retention|ttl|cache_?level|lifetime", re.I)


def levels_problem(profile):
    """Why an arm's settings could ask the cache for more than one level in one session, or None: a setting about
    retention or lifetime must be one plain value, not a list or a map by phase, break or time."""
    def walk(obj, path):
        if isinstance(obj, dict):
            for k, v in obj.items():
                here = f"{path}.{k}" if path else k
                if LEVEL_KEY.search(k) and isinstance(v, (list, dict)):
                    return f"arm {profile['id']}: {here} names more than one level"
                why = walk(v, here)
                if why:
                    return why
        return None
    return walk(profile.get("settings") or {}, "")


# --- what Pi loads (section 3.3: released packages only) -------------------------------------------------------------

# The settings through which Pi loads code or files: a package source, an extension, a skill, a prompt template, a
# theme (Pi's settings.md, "Resources"). An arm loads its pinned released packages and nothing else.
LOADS = ("packages", "extensions", "skills", "prompts", "themes")
# What Pi discovers by itself in its agent folder (extensions.md, skills.md, prompt-templates.md, themes.md)
AGENT_LOADS = ("extensions", "skills", "prompts", "themes")
NPM_SOURCE = re.compile(r"^npm:((?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*)(?:@([^@/\s]+))?$")


def _off_only(entry):
    """An entry that only turns something off (`-builtin:mcp`, `!pattern`): it loads nothing."""
    return isinstance(entry, str) and entry.startswith(("-", "!"))


def loads_problems(profile, settings=None, pins=None):
    """Why an arm's settings would make Pi load anything but the run's pinned released packages, as a list ([] when
    nothing). `settings` is the arm's (by default its profile's, at scenario validation); `pins` the run's, once they
    are known (at the settings guard, and in the generated settings after `pi install`). Refused: any `extensions`,
    `skills`, `prompts` or `themes` entry that loads something (a local file, a folder, a URL; an entry that only
    turns something off passes), and any `packages` entry that is not `npm:<name>` of a package the arm installs, at
    exact version, that version the run's pin once the pins are known."""
    s = profile.get("settings") if settings is None else settings
    s = s or {}
    arm = profile.get("id", "?")
    mine = set(profile.get("packages") or [])
    pinned = {p.name: p for p in pins} if pins is not None else None
    out = []
    for k in LOADS[1:]:
        v = s.get(k)
        if v is None:
            continue
        entries = v if isinstance(v, list) else [v]
        for e in entries:
            if not _off_only(e):
                out.append(f"arm {arm}: settings.{k} loads {e!r}: only the run's pinned released packages are loaded")
    pk = s.get("packages")
    if pk is not None and not isinstance(pk, list):
        out.append(f"arm {arm}: settings.packages is not a list")
        pk = []
    for e in pk or []:
        # the object form's filters only narrow what the package itself declares (packages.md): its source decides
        src = e.get("source") if isinstance(e, dict) else e
        m = NPM_SOURCE.match(src) if isinstance(src, str) else None
        if not m:
            out.append(f"arm {arm}: settings.packages names {src!r}: not an npm package by exact version")
            continue
        name, version = m.group(1), m.group(2)
        if name not in mine:
            out.append(f"arm {arm}: settings.packages names {name}, which the arm does not install at a pin")
            continue
        if version is None or not_exact(version) is not None:
            out.append(f"arm {arm}: settings.packages names {name} without an exact released version")
            continue
        if pinned is not None and (name not in pinned or pinned[name].version != version):
            out.append(f"arm {arm}: settings.packages names {name}@{version}, not the run's pin"
                       + (f" {pinned[name].version}" if name in pinned else ""))
    return out


def agent_loads_problems(arm_id, agent):
    """What Pi would discover by itself in the arm's agent folder (its extensions, skills, prompts, themes folders),
    as a list of problems: the runner puts none there."""
    out = []
    for d in AGENT_LOADS:
        p = os.path.join(agent, d)
        if os.path.isdir(p) and os.listdir(p):
            out.append(f"arm {arm_id}: the agent folder's {d}/ is not empty: Pi would load it")
    return out


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def npm_lock_integrity(prefix, name):
    """What npm wrote down for `name` in `prefix`'s package-lock.json: (version, integrity), or (None, None)."""
    for lock in (os.path.join(prefix, "package-lock.json"), os.path.join(prefix, "node_modules", ".package-lock.json")):
        try:
            pk = json.load(open(lock)).get("packages", {}).get(f"node_modules/{name}")
        except (OSError, ValueError):
            continue
        if pk:
            return pk.get("version"), pk.get("integrity")
    return None, None


def client_version_problem(binary, pin, env, runner=None):
    """Why the installed client does not report its pinned version (`<client> --version`), or None."""
    runner = runner or (lambda argv: subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120,
                                                    stdin=subprocess.DEVNULL))
    try:
        p = runner([binary, "--version"])
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{pin.name}: `--version` could not be run ({type(e).__name__})"
    said = (p.stdout or p.stderr or "").strip()
    if p.returncode or not re.search(r"(^|[^0-9.])" + re.escape(pin.version) + r"([^0-9.]|$)", said):
        return f"{pin.name}: reports {said[:60]!r}, pinned {pin.version}"
    return None


def _check_release_url(url, allowed_hosts, allowed_schemes):
    """Ensure a release asset URL (initial or redirect target) uses an allowed scheme, an allowlisted host, a
    standard port on production https URLs, no backslash or userinfo, and no forbidden port (ports.check_url)."""
    if not isinstance(url, str) or not url:
        raise SystemExit(f"install: {url!r} is refused: empty URL")
    if "\\" in url:
        raise SystemExit(f"install: {url!r} is refused: backslash in URL is not allowed")
    PT.check_url(url, "install")
    parts = urllib.parse.urlsplit(url)
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise SystemExit(f"install: {url!r} is refused: userinfo in URL is not allowed")
    scheme = (parts.scheme or "").lower()
    if scheme not in allowed_schemes:
        raise SystemExit(f"install: {url!r} is refused: scheme {scheme!r} is not allowed")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or host not in allowed_hosts:
        raise SystemExit(f"install: {url!r} is refused: host {host!r} is not in the GitHub release allowlist")
    if scheme == "https" and (allowed_hosts == RELEASE_HOSTS or host in RELEASE_HOSTS) and parts.port not in (None, 443):
        raise SystemExit(f"install: {url!r} is refused: non-standard port {parts.port} is not allowed")
    return url


def download_release_asset(url, dest, timeout=120, max_redirects=MAX_RELEASE_REDIRECTS,
                           allowed_hosts=RELEASE_HOSTS, allowed_schemes=("https",)):
    """Download a pinned release asset to `dest` via `ports.open_url`, following bounded 301/302/303/307/308 redirects
    strictly over `allowed_schemes` (default: https only) to `allowed_hosts` (GitHub release/asset CDN hosts). Every
    hop runs through `ports.check_url` and `ports.open_url` so forbidden-port guards are never bypassed."""
    cur = _check_release_url(url, allowed_hosts, allowed_schemes)
    for hop in range(max_redirects + 1):
        try:
            req = urllib.request.Request(cur, headers={"User-Agent": "groundtruth"})
            with PT.open_url(req, timeout=timeout) as r:
                tmp = dest + ".part"
                try:
                    with open(tmp, "wb") as f:
                        shutil.copyfileobj(r, f)
                    os.replace(tmp, dest)
                except BaseException:
                    if os.path.exists(tmp):
                        os.remove(tmp)
                    raise
                return cur
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location") if e.headers else None
            code = e.code
            e.close()
            if code in REDIRECT_CODES:
                if not loc:
                    raise SystemExit(f"install: HTTP {code} redirect without Location from {cur!r}") from None
                if hop >= max_redirects:
                    raise SystemExit(f"install: too many redirects (>{max_redirects}) downloading {url!r}") from None
                raw_loc = loc.strip()
                if "\\" in raw_loc:
                    raise SystemExit(f"install: {raw_loc!r} is refused: backslash in redirect Location") from None
                try:
                    nxt = urllib.parse.urljoin(cur, raw_loc)
                except ValueError as err:
                    msg = " ".join(str(err).splitlines()).strip() or type(err).__name__
                    raise SystemExit(f"install: invalid redirect Location {raw_loc!r}: {msg}") from None
                cur = _check_release_url(nxt, allowed_hosts, allowed_schemes)
                continue
            raise SystemExit(f"install: HTTP {code} downloading {cur!r}") from None
        except (urllib.error.URLError, PT.http.client.InvalidURL) as e:
            detail = getattr(e, "reason", e)
            msg = " ".join(str(detail).splitlines()).strip() or type(e).__name__
            raise SystemExit(f"install: {cur!r} failed: {msg}") from None
