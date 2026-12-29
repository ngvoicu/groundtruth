#!/usr/bin/env python3
"""The working-day benchmark's arms: what each one is made of, and how a step is sent to it
(docs/benchmark/working-day.md, sections 1.2, 3.3 and 3.7).

An arm is a scenario's profile (A, N, K, KP) made real for one run: its own home, client state, temporary folder,
sessions and clone of the work repository at the scenario's commit; Pi and its packages installed by exact released
version; its settings written once, before the first message. Every process of an arm runs under a sandbox profile
that forbids writing under the user's home outside the run's folder.

From run 1's scripts: `setup.py` (the homes, the clone with its own node_modules, `pi install` of a pinned package,
the settings) and `day.py` (Pi's RPC driver, the sandbox profile, the scratch gateway with Provimux's own model lists
on), made general over route, model and pins.

Arm C, the vendor's own client (section 1.2): Claude Code on Anthropic's routes, the Codex CLI on OpenAI's, each
installed from npm at an exact released version into the run's tools, in a state folder of the arm's own (never
~/.claude or ~/.codex, nor the night's state folders), with nothing changed from its defaults but the scenario's
thinking level. `ClaudeCodeSession` resumes one long session per scenario session (`claude -p --output-format
stream-json`); `CodexSession` resumes one thread (`codex exec --json`). Each writes its requests, one row each, from
the client's own records into <session>-recorder.jsonl in the recorder's shape, so that the report reads them as it
reads Pi's. A plan's meter, wherever a client or a recorder shows it, goes to the run's private records only
(`meter_sink`), never into a file that is published (`public_line`).
"""
import glob
import hashlib
import inspect
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients as CL  # noqa: E402
import handoff as H  # noqa: E402
import parity as P  # noqa: E402
import ports as PT  # noqa: E402
import scan_secrets as SS  # noqa: E402
import workday_schema as WS  # noqa: E402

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
RECORDER = os.path.join(HERE, "parity_recorder.ts")
RECORDER_HELPERS = (os.path.join(HERE, "provimux_bridge_recorder.ts"),)


def install_recorder(run_dir):
    """Copy the recorder extension and its sibling helper modules into run_dir so relative imports resolve outside
    harness/."""
    dest = os.path.join(run_dir, "recorder.ts")
    shutil.copy2(RECORDER, dest)
    for helper in RECORDER_HELPERS:
        shutil.copy2(helper, os.path.join(run_dir, os.path.basename(helper)))
    return dest
BUILT_ARMS = ("A", "N", "K", "KP", "C")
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


def resolve_pins(scenario, arms, route, wanted=None, view=npm_view, releases=github_releases):
    """The exact versions the arms would install: Pi and each npm package at the newest released version (or the
    one in `wanted`, {name: version}) with the registry's dist.integrity; the released Provimux binary by tag with its
    sha256 for an arm through Provimux. Refuses a range, a dist-tag, a path, a commit or a pre-release. A variant arm
    (the scenario's `variant_of`) takes its parent's pins and is refused when its parent is not among `arms`, or when
    it installs other packages than its parent."""
    wanted = dict(wanted or {})
    profiles = {a["id"]: a for a in scenario["arms"]}
    for arm in arms:
        p = profiles.get(arm)
        if p is None:
            raise SystemExit(f"pins: arm {arm} is not in the scenario: refused")
        parent = p.get("variant_of")
        if parent:
            if parent not in arms:
                raise SystemExit(f"pins: arm {arm} is a variant of {parent}, which is not in the run: refused")
            if sorted(p.get("packages") or []) != sorted(profiles[parent].get("packages") or []):
                raise SystemExit(f"pins: arm {arm} installs other packages than its parent {parent}: refused")
    needs = {}
    for arm in arms:
        p = profiles[arm]
        if p["client"] == "own":
            if route not in OWN_CLIENT:
                raise SystemExit(f"pins: arm {arm}: the route {route} has no vendor's own client: refused")
            needs.setdefault(CLIENT_PACKAGE[OWN_CLIENT[route]], set()).add(arm)
        if p["client"] == "pi":
            needs.setdefault(PI_PACKAGE, set()).add(arm)
            for pkg in p.get("packages") or []:
                needs.setdefault(pkg, set()).add(arm)
        if p.get("through") == "provimux":
            needs.setdefault("provimux", set()).add(arm)
    pins = []
    for name in sorted(needs, key=lambda n: (n != PI_PACKAGE, n == "provimux", n)):
        if name == "provimux":
            pin = resolve_provimux(wanted.pop("provimux", None), releases)
        else:
            pin = resolve_npm(name, wanted.pop(name, None), view)
        pin.used_by = sorted(needs[name])
        pins.append(pin)
    if wanted:
        raise SystemExit(f"pins: --pin names what no arm installs: {', '.join(sorted(wanted))}: refused")
    return pins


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


# --- the arm's folders, installs and settings (section 3.7, from run 1's setup.py) ---------------------------------

def sandbox_profile(run_dir):
    """The sandbox-exec profile of every child: everything allowed but writing under the user's home outside
    `run_dir` (parity.py's, which run 1 used)."""
    return P.sandbox_profile(run_dir)


def sandboxed(argv, run_dir):
    if sys.platform == "darwin":
        return ["sandbox-exec", "-p", sandbox_profile(run_dir)] + list(argv)
    return list(argv)


def base_env(arm_dir, tools_bin=None):
    """A child's environment from nothing: PATH, USER, LANG, TERM, then its own HOME, TMPDIR and Pi agent folder.
    Nothing else of this shell (no proxy, no base URL, no key) reaches a child."""
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    if tools_bin:
        env["PATH"] = tools_bin + os.pathsep + env.get("PATH", "")
    env.update(HOME=f"{arm_dir}/home", TMPDIR=f"{arm_dir}/tmp", PI_CODING_AGENT_DIR=f"{arm_dir}/agent",
               PI_SKIP_VERSION_CHECK="1", npm_config_cache=f"{arm_dir}/home/.npm", npm_config_update_notifier="false")
    return env


def run(argv, env, cwd=None, stdin=None, timeout=1800):
    p = subprocess.run(argv, env=env, cwd=cwd, input=stdin, capture_output=True, text=True, timeout=timeout)
    if p.returncode:
        raise SystemExit(f"{' '.join(argv[-4:])[:120]} failed: {p.stderr[-800:]}")
    return p.stdout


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


