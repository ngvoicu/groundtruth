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
import inspect  # noqa: F401  (the imports marked F401: names of this module, for its readers)
import json
import os
import queue  # noqa: F401
import re
import shutil
import signal  # noqa: F401
import subprocess
import sys
import tarfile
import threading  # noqa: F401
import time  # noqa: F401
import urllib.error
import urllib.parse
import urllib.request
import uuid  # noqa: F401

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import clients as CL  # noqa: E402,F401
import handoff as H  # noqa: E402
import parity as P  # noqa: E402
import ports as PT  # noqa: E402,F401
import scan_secrets as SS  # noqa: E402
import workday_schema as WS  # noqa: E402
import workday_sessions as _sessions  # noqa: E402
from workday_pins import (AGENT_LOADS, CLIENT_ID, CLIENT_PACKAGE, EXACT, LEVEL_KEY, LOADS,  # noqa: E402
                          MAX_RELEASE_REDIRECTS, NPM_SOURCE, OWN_CLIENT, PI_PACKAGE, PROVIMUX_REPO, PROVIMUX_TAG, Pin,
                          REDIRECT_CODES, RELEASE_HOSTS, _check_release_url, _off_only, agent_loads_problems,
                          client_version_problem, download_release_asset, github_releases, levels_problem,
                          loads_problems, not_exact, npm_lock_integrity, npm_view, pins_problems, platform_asset,
                          resolve_npm, resolve_provimux, sha256_file)
from workday_sessions import (EVENT_KEEP, EVENT_MAX, NotSent, OwnSession, REFUSED_CREDENTIAL, Session,  # noqa: E402
                              dispatch_gate, event_line, format_exit_status, iso_ms, own_sandboxed, own_state,
                              sandbox_profile, sandboxed)

BUILT_ARMS = ("A", "N", "K", "KP", "C")
RECORDER = os.path.join(HERE, "parity_recorder.ts")
RECORDER_HELPERS = (os.path.join(HERE, "provimux_bridge_recorder.ts"),)


class PiSession(_sessions.PiSession):
    """Pi in RPC mode (workday_sessions.PiSession), started under this module's `sandboxed`."""

    def sandboxed(self, argv, run_dir):
        return sandboxed(argv, run_dir)


class _OwnSandbox:
    """The vendor's own client, started under this module's `own_sandboxed`."""

    def sandboxed(self, argv):
        return own_sandboxed(argv, self.run_dir, self.client, self.env, self.probe)


class ClaudeCodeSession(_OwnSandbox, _sessions.ClaudeCodeSession):
    """workday_sessions.ClaudeCodeSession, started under this module's `own_sandboxed`."""


class CodexSession(_OwnSandbox, _sessions.CodexSession):
    """workday_sessions.CodexSession, started under this module's `own_sandboxed`."""


def own_session_class(route):
    return ClaudeCodeSession if OWN_CLIENT.get(route) == "claude" else CodexSession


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


# --- the arm's folders, installs and settings (section 3.7, from run 1's setup.py) ---------------------------------

def install_recorder(run_dir):
    """Copy the recorder extension and its sibling helper modules into run_dir so relative imports resolve outside
    harness/."""
    dest = os.path.join(run_dir, "recorder.ts")
    shutil.copy2(RECORDER, dest)
    for helper in RECORDER_HELPERS:
        shutil.copy2(helper, os.path.join(run_dir, os.path.basename(helper)))
    return dest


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