def install_tools(run_dir, pins, downloader=None):
    """Pi itself and the vendors' clients at their pins, into <run>/tools, and Provimux's released binary at its pin,
    checked against the registry's integrity and GitHub's sha256; a client must also report its pinned version.
    Returns {"pi": path or None, "claude": path or None, "codex": path or None, "provimux": path or None}."""
    tools = os.path.join(run_dir, "tools")
    os.makedirs(os.path.join(tools, "home"), mode=0o700, exist_ok=True)
    os.makedirs(os.path.join(tools, "tmp"), mode=0o700, exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    env.update(HOME=os.path.join(tools, "home"), TMPDIR=os.path.join(tools, "tmp"),
               npm_config_cache=os.path.join(tools, "home", ".npm"), npm_config_update_notifier="false")
    out = {"pi": None, "claude": None, "codex": None, "provimux": None}
    bins = {PI_PACKAGE: ("pi", "pi"), CLIENT_PACKAGE["claude"]: ("claude", "claude"),
            CLIENT_PACKAGE["codex"]: ("codex", "codex")}
    for pin in pins:
        if pin.kind == "npm" and pin.name in bins:
            if not os.path.exists(os.path.join(tools, "package.json")):
                with open(os.path.join(tools, "package.json"), "w") as f:
                    json.dump({"name": "workday-tools", "private": True}, f)
            run(sandboxed(["npm", "install", "--no-audit", "--no-fund", "--save-exact", "--loglevel=error",
                           f"{pin.name}@{pin.version}"], run_dir), env, cwd=tools)
            v, integ = npm_lock_integrity(tools, pin.name)
            if v != pin.version or integ != pin.integrity:
                raise SystemExit(f"install: {pin.name} installed as {v} with another integrity than the registry's")
            key, exe = bins[pin.name]
            out[key] = os.path.join(tools, "node_modules", ".bin", exe)
            if key != "pi":
                venv = dict(env, DISABLE_AUTOUPDATER="1", CLAUDE_CONFIG_DIR=os.path.join(tools, "home", "claude"),
                            CODEX_HOME=os.path.join(tools, "home", "codex"))
                for d in (venv["CLAUDE_CONFIG_DIR"], venv["CODEX_HOME"]):
                    os.makedirs(d, mode=0o700, exist_ok=True)
                why = client_version_problem(out[key], pin, venv, lambda argv: subprocess.run(
                    sandboxed(argv, run_dir), env=venv, capture_output=True, text=True, timeout=120,
                    stdin=subprocess.DEVNULL))
                if why:
                    raise SystemExit(f"install: {why}")
        elif pin.kind == "binary" and pin.name == "provimux":
            asset_name = os.path.basename(urllib.parse.urlsplit(pin.url).path) or "provimux.tar.gz"
            tgz = os.path.join(tools, asset_name)
            (downloader or download_release_asset)(pin.url, tgz, timeout=120)
            got = "sha256:" + sha256_file(tgz)
            if got != pin.integrity:
                try:
                    os.unlink(tgz)
                except FileNotFoundError:
                    pass
                raise SystemExit("install: provimux's download does not match the release's sha256")
            dest = os.path.join(tools, f"provimux-{pin.version}")
            os.makedirs(dest, exist_ok=True)
            with tarfile.open(tgz) as t:
                member = next(m for m in t.getmembers() if os.path.basename(m.name) == "provimux" and m.isfile())
                member.name = "provimux"
                t.extract(member, dest)
            out["provimux"] = os.path.join(dest, "provimux")
            os.chmod(out["provimux"], 0o755)
    return out


def prepare_source(run_dir, work):
    """The scenario's repository at its commit, cloned once into <run>/src from its public URL (never a local
    checkout), from which every arm's clone is made."""
    src = os.path.join(run_dir, "src")
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    env.update(HOME=os.path.join(run_dir, "tools", "home"), GIT_TERMINAL_PROMPT="0")
    if not os.path.isdir(src):
        run(sandboxed(["git", "clone", "-q", "--no-checkout", work["repository"], src], run_dir), env)
    run(["git", "-C", src, "cat-file", "-e", work["commit"] + "^{commit}"], env)
    return src


def pi_settings(scenario, profile, installed):
    """The arm's settings.json, as it is written once: Pi's quiet start, the scenario's thinking level, the packages
    `pi install` recorded, then the arm's profile settings (section 1.2)."""
    s = dict(installed or {})
    s.update(quietStartup=True, defaultThinkingLevel=scenario["thinking"])
    for k, v in (profile.get("settings") or {}).items():
        s[k] = v
    return s


def clone_work(run_dir, d, scenario, src, env):
    """The arm's own clone of the scenario's repository at its commit, with the scenario's `prepare` commands run."""
    work = f"{d}/work"
    w = scenario["work"]
    if not os.path.isdir(work):
        run(sandboxed(["git", "clone", "-q", src, work], run_dir), env)
        run(["git", "-C", work, "checkout", "-q", "-B", w["branch"], w["commit"]], env)
        run(["git", "-C", work, "remote", "remove", "origin"], env)
        for cmd in w["prepare"]:
            run(sandboxed(["/bin/sh", "-c", cmd], run_dir), env, cwd=work)
    return work


def build_arm(run_dir, arm_id, profile, scenario, route, pins, tools, src, client_home=None, login=None,
              credential=None):
    """The arm's folders, its clone at the scenario's commit with the scenario's `prepare` commands run, its
    packages installed by `pi install npm:<name>@<exact>`, its settings file written once, and last, where Pi goes
    straight to the provider (is_direct), its credential in Pi's own auth.json (harness/handoff.py, write_pi_auth). Sends
    nothing to a model.
    Returns the arm's record: the settings as written, their sha256, and the versions as installed. Arm C (the
    vendor's own client) is build_own_arm's."""
    if profile["client"] == "own":
        return build_own_arm(run_dir, arm_id, profile, scenario, route, tools, src, client_home, credential)
    if profile["client"] != "pi" or (arm_id.split(".")[0] not in BUILT_ARMS and not profile.get("variant_of")):
        raise SystemExit(f"arm {arm_id}: its driver is not built")
    d = os.path.join(run_dir, arm_id)
    for sub in ("home", "tmp", "sessions", "records", "agent"):
        os.makedirs(f"{d}/{sub}", mode=0o700, exist_ok=True)
    tools_bin = os.path.dirname(tools["pi"])
    env = base_env(d, tools_bin)
    work = clone_work(run_dir, d, scenario, src, env)
    agent = f"{d}/agent"
    settings_path = f"{agent}/settings.json"
    with open(settings_path, "w") as f:
        json.dump({"quietStartup": True, "defaultThinkingLevel": scenario["thinking"]}, f, indent=2)
    if is_direct(profile) and route not in H.PI_PROVIDER:
        raise SystemExit(f"arm {arm_id}: Pi has no provider for route {route}")
    versions = {}
    by_name = {p.name: p for p in pins}
    for pkg in profile.get("packages") or []:
        pin = by_name[pkg]
        run(sandboxed([tools["pi"], "install", f"npm:{pin.name}@{pin.version}"], run_dir), env, cwd=work)
        v, integ = npm_lock_integrity(os.path.join(agent, "npm"), pin.name)
        versions[pin.name] = v or installed_version(agent, pin.name)
        if versions[pin.name] != pin.version:
            raise SystemExit(f"arm {arm_id}: {pin.name} installed as {versions[pin.name]}, pinned {pin.version}")
        if integ != pin.integrity:
            raise SystemExit(f"arm {arm_id}: {pin.name} installed with another integrity than the registry's")
    installed = json.load(open(settings_path))
    settings = pi_settings(scenario, profile, installed)
    if keeps_codex_warm(profile, route):
        settings.update(CODEX_KEEPER_SETTINGS)
    problems = loads_problems(profile, settings, pins) + agent_loads_problems(arm_id, agent)
    if problems:
        raise SystemExit("pins: refused, nothing sent: " + "; ".join(problems))
    with open(settings_path, "w") as f:
        json.dump(settings, f, indent=2)
    pi_version = run([tools["pi"], "--version"], env).strip()
    if is_direct(profile):
        H.write_pi_auth(agent, route, credential, login)
    return {"arm": arm_id, "settings": settings, "settings_sha256": sha256_file(settings_path),
            "settings_path": settings_path, "versions": versions, "pi": pi_version,
            "client": {"name": "pi", "version": pi_version}}


# --- an arm that goes straight to the provider ------------------------------------------------------------------------

# pi-cache-keeper refreshes a direct Codex login only when Pi sends its requests over SSE (Pi's default is WebSocket
# first).
CODEX_KEEPER_SETTINGS = {"transport": "sse"}


def is_direct(profile):
    """Whether the arm's Pi goes straight to the provider, and so holds the run's credential itself."""
    return profile["client"] == "pi" and profile["through"] != "provimux"


def keeps_codex_warm(profile, route):
    """Whether the arm runs pi-cache-keeper straight on the Codex plan."""
    return route == "codex-subscription" and is_direct(profile) and "pi-cache-keeper" in profile["packages"]


# --- arm C: the vendor's own client ---------------------------------------------------------------------------------

# The state folder's settings file of each client, written once before the first request and hashed (section 1.2).
# Claude Code: an empty settings.json (nothing changed; its thinking level is the command line's --effort). The Codex
# CLI: config.toml with the scenario's reasoning effort, its login kept in a file of the state folder (never the
# Keychain), the built-in `openai` provider, and no update check, which only keeps the pinned version as it is.
OWN_SETTINGS_FILE = {"claude": "settings.json", "codex": "config.toml"}


def own_settings(client, scenario):
    """(the settings as a dict, the file's text) of arm C's client."""
    if client == "claude":
        return {}, "{}\n"
    s = {"model_reasoning_effort": scenario["thinking"], "cli_auth_credentials_store": "file",
         "model_provider": "openai", "check_for_update_on_startup": False}
    text = "".join(f"{k} = {json.dumps(v)}\n" for k, v in s.items())
    return s, text


def own_state(arm_dir):
    return os.path.join(arm_dir, "state")


# Where arm C's client reads the run's credential in its state folder, by route: the file and what it holds. (On the
# Codex plan the login is the Codex CLI's own file: codex_login_in.) Looked at on 2026-12-29 on loopback, with made-up
# credentials: Codex CLI 0.180.0 and Claude Code 2.1.358 send the requests they send with CODEX_API_KEY,
# ANTHROPIC_API_KEY and CLAUDE_CODE_OAUTH_TOKEN, to the same addresses. No provider was asked. Claude Code reads its
# two files because it runs behind the Keychain barrier (own_sandboxed). Its apiKeyHelper setting is not used: it sends
# the key in a second header too. A version that stops reading its file fails its first step as not logged in, and the
# arm is one that never started (REFUSED_CREDENTIAL).
OWN_LOGIN = {
    "openai-api": ("auth.json", lambda key: {"OPENAI_API_KEY": key}),
    "anthropic-api": (".claude.json", lambda key: {"primaryApiKey": key}),
    "claude-subscription": (".credentials.json", lambda token: {"claudeAiOauth": {
        "accessToken": token, "refreshToken": None, "expiresAt": None, "scopes": ["user:inference"],
        "subscriptionType": None}}),
}


def write_own_login(arm_dir, route, credential):
    """The run's credential ({"GT_KEY": value}) into the file arm C's client reads it from (OWN_LOGIN), mode 600."""
    key = (credential or {}).get("GT_KEY")
    if not key:
        raise SystemExit(f"arm C: no credential for route {route}: refused, nothing sent")
    name, content = OWN_LOGIN[route]
    H.write_private(os.path.join(own_state(arm_dir), name), json.dumps(content(key)).encode())


def holds_codex_plan(path):
    """Whether `path` is the Codex plan's login (tokens), not a key."""
    try:
        with open(path) as f:
            data = json.load(f)
        return isinstance(data, dict) and bool(data.get("tokens"))
    except (OSError, ValueError):
        return False


def remove_credential(arm_dir):
    """Deletes the run's credential from an arm's folder: Pi's auth.json, or the file arm C's client read it from,
    with the backups Claude Code makes of its .claude.json. The Codex plan's login stays: login_back reads it.
    Never raises for what it cannot delete: it goes on, and returns each such path with its error."""
    state = own_state(arm_dir)
    held = [H.pi_auth_path(os.path.join(arm_dir, "agent")), os.path.join(state, ".credentials.json")]
    left = []
    for folder in (state, os.path.join(state, "backups")):
        if os.path.islink(folder):
            left.append(f"{os.path.relpath(folder, os.path.dirname(arm_dir))} (symlink)")
            continue
        held += glob.glob(os.path.join(glob.escape(folder), ".claude.json*"))
    codex = os.path.join(state, "auth.json")
    if not holds_codex_plan(codex):
        held.append(codex)
    for path in held:
        try:
            if os.path.isdir(path) and not os.path.islink(path):    # Claude Code's lock, .claude.json.lock
                shutil.rmtree(path)
            else:
                os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            left.append(f"{os.path.relpath(path, os.path.dirname(arm_dir))} ({e.strerror or type(e).__name__})")
    return left


def codex_login_in(state, client_home):
    """The Codex plan's login copied from <client-home>/codex-cli/auth.json (mode 600, never a link) into the arm's
    state folder, mode 600. Returns its sha256, to know at the end whether the client refreshed it (login_back)."""
    src = os.path.join(client_home, "codex-cli", "auth.json")
    if not os.path.isfile(src) or os.path.islink(src):
        raise SystemExit("arm C: no Codex login file <client-home>/codex-cli/auth.json: log the Codex CLI in there first")
    if os.stat(src).st_mode & 0o077:
        raise SystemExit("arm C: <client-home>/codex-cli/auth.json is readable by others: refused")
    dest = os.path.join(state, "auth.json")
    with open(src, "rb") as f:
        H.write_private(dest, f.read())
    return sha256_file(dest)


def login_back(arm_dir, client_home, copied_sha256):
    """After the day: when the Codex CLI refreshed its login in the arm's state folder, the refreshed file replaces
    <client-home>/codex-cli/auth.json (mode 600, atomically), since the refresh spent the old one's refresh token.
    Returns what was done, in words; never the login."""
    mine = os.path.join(own_state(arm_dir), "auth.json")
    if not copied_sha256 or not os.path.isfile(mine):
        return "no login of its own"
    if sha256_file(mine) == copied_sha256:
        return "the login was not refreshed"
    dest = os.path.join(client_home, "codex-cli", "auth.json")
    tmp = dest + ".workday-new"
    with open(mine, "rb") as f:
        H.write_private(tmp, f.read())
    os.replace(tmp, dest)
    return "the login was refreshed during the day: the refreshed file replaced <client-home>/codex-cli/auth.json"


def build_own_arm(run_dir, arm_id, profile, scenario, route, tools, src, client_home=None, credential=None):
    """Arm C made real: its folders (home, tmp, records, the client's own state folder), its clone, its settings file
    written once, and last its credential in its state folder: on the Codex plan the login copied there, on every
    other route the run's credential (write_own_login). Nothing of ~/.claude or ~/.codex is read or written: the state
    folder is the arm's. Sends nothing to a model."""
    if route not in OWN_CLIENT:
        raise SystemExit(f"arm {arm_id}: the route {route} has no vendor's own client")
    client = OWN_CLIENT[route]
    if not tools.get(client):
        raise SystemExit(f"arm {arm_id}: {CLIENT_PACKAGE[client]} is not installed at its pin")
    d = os.path.join(run_dir, arm_id)
    for sub in ("home", "tmp", "records", "state"):
        os.makedirs(f"{d}/{sub}", mode=0o700, exist_ok=True)
    env = base_env(d, os.path.dirname(tools[client]))
    clone_work(run_dir, d, scenario, src, env)
    settings, text = own_settings(client, scenario)
    path = os.path.join(own_state(d), OWN_SETTINGS_FILE[client])
    with open(path, "w") as f:
        f.write(text)
    env = own_env(d, route, os.path.dirname(tools[client]))
    said = run(sandboxed([tools[client], "--version"], run_dir), env).strip()
    m = re.search(r"\d+\.\d+\.\d+", said)
    login = None
    if route == "codex-subscription":
        login = codex_login_in(own_state(d), client_home)
    else:
        write_own_login(d, route, credential)
    return {"arm": arm_id, "settings": settings, "settings_sha256": sha256_file(path), "settings_path": path,
            "versions": {}, "client": {"name": CLIENT_ID[client], "version": m.group(0) if m else None},
            "login_sha256": login}


def own_env(arm_dir, route, tools_bin=None):
    """Arm C's environment from nothing (base_env), with the client's state folder: Claude Code's CLAUDE_CONFIG_DIR, the
    Codex CLI's CODEX_HOME. The run's credential is never in it: the client reads it from its state folder
    (OWN_LOGIN). No autoupdate, so the pin holds."""
    env = base_env(arm_dir, tools_bin)
    for k in ("PI_CODING_AGENT_DIR", "PI_SKIP_VERSION_CHECK"):
        env.pop(k, None)
    if OWN_CLIENT[route] == "claude":
        env.update(CLAUDE_CONFIG_DIR=own_state(arm_dir), DISABLE_AUTOUPDATER="1", CLAUDE_CODE_MAX_RETRIES="0")
    else:
        env.update(CODEX_HOME=own_state(arm_dir))
    return env


def installed_version(agent, name):
    """The version of `name` that `pi install` put under the arm's agent folder, from its own package.json."""
    for root, dirs, files in os.walk(agent):
        if root.endswith(os.path.join("node_modules", name)) and "package.json" in files:
            try:
                return json.load(open(os.path.join(root, "package.json"))).get("version")
            except (OSError, ValueError):
                return None
        dirs[:] = [x for x in dirs if x not in (".git", "sessions")]
    return None


# --- the driver (from run 1's day.py) -------------------------------------------------------------------------------

EVENT_MAX = 300000
EVENT_KEEP = ("type", "id", "command", "success", "error", "reason", "aborted", "willRetry", "method", "message")


def event_line(ev, at):
    """One line of <session>-events.jsonl: Pi's event whole, with `at`; an event too long for a line keeps what the
    report reads (type, the command's answer and error, a compaction's reason, abort flag, usage and tokens before)
    and says it was cut. Never a line cut into invalid JSON."""
    line = json.dumps({"at": round(at, 3), **ev})
    if len(line) <= EVENT_MAX:
        return line
    small = {"at": round(at, 3), **{k: ev[k] for k in EVENT_KEEP if k in ev and not isinstance(ev[k], (dict, list))}}
    res = ev.get("result")
    if isinstance(res, dict):
        small["result"] = {k: res[k] for k in ("usage", "tokensBefore") if k in res}
    small["cut"] = True
    return json.dumps(small)


class NotSent(RuntimeError):
    """A step that was not sent: the gate just before the command reaches the client said no (the day's end, read at
    that moment, or the session aborted by the day's stop). Nothing was written to the client."""


def dispatch_gate(day, aborted):
    """Why nothing may be dispatched now, or None: the session aborted (the day stopped, or its end was swept), or the
    day's end, with the time read now (harness/day.py: nothing from 20:30, nor in its last MIN_LEFT_S)."""
    if aborted:
        return "the day stopped: the session was aborted"
    if day is not None and not day.may_send():
        return "the day's end (no request after it)"
    return None


class Session:
    """One session of one arm (the scenario's `main` or `side`), on one model."""

    compactions = ()
    last_error = None
    on_request = None       # the day's spend monitor (Day.watch_spend): called as each request is recorded

    def recorded(self):
        """A request (or a compaction) was just recorded: the day prices it, and stops at the ceiling."""
        if self.on_request is not None:
            self.on_request()

    def step(self, kind, text):
        """Send one step and wait until the client has settled. Returns (first_answer_time, answer_text, ok).
        `kind` is the scenario's: message, recall or compact."""
        raise NotImplementedError

    def context(self):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError


def format_exit_status(rc):
    """Human-readable exit status for a subprocess return code (`signal 9 (SIGKILL)`, `exit 1`, or unknown)."""
    if not isinstance(rc, int) or isinstance(rc, bool):
        return "unknown exit status"
    if rc < 0:
        sig = -rc
        try:
            name = signal.Signals(sig).name
        except ValueError:
            return f"signal {sig}"
        return f"signal {sig} ({name})"
    return f"exit {rc}"


class PiSession(Session):
    """Pi in RPC mode with harness/parity_recorder.ts loaded, which records every request's cache fields and usage
    and changes nothing. Arms A, N, K and KP. `day` (harness/day.py's Day) caps every wait at the day's end."""

    def __init__(self, arm, name, model, env, arm_dir, run_dir, pi, thinking, say=print, day=None, popen=None,
                 on_unexpected_exit=None, day_ended=None):
        self.arm, self.name, self.say, self.day = arm, name, say, day
        self.on_unexpected_exit = on_unexpected_exit
        self._day_ended_fn = day_ended
        rec = os.path.join(arm_dir, "records")
        self.events = open(f"{rec}/{name}-events.jsonl", "a", buffering=1)
        os.makedirs(f"{arm_dir}/sessions/{name}", exist_ok=True)
        argv = sandboxed([pi, "--mode", "rpc", "--no-approve", "--model", model, "--thinking", thinking,
                          "-e", os.path.join(run_dir, "recorder.ts"), "--session-dir", f"{arm_dir}/sessions/{name}"],
                         run_dir)
        env = dict(env, GT_RECORD=f"{rec}/{name}-recorder.jsonl")
        env.pop("GT_CACHE_TTL", None)
        env.pop("GT_ADD_THREAD_ID", None)
        self.p = (popen or subprocess.Popen)(argv, env=env, cwd=f"{arm_dir}/work", stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=open(f"{rec}/{name}-stderr.log", "a"))
        self.q = queue.Queue()
        self.n = 0
        self.compactions = []
        self.wlock = threading.RLock()
        self.aborted = False
        self._closing = False
        self._busy = False
        self._exited_detail = None
        self.last_error = self.failure = None
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _day_ended(self):
        if self._day_ended_fn is not None:
            try:
                if self._day_ended_fn():
                    return True
            except Exception:  # noqa: BLE001
                pass
        if self.day is None:
            return False
        ended = getattr(self.day, "ended", None)
        if callable(ended):
            try:
                if ended():
                    return True
            except Exception:  # noqa: BLE001
                pass
        may_send = getattr(self.day, "may_send", None)
        if callable(may_send):
            try:
                if not may_send():
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _exit_detail(self):
        rc = None
        try:
            rc = self.p.wait(timeout=2)
        except Exception:  # noqa: BLE001
            poll = getattr(self.p, "poll", None)
            if callable(poll):
                try:
                    rc = poll()
                except Exception:  # noqa: BLE001
                    rc = None
        return format_exit_status(rc)

    def _is_dead(self):
        with self.wlock:
            if self._exited_detail is not None:
                return True
        poll = getattr(self.p, "poll", None)
        if callable(poll):
            try:
                return poll() is not None
            except Exception:  # noqa: BLE001
                return False
        return False

    def _client_exited_error(self):
        with self.wlock:
            detail = self._exited_detail
        if detail is None:
            detail = self._exit_detail()
            with self.wlock:
                self._exited_detail = detail
        msg = f"client exited ({detail})"
        self.failure = msg
        self.last_error = msg
        return msg

    def _read(self):
        buf = b""
        for chunk in iter(lambda: self.p.stdout.read1(65536), b""):
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    ev = json.loads(line.rstrip(b"\r"))
                except ValueError:
                    continue
                t = ev.get("type")
                if t not in ("message_update", "tool_execution_update"):
                    self.events.write(event_line(ev, time.time()) + "\n")
                if t == "compaction_end" and ev.get("result") and not ev.get("aborted"):
                    res = ev.get("result") or {}
                    self.compactions.append({"at": time.time(), "reason": ev.get("reason"),
                                             "usage": res.get("usage"), "tokensBefore": res.get("tokensBefore")})
                    self.say(f"[{self.arm}/{self.name}] compaction_end", ev.get("reason"))
                if t == "extension_ui_request":
                    m = ev.get("method")
                    if m in ("select", "confirm", "input", "editor"):
                        self._write({"type": "extension_ui_response", "id": ev["id"], "cancelled": True})
                    elif m == "notify":     # its words stay out of the day's log, which is published
                        self.say(f"[{self.arm}/{self.name}] a notice from an extension")
                self.q.put(ev)
                # the recorder wrote the request's answer before Pi ends the message: the day prices it now
                if (t == "message_end" and (ev.get("message") or {}).get("role") == "assistant") \
                        or t == "compaction_end":
                    try:
                        self.recorded()
                    except Exception as e:  # noqa: BLE001 - the reader goes on; the day's poll prices it again
                        self.say(f"[{self.arm}/{self.name}] the spend monitor failed ({type(e).__name__})")
        with self.wlock:
            closing = self._closing or self.aborted
            busy = self._busy
        intentional = closing or self._day_ended()
        detail = None
        if not intentional:
            detail = self._exit_detail()
            with self.wlock:
                self._exited_detail = detail
        self.q.put({"type": "__eof__"})
        if not intentional:
            when = "during a step" if busy else "while idle"
            self.say(f"[{self.arm}/{self.name}] Pi exited unexpectedly ({detail}) {when}; "
                     "no restart — remaining steps on this session will fail")
            cb = self.on_unexpected_exit
            if cb is not None:
                try:
                    cb(self.arm, self.name, detail)
                except Exception as e:  # noqa: BLE001 - alert callback must never crash the reader thread
                    self.say(f"[{self.arm}/{self.name}] unexpected-exit alert failed ({type(e).__name__})")

    def _write(self, obj):
        with self.wlock:
            self.p.stdin.write((json.dumps(obj) + "\n").encode())
            self.p.stdin.flush()

    def abort(self):
        """Abort the turn running, and every later one: from here no command that reaches a model is written."""
        with self.wlock:
            self.aborted = True
            self._closing = True
            try:
                self._write({"type": "abort"})
            except Exception:  # noqa: BLE001
                pass

    # The commands that reach a model: gated, just before they are written, by the day's end read at that moment
    DISPATCH = ("prompt", "compact", "steer", "follow_up")

    def call(self, cmd, timeout=3600, settle=False):
        if self.day is not None:
            timeout = self.day.timeout(timeout)
        self.n += 1
        cid = f"c{self.n}"
        with self.wlock:      # the gate and the write as one: abort() cannot fall between them
            if cmd.get("type") in self.DISPATCH:
                why = dispatch_gate(self.day, self.aborted)
                if why:
                    raise NotSent(why)
            if self._is_dead():
                raise RuntimeError(self._client_exited_error())
            try:
                self._write({"id": cid, **cmd})
            except (BrokenPipeError, OSError, ValueError) as e:
                if isinstance(e, BrokenPipeError) or self._is_dead():
                    raise RuntimeError(self._client_exited_error()) from e
                raise
            self._busy = True
        try:
            self.failure = None
            resp, settled, first, text = None, not settle, None, []
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    ev = self.q.get(timeout=2)
                except queue.Empty:
                    continue
                t = ev.get("type")
                if t == "__eof__":
                    self.q.put(ev)
                    raise RuntimeError(self._client_exited_error())
                if t == "message_update" and first is None:
                    first = time.time()
                if t == "message_end" and (ev.get("message") or {}).get("role") == "assistant":
                    msg = ev["message"]
                    for b in msg.get("content") or []:
                        if b.get("type") == "text":
                            text.append(b.get("text", ""))
                    # the provider's failure (a 429, an overload): the turn ends in it unless a later answer replaces it
                    if msg.get("stopReason") == "error":
                        self.failure = str(msg.get("errorMessage") or "the provider answered with an error")
                    elif msg.get("stopReason") != "aborted":
                        self.failure = None
                if t == "response" and ev.get("id") == cid:
                    resp = ev
                    if not ev.get("success") or (settle and (ev.get("data") or {}).get("disposition") == "handled"):
                        return resp, first, text
                if t == "agent_settled":
                    settled = True
                if resp is not None and settled:
                    return resp, first, text
            raise RuntimeError(f"timeout on {cmd.get('type')}")
        finally:
            with self.wlock:
                self._busy = False

    def context(self):
        r, _, _ = self.call({"type": "get_session_stats"}, timeout=60)
        d = r.get("data") or {}
        return {"context": (d.get("contextUsage") or {}).get("tokens"), "tokens": d.get("tokens"), "cost": d.get("cost")}

    def step(self, kind, text):
        self.last_error = None
        if kind == "compact":
            r, first, _ = self.call({"type": "compact"}, timeout=1800)
            return first, ((r.get("data") or {}).get("summary") or r.get("error") or "")[:4000], r.get("success")
        r, first, out = self.call({"type": "prompt", "message": text}, timeout=5400, settle=True)
        if self.failure:
            self.last_error = self.failure
            return first, f"ERROR {self.failure}", False
        if not r.get("success"):
            self.last_error = str(r.get("error") or "Pi refused the prompt")
        return first, "\n".join(out), r.get("success")

    def close(self):
        with self.wlock:
            self._closing = True
        try:
            self.p.stdin.close()
            self.p.wait(timeout=30)
        except Exception:  # noqa: BLE001
            try:
                self.p.terminate()
            except OSError:
                pass


def iso_ms(t):
    import datetime as dt
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def own_sandboxed(argv, run_dir, client, env=None, probe=None):
    """Arm C's child under sandbox-exec on macOS: no write under the user's home folder outside the run's folder; for
    Claude Code also the Keychain barrier (harness/clients.py's confine: it would otherwise store into a keychain under
    its throwaway HOME and make macOS offer to reset the login keychain), shown to hold before it is started."""
    if sys.platform != "darwin":
        return list(argv)
    return CL.confine(list(argv), env or {}, [run_dir], no_keychain=client == "claude", probe=probe)


# The words of a refusal of the credential itself, on an arm's first step: the arm never started (section 1.8)
REFUSED_CREDENTIAL = re.compile(r"cannot be used for codex|codex_byok|not allowed|unauthori[sz]ed|forbidden|\b40[13]\b"
                                r"|invalid (?:api )?key|invalid x-api-key|authentication|not logged in|log in"
                                r"|organization (?:has been )?(?:disabled|restricted)|credit balance is too low", re.I)


class OwnSession(Session):
    """Arm C: one session of the vendor's own client, resumed at every step, one process per step, in the arm's state
    folder and sandbox. Every request the client reports in its own records becomes a pair of lines of
    <session>-recorder.jsonl in the recorder's shape (`request`, then `answer` with the provider's usage), so the
    report prices them as it prices Pi's. Its events go to <session>-events.jsonl without streaming deltas and without
    any reading of a plan's meter, which goes to `meter(reading, reset_at, source)` only (the run's private records).
    `answered` counts the requests answered, so that a first step refused before any answer is an arm that never
    started (section 1.8)."""

    client = None

    def __init__(self, arm, name, model, env, arm_dir, run_dir, binary, thinking, say=print, day=None, popen=None,
                 meter=None, probe=None, clock=time.time, credential=None):
        self.arm, self.name, self.model, self.env = arm, name, model, dict(env)
        self.arm_dir, self.run_dir, self.binary, self.thinking = arm_dir, run_dir, binary, thinking
        self.say, self.day, self.popen, self.meter = say, day, popen or subprocess.Popen, meter
        self.probe, self.clock = probe, clock
        rec = os.path.join(arm_dir, "records")
        os.makedirs(rec, exist_ok=True)
        self.events = open(f"{rec}/{name}-events.jsonl", "a", buffering=1)
        self.recorder = open(f"{rec}/{name}-recorder.jsonl", "a", buffering=1)
        self.stderr_path = f"{rec}/{name}-stderr.log"
        self.handle = None
        self.compactions = []
        self.answered = 0
        self.last_prompt = None
        self.last_turn = None
        self.last_error = None
        self.proc = None
        self.plock = threading.Lock()
        self.aborted = False
        red = CL.Redactor({**self.env, **(credential or {})}, [run_dir, arm_dir, os.path.expanduser("~")])
        # the client's words as they are (an error code stays readable), less the run's credential ({"GT_KEY": value}),
        # any secret of its environment, any folder of the run or the home folder, any token's shape and any e-mail
        # address
        self.redact = lambda text: CL.EMAIL.sub("<e-mail>", CL.TOKEN_SHAPE.sub("<token>", red.scrub(text or "")))

    # the process ----------------------------------------------------------------------------------------------------
    def _lines(self, argv, text, timeout):
        """Run one invocation with `text` on stdin; yield (time, parsed JSON line) as they come; then the exit code
        as self.code. Killed at `timeout` (capped at the day's end)."""
        if self.day is not None:
            timeout = self.day.timeout(timeout)
        argv = own_sandboxed(argv, self.run_dir, self.client, self.env, self.probe)
        with self.plock:      # the gate and the start as one: abort() cannot fall between them
            why = dispatch_gate(self.day, self.aborted)
            if why:
                raise NotSent(why)
            err = open(self.stderr_path, "a")
            popen_kw = dict(env=self.env, cwd=os.path.join(self.arm_dir, "work"),
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            try:
                sig = inspect.signature(self.popen)
                if "start_new_session" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    popen_kw["start_new_session"] = True
            except (TypeError, ValueError):
                popen_kw["start_new_session"] = True
            self.proc = self.popen(argv, **popen_kw)
        q = queue.Queue()

        def pump():
            for raw in iter(self.proc.stdout.readline, b""):
                q.put(raw)
            q.put(None)
        threading.Thread(target=pump, daemon=True).start()
        with self.plock:      # the gate again, as the prompt is written (Pi's is at its write): past 20:30, nothing
            why = dispatch_gate(self.day, self.aborted)
            if why:
                self._kill()
                err.close()
                raise NotSent(why)
            try:
                self.proc.stdin.write((text or "").encode())
                self.proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        deadline = self.clock() + timeout
        while True:
            try:
                raw = q.get(timeout=max(0.05, min(2.0, deadline - self.clock())))
            except queue.Empty:
                if self.clock() >= deadline:
                    self._terminate()
                    self.last_error = f"no answer within {timeout:.0f} s: stopped"
                    break
                continue
            if raw is None:
                break
            try:
                ev = json.loads(raw.decode("utf-8", "replace").strip() or "null")
            except ValueError:
                continue
            if isinstance(ev, dict):
                yield self.clock(), ev
        try:
            self.code = self.proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.code = -9
        err.close()

    def _kill(self):
        """The process started for a prompt it will never get: killed, its stdin closed unwritten."""
        p = self.proc
        pid = getattr(p, "pid", None)
        if isinstance(pid, int) and pid > 0 and hasattr(os, "killpg"):
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        try:
            p.kill()
        except OSError:
            pass
        try:
            p.stdin.close()
        except (OSError, AttributeError):
            pass
        try:
            p.wait(timeout=30)
        except Exception:  # noqa: BLE001
            pass

    def _terminate(self, wait_s=5.0):
        p = self.proc
        if p is None or p.poll() is not None:
            return
        pid = getattr(p, "pid", None)
        sent_pg = False
        if isinstance(pid, int) and pid > 0 and hasattr(os, "killpg"):
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGTERM)
                    sent_pg = True
            except (ProcessLookupError, PermissionError, OSError):
                pass
        if not sent_pg:
            try:
                p.terminate()
            except OSError:
                return
        try:
            p.wait(timeout=wait_s)
        except subprocess.TimeoutExpired:
            if sent_pg:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            try:
                p.kill()
            except OSError:
                pass
            try:
                p.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def abort(self):
        """Stop the invocation running, and every later one: from here no process of the client is started."""
        with self.plock:
            self.aborted = True
            self._terminate()

    def event(self, ev, t):
        self.events.write(event_line(ev, t) + "\n")

    def native_compaction(self, t, reason, tokens_before, usage=None):
        """A compaction the client made by itself: kept for the day (the after-compaction questions follow it) and
        written to <session>-events.jsonl as a `native_compaction` line, which the report reads as a compaction of
        the session; its cost unknown where the client gives no usage for it (`usage` null)."""
        self.compactions.append({"at": t, "reason": reason, "usage": usage, "tokensBefore": tokens_before})
        self.events.write(json.dumps({"at": round(t, 3), "type": "native_compaction", "client": self.client,
                                      "reason": reason, "tokensBefore": tokens_before, "usage": usage}) + "\n")
        self.recorded()

    def request_row(self, t_sent, t_done, model, usage, answer_type, source):
        """One request, from the client's own record, as the recorder writes one: never a body or a header's value."""
        self.recorder.write(json.dumps({"t": iso_ms(t_sent), "ev": "request", "model": model, "source": source}) + "\n")
        self.recorder.write(json.dumps({"t": iso_ms(t_done), "ev": "answer", "type": answer_type, "model": model,
                                        "usage": usage, "source": source}) + "\n")
        self.answered += 1
        self.recorder.flush()
        self.recorded()

    def stderr_tail(self):
        try:
            with open(self.stderr_path) as f:
                return self.redact(f.read()[-2000:])
        except OSError:
            return ""

    def refusal(self):
        """The client's own words when its first step was refused before any request was answered, else None."""
        if self.answered:
            return None
        words = self.redact((self.last_error or "") + "\n" + self.stderr_tail()).strip()
        return words[-1000:] if REFUSED_CREDENTIAL.search(words) else None

    def context(self):
        return {"context": self.last_prompt, "tokens": self.last_turn, "cost": None}

    def close(self):
        self._terminate()
        for f in (self.events, self.recorder):
            try:
                f.close()
            except OSError:
                pass


class ClaudeCodeSession(OwnSession):
    """Claude Code alone (arm C on Anthropic's routes): `claude -p --output-format stream-json --verbose`, the first
    step with --session-id and every later one with --resume, so one long session per scenario session, in the
    arm's CLAUDE_CONFIG_DIR. Tools allowed without a prompt (--permission-mode bypassPermissions: nobody answers one,
    and the sandbox bounds what it may write). A compact step is Claude Code's own `/compact`.

    Its requests: every assistant message of the stream, by its message id, with the usage of its last block
    (Anthropic's Messages usage: input, cache read, cache creation by lifetime, output); sent when the event before
    it arrived, answered when its last block did. Its compactions: the stream's compact_boundary. A rate_limit_event
    (the plan's meter) goes to the private meter only, as a reading when it names the weekly window."""

    client = "claude"

    def argv(self):
        sess = ["--resume", self.handle] if self.handle else ["--session-id", self.new_id()]
        return [self.binary, "-p", "--output-format", "stream-json", "--verbose", "--model", self.model,
                "--effort", self.thinking, "--permission-mode", "bypassPermissions", *sess]

    def new_id(self):
        self.pending = str(uuid.uuid4())
        return self.pending

    def meter_event(self, ev):
        info = ev.get("rate_limit_info") or {}
        u = info.get("utilization")
        if self.meter and info.get("rateLimitType") == "seven_day" and isinstance(u, (int, float)) \
                and not isinstance(u, bool):
            reset = info.get("resetsAt")
            self.meter(float(u) * 100.0, float(reset) if isinstance(reset, (int, float)) else None, "claude-code")

    def step(self, kind, text):
        prompt = "/compact" if kind == "compact" else text
        self.pending = None
        argv = self.argv()
        t_prev, first, texts, result = self.clock(), None, [], None
        cur = None
        self.last_error = None

        def _has_nonzero_usage(u):
            return isinstance(u, dict) and any(
                isinstance(u.get(k), (int, float)) and not isinstance(u.get(k), bool) and u.get(k) > 0
                for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
                          "output_tokens", "input", "cacheRead", "cacheWrite", "output")
            )

        assistant_had_usage = False
        pending_compactions = []

        def done(c, t):
            nonlocal assistant_had_usage
            if c and c["usage"]:
                assistant_had_usage = True
                self.request_row(c["sent"], t, c["model"], c["usage"], "message_stop", "claude-code stream-json")
                u = c["usage"]
                self.last_prompt = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                                     "cache_creation_input_tokens"))
        last_t = t_prev
        for t, ev in self._lines(argv, prompt, 5400):
            typ = ev.get("type")
            if typ == "rate_limit_event":
                self.meter_event(ev)
                continue
            self.event(ev, t)
            if typ == "system" and ev.get("subtype") == "init" and ev.get("session_id"):
                self.handle = ev["session_id"]
            elif typ == "system" and ev.get("subtype") == "compact_boundary":
                meta = ev.get("compact_metadata") or {}
                pending_compactions.append((t, meta.get("trigger"), meta.get("pre_tokens")))
                self.say(f"[{self.arm}/{self.name}] compaction ({meta.get('trigger')})")
            elif typ == "assistant":
                msg = ev.get("message") or {}
                if first is None:
                    first = t
                if cur is None or msg.get("id") != cur["id"]:
                    done(cur, last_t)
                    cur = {"id": msg.get("id"), "sent": t_prev, "model": msg.get("model"), "usage": None}
                if msg.get("usage"):
                    cur["usage"] = msg["usage"]
                for b in msg.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text":
                        texts.append(b.get("text", ""))
                last_t = t
            elif typ == "result":
                result = ev
                if ev.get("session_id"):
                    self.handle = ev["session_id"]
            t_prev = t
        done(cur, last_t)
        res_usage = (result or {}).get("usage")
        attach_usage = (
            res_usage
            if (kind == "compact" or pending_compactions) and not assistant_had_usage and _has_nonzero_usage(res_usage)
            else None
        )
        if pending_compactions:
            for idx, (ct, ctrig, cpre) in enumerate(pending_compactions):
                u = attach_usage if idx == len(pending_compactions) - 1 else None
                self.native_compaction(ct, ctrig, cpre, usage=u)
        elif kind == "compact" and attach_usage is not None:
            self.native_compaction(last_t, "manual", None, usage=attach_usage)
        if self.handle is None and self.answered:
            self.handle = self.pending
        if result is not None:
            self.last_turn = result.get("usage")
        ok = result is not None and not result.get("is_error") and self.code == 0
        if not ok:
            self.last_error = self.last_error or self.redact(str((result or {}).get("result") or "")
                                                             or f"exit {self.code}")
        answer = (result or {}).get("result") if isinstance((result or {}).get("result"), str) else "\n".join(texts)
        return first, answer if ok else (answer or f"ERROR {self.last_error}"), ok


class CodexSession(OwnSession):
    """The Codex CLI alone (arm C on OpenAI's routes): `codex exec --json`, the first step a new thread and every
    later one `codex exec resume <thread>`, in the arm's CODEX_HOME. Its own sandbox is off
    (--dangerously-bypass-approvals-and-sandbox): one Seatbelt sandbox cannot be applied inside another, and the run's
    sandbox-exec bounds what it may write; nobody answers an approval. `codex exec` has no /compact: a compact step is
    recorded as not sent.

    Its requests: the thread's own session file (CODEX_HOME/sessions/.../rollout-*-<thread>.jsonl), read after each
    step from where the last one ended: every token_count whose running total moved is one request, with its
    last_token_usage. The file gives no time a request was sent: a turn's first request is dated at the turn's
    task_started, each later one at the first record after the token_count before it. A request's end is its
    token_count, written once the tools it called are done. Its compactions: the session file's compacted records. The
    file's rate_limits (the plan's meter) go to the private meter only; the session file itself is never copied out of
    the work folder."""

    client = "codex"
    COMPACTED = ("compacted", "context_compacted")

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.offset = 0
        self.total = None
        self.req_start = None

    def argv(self):
        head = [self.binary, "exec"] + (["resume", self.handle] if self.handle else [])
        return head + ["--json", "--dangerously-bypass-approvals-and-sandbox", "-m", self.model, "-"]

    def rollout(self):
        if not self.handle or not re.fullmatch(r"[0-9A-Za-z-]{8,64}", str(self.handle)):
            return None
        found = sorted(glob.glob(os.path.join(own_state(self.arm_dir), "sessions", "*", "*", "*",
                                              f"rollout-*-{self.handle}.jsonl")))
        return found[-1] if found else None

    @staticmethod
    def ts(d, fallback):
        import datetime as dt
        try:
            return dt.datetime.fromisoformat(str(d.get("timestamp")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return fallback

    def read_rollout(self, t_now):
        """The requests, compactions and meter readings the thread's session file gained since the last read: read
        during the step, at each line the client prints, so that the day prices each request as it is recorded."""
        path = self.rollout()
        if not path:
            return
        with open(path, "rb") as f:
            f.seek(self.offset)
            data = f.read()
        cut = data.rfind(b"\n") + 1
        if not cut:
            return
        self.offset += cut
        start = self.req_start
        for raw in data[:cut].decode("utf-8", "replace").splitlines():
            try:
                d = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = self.ts(d, t_now)
            p = d.get("payload") if isinstance(d.get("payload"), dict) else {}
            # the turn before ends with records of its own after its last token_count: they start no request
            if start is None or p.get("type") == "task_started":
                start = t
            if d.get("type") in self.COMPACTED or p.get("type") in self.COMPACTED:
                self.native_compaction(t, "codex", None)
                self.say(f"[{self.arm}/{self.name}] compaction")
            if d.get("type") != "event_msg" or p.get("type") != "token_count":
                continue
            rl = (p.get("rate_limits") or {}).get("primary") or {}
            if self.meter and isinstance(rl.get("used_percent"), (int, float)):
                reset = rl.get("resets_at")
                self.meter(float(rl["used_percent"]), float(reset) if isinstance(reset, (int, float)) else None,
                           "codex-cli")
            info = p.get("info") or {}
            last, total = info.get("last_token_usage"), info.get("total_token_usage")
            if not isinstance(last, dict) or total == self.total:
                continue
            self.total = total
            usage = {"input_tokens": int(last.get("input_tokens") or 0),
                     "input_tokens_details": {"cached_tokens": int(last.get("cached_input_tokens") or 0),
                                              "cache_write_tokens": int(last.get("cache_write_input_tokens") or 0)},
                     "output_tokens": int(last.get("output_tokens") or 0),
                     "output_tokens_details": {"reasoning_tokens": int(last.get("reasoning_output_tokens") or 0)}}
            self.last_prompt = usage["input_tokens"]
            sent, self.req_start, start = start, None, None
            self.request_row(sent, t, self.model, usage, "response.completed", "codex-cli session file")
        self.req_start = start

    def step(self, kind, text):
        if kind == "compact":
            raise NotSent("codex exec has no compact command")
        first, texts, ok, failure = None, [], False, None
        self.last_error = None
        for t, ev in self._lines(self.argv(), text, 5400):
            typ = ev.get("type") or ""
            if typ == "item.updated":
                continue
            self.event(ev, t)
            try:
                self.read_rollout(t)
            except OSError:
                pass
            if typ == "thread.started" and ev.get("thread_id"):
                self.handle = ev["thread_id"]
            elif typ.startswith("item."):
                first = first or t
                item = ev.get("item") or {}
                if typ == "item.completed" and item.get("type") == "agent_message":
                    texts.append(item.get("text", ""))
            elif typ == "turn.completed":
                ok = True
                self.last_turn = ev.get("usage")
            elif typ in ("turn.failed", "error"):
                e = ev.get("error")
                msg = str((e or {}).get("message") if isinstance(e, dict) else ev.get("message") or e)
                if msg not in (failure or ""):
                    failure = ((failure or "") + " " + msg).strip()
        try:
            self.read_rollout(self.clock())
        except OSError as e:
            self.say(f"[{self.arm}/{self.name}] the session file could not be read ({type(e).__name__})")
        ok = ok and not failure and self.code == 0
        if not ok:
            self.last_error = self.redact((failure or "").strip() or f"exit {self.code}")
        return first, "\n".join(texts) if ok else ("\n".join(texts) or f"ERROR {self.last_error}"), ok


def own_session_class(route):
    return ClaudeCodeSession if OWN_CLIENT.get(route) == "claude" else CodexSession


def pi_model(arm_profile, route, model):
    """The model as Pi names it: provimux/<model> through Provimux, else <provider>/<model>."""
    if arm_profile.get("through") == "provimux":
        return f"provimux/{model}"
    return f"{H.PI_PROVIDER[route]}/{model}"


def arm_env(arm_dir, profile, tools_bin, gateway=None):
    """The environment of an arm's Pi: base_env, plus the scratch gateway's address and client key on an arm through
    Provimux. The run's credential is never in it: a direct arm has it in Pi's auth.json."""
    env = base_env(arm_dir, tools_bin)
    if not is_direct(profile):
        env.update(PROVIMUX_BASE_URL=gateway.base_url, PROVIMUX_API_KEY=gateway.key, PROVIMUX_FAST="false")
    return env


class StackGateway(P.Gateway):
    """parity's scratch gateway with Provimux's own defaults for the model lists (KP is the owner's stack): parity
    turns live and published lists off; here they stay on, so Provimux has providers.dev's values."""

    def config_text(self):
        t = super().config_text()
        return t.replace("  live-lists: false\n", "").replace("  published-lists: false\n", "")


def scratch_gateway(run_dir, route, credential, binary, port=None, login=None):
    """Provimux as released on a port from 18500 to 18599 (never 8317 or 8787), in the run's folder, holding the
    run's one credential, with its own model lists on (harness/parity.py's `Gateway`): a key as its route's upstream;
    a subscription's login as one credential file with no refresh token (harness/handoff.py's gateway_credential).
    Not started here."""
    port = P.check_port(port if port is not None else P.free_port())
    gw_dir = os.path.join(run_dir, "KP", "gw")
    if route in P.LOGIN_CLIENT and route in OWN_CLIENT:
        if login is None:
            raise SystemExit(f"the scratch gateway of {route} needs the login")
        import handoff as H
        os.makedirs(gw_dir, mode=0o700, exist_ok=True)
        return StackGateway(gw_dir, port, settings=None, binary=binary,
                            credential=lambda folder: H.gateway_credential(login, folder))
    if route not in P.KEY_UPSTREAM:
        raise SystemExit(f"the scratch gateway holds no credential of route {route} yet")
    group, base = P.KEY_UPSTREAM[route]
    os.makedirs(gw_dir, mode=0o700, exist_ok=True)
    return StackGateway(gw_dir, port, settings=None, binary=binary, upstream_key=(group, base, credential["GT_KEY"]))


# A plan's meter as an answer's header shows it (the Claude plan's anthropic-ratelimit-unified-*, the Codex plan's
# x-codex-*, any overage or credits header): never published (the owner, 2026-12-02). The recorder keeps limit
# headers' values; the public copy drops these, and the runner reads them into its private records instead.
METER_HEADER = re.compile(r"unified|x-codex-|overage|credit|usage|plan|quota|limit|retry", re.I)
METER_EVENTS = ("rate_limit_event",)


# A plan's quota, wherever it shows (a header, a client's refusal, a settings file): a field by its name, dropped
# whole; a header written into a text with its value, the value cut; a weekly usage figure in words, the figure cut.
QUOTA_KEY = re.compile(r"^x-quota-|ratelimit|rate_limit|utilization|used_percent|weekly_usage|plan_usage", re.I)
QUOTA_IN_TEXT = re.compile(r"((?:[\w-]*quota[\w-]*|[\w-]*ratelimit[\w-]*|[\w-]*-limit[\w-]*|limit-[\w-]+|retry-[\w-]+"
                           r"|rate_limit_info|rate_limits|utilization"
                           r"|used_percent|x-codex-[\w-]+)\\?\"?\s*[:=]\s*)(\{[^{}]*\}|\\?\"[^\"\\]*\\?\"|[^\s,;}\]]+)", re.I)
WEEKLY_FIGURE = re.compile(r"\d+(?:\.\d+)?\s*%(?=[^.\n%]{0,60}\bweek)|(?<=week)([^.\n%]{0,60}?)\d+(?:\.\d+)?\s*%", re.I)
# The owner's home folder: any /Users/<name> or /home/<name>, and $HOME's own value
HOME_IN_TEXT = re.compile(r"/(?:Users|home)/[A-Za-z0-9._-]+")
# An e-mail address (a git author's, in an answer), by the secret scan's own pattern. The scan reads the file as it is
# written, where JSON's escape of a line break or of a non-ASCII character ends in a letter or a digit (\n, \u00e9)
# and passes for an address's first part: a "@name.word" right after such a character is cut too.
EMAIL_IN_TEXT = re.compile(r"(?:[\w.%+-]+|(?<=[^ -~]))@" + SS.EMAIL.pattern.partition("@")[2])
# Neutral / already-hashed identifiers (matching harness/parity_upstream.py and harness/codex_cache_ab.py)
SHA12_RE = re.compile(r"^sha12:[0-9a-f]{12}$")
NEUTRAL_ACCOUNT_RE = re.compile(r"^[a-z]+(-[a-z0-9]+)*-\d+$")
RAW_ACCOUNT_ID = re.compile(r"\b[as]\.[a-z0-9]{12,}\b")


def sha12(value):
    """Deterministic short SHA-256 tag matching harness/parity_upstream.py and harness/codex_cache_ab.py."""
    return "sha12:" + hashlib.sha256(str(value).encode()).hexdigest()[:12]


def public_account(value):
    """Scrub a raw gateway/provider account id to a deterministic sha12 tag unless already hashed or neutral."""
    if not isinstance(value, str) or not value:
        return value
    if SHA12_RE.match(value) or NEUTRAL_ACCOUNT_RE.match(value):
        return value
    return sha12(value)


def public_response_id(value):
    """Scrub a raw provider response id (e.g. OpenAI resp_...) to a deterministic sha12 tag."""
    if not isinstance(value, str) or not value or SHA12_RE.match(value):
        return value
    return sha12(value)


def public_text(text, home=None):
    """A text as it may be published: no home folder's path (it names the owner), no e-mail address, no plan's quota
    figure, and every identifier the secret scan refuses (the provider's: a response, an item, an account; a client's
    session) as its sha12 tag."""
    if not isinstance(text, str) or not text:
        return text
    home = os.path.expanduser("~") if home is None else home
    if home and len(home) > 1:
        text = text.replace(home, "<home>")
    text = HOME_IN_TEXT.sub("<home>", text)
    text = QUOTA_IN_TEXT.sub(lambda m: m.group(1) + "<quota>", text)
    for identifier in (SS.PROVIDER_ID, SS.SESSION_ID):
        text = identifier.sub(lambda m: sha12(m.group(0)), text)
    text = EMAIL_IN_TEXT.sub("<email>", text)
    return WEEKLY_FIGURE.sub(lambda m: (m.group(1) or "") + "<quota>", text)


def public_value(v, home=None):
    """A JSON value as it may be published: every field of a plan's quota dropped (QUOTA_KEY) at any depth, and every
    string through public_text."""
    if isinstance(v, dict):
        return {public_text(k, home): public_value(x, home) for k, x in v.items() if not QUOTA_KEY.search(str(k))}
    if isinstance(v, list):
        return [public_value(x, home) for x in v]
    return public_text(v, home) if isinstance(v, str) else v


def public_line(line, home=None):
    """One line of a raw .jsonl file as it may be published: without any header of a plan's meter in `limit_headers`
    (and its name in `header_names`, kept), without any field of a plan's quota anywhere (QUOTA_KEY: a header, a
    client's refusal, a setting), without the home folder's path, an e-mail address, a quota figure or a raw identifier
    (the provider's, a session's) in any text or field name (answers, tool results, logs, errors, the items a usage
    attributes tokens to), and None for an event that is a meter reading (Claude Code's rate_limit_event). A line that
    is not JSON passes through public_text."""
    try:
        d = json.loads(line)
    except ValueError:
        return public_text(line.rstrip("\n"), home)
    if not isinstance(d, dict):
        return json.dumps(public_value(d, home))
    if d.get("type") in METER_EVENTS:
        return None
    lim = d.get("limit_headers")
    if isinstance(lim, dict):
        d["limit_headers"] = {k: v for k, v in lim.items() if not METER_HEADER.search(k)}
    for k in ("account", "provimux_account"):
        if isinstance(d.get(k), str):
            d[k] = public_account(d[k])
    if isinstance(d.get("response_id"), str):
        d["response_id"] = public_response_id(d["response_id"])
    if d.get("ev") == "error" and "text" in d:      # the recorder's error frame: its category, never its words
        d["text"] = WS.public_failure(d["text"])
    kept = public_value(d, home)
    out = line.rstrip("\n") if kept == json.loads(line) else json.dumps(kept)
    if RAW_ACCOUNT_ID.search(out):
        out = RAW_ACCOUNT_ID.sub(lambda m: sha12(m.group(0)), out)
    return out


# The client's events as published: what the report reads (the compactions, a command the client refused) and
# nothing else, a refusal by its category (Pi's own "Nothing to compact" as it is). No message, no tool output, no
# notice, no provider's words.
EVENT_KEEP_PUBLIC = {"compaction_start": ("at", "type", "reason"),
                     "compaction_end": ("at", "type", "reason", "aborted", "willRetry", "errorMessage", "result"),
                     "native_compaction": ("at", "type", "client", "reason", "tokensBefore", "usage"),
                     "response": ("at", "type", "command", "success", "error")}


def public_event(line, home=None):
    """One line of <session>-events.jsonl as it may be published, or None (EVENT_KEEP_PUBLIC)."""
    try:
        e = json.loads(line)
    except ValueError:
        return None
    if not isinstance(e, dict) or e.get("type") not in EVENT_KEEP_PUBLIC:
        return None
    if e["type"] == "response" and e.get("success") is not False:
        return None
    row = {k: e[k] for k in EVENT_KEEP_PUBLIC[e["type"]] if k in e}
    if isinstance(row.get("result"), dict):
        row["result"] = {k: row["result"][k] for k in ("tokensBefore", "estimatedTokensAfter", "usage")
                         if k in row["result"]}
    for k in ("error", "errorMessage"):
        if row.get(k) is not None:
            row[k] = WS.public_refusal(row[k])
    return json.dumps(public_value(row, home))


def copy_jsonl_public(src, dest, line_of=None):
    with open(src) as f, open(dest, "w") as out:
        for line in f:
            if not line.strip():
                continue
            kept = (line_of or public_line)(line)
            if kept is not None:
                out.write(kept.rstrip("\n") + "\n")


def copy_text_public(src, dest):
    """A raw file as it may be published: JSON through public_value, any other text through public_text."""
    with open(src, errors="replace") as f:
        text = f.read()
    try:
        doc = json.loads(text)
        kept = public_value(doc)
        out = text if kept == doc else json.dumps(kept, indent=2, ensure_ascii=False) + "\n"
    except ValueError:
        out = public_text(text)
    if out == text:
        shutil.copy2(src, dest)      # as written: its sha256 stays the one the manifest names
        return
    with open(dest, "w") as f:
        f.write(out)


def meter_readings(path, header):
    """[(time, reading, reset_at)] of a recorder file's answers that carry the plan's meter header (parity's Meter
    reads it: a used percent, or a utilization as a fraction of 1). For the private records only."""
    if not header or not os.path.exists(path):
        return []
    import datetime as dt
    m = P.Meter("x", {}, None, None, header=header)
    out = []
    with open(path) as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            lim = d.get("limit_headers") if isinstance(d, dict) else None
            if not lim:
                continue
            try:
                t = dt.datetime.fromisoformat(str(d.get("t")).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            v, reset = m.read(lim, t)
            if v is not None:
                out.append((t, v, reset))
    return out


def copy_public(arm_dir, dest):
    """The arm's raw files that are published (section 3.5): steps, the recorder's and the client's events, the
    settings and their checks, the extension's log; arm C's settings file from its state folder. Never a session
    file, never models.json, never a login; no reading of a plan's meter (public_line)."""
    os.makedirs(dest, exist_ok=True)
    rec = os.path.join(arm_dir, "records")
    for f in sorted(os.listdir(rec)):
        if f.endswith("-events.jsonl"):
            copy_jsonl_public(os.path.join(rec, f), os.path.join(dest, f), public_event)
        elif f.endswith(".jsonl"):
            copy_jsonl_public(os.path.join(rec, f), os.path.join(dest, f))
    agent = os.path.join(arm_dir, "agent")
    if os.path.isdir(agent):
        for f in sorted(os.listdir(agent)):
            if f == "settings.json":
                copy_text_public(os.path.join(agent, f), os.path.join(dest, f))
            elif f.endswith(".jsonl"):     # the extension's own log
                copy_jsonl_public(os.path.join(agent, f), os.path.join(dest, f))
    state = own_state(arm_dir)
    for f in OWN_SETTINGS_FILE.values():
        if os.path.isfile(os.path.join(state, f)):
            copy_text_public(os.path.join(state, f), os.path.join(dest, f))
