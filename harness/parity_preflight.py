"""Static Pi extension compatibility, version reporting and local-only receipt checks."""
import json
import os
from pathlib import Path
import re
import subprocess

import ports

HERE = Path(__file__).resolve().parent
EXPECTED_BRIDGE_VERSION = 5
EXPECTED_BRIDGE_CHANNEL = "provimux:bridge:v5"
EXPECTED_RUNTIME_SYMBOL = "pi-provimux.runtime.v5"
MIN_PROVIMUX_EXT_VERSION = (105, 1, 8)
MIN_KEEPER_EXT_VERSION = (0, 15, 0)
GATEWAY_ARMS = ("gw", "session", "session-keepwarm")

# The window's `versions` line (docs/cache-parity.md, "The versions of a window"): the version number of every client
# its arms run, never empty, so that the builder can say what sent each arm's requests (scripts/build_observed.py,
# PARITY_NEEDS). The vendor's client by the key below; Pi, pi-provimux, pi-cache-keeper and Provimux by theirs.
OWN_VERSION_KEY = {"claude-code": "claude_code", "codex-cli": "codex_cli", "devin-cli": "devin_cli",
                   "muse-code": "muse_code"}
VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)+(?:-[A-Za-z]+\.\d+|-R\d+(?:\.\d+)*)?")


def version_number(text):
    """The first version number in a client's own text (`1.7.0`, `0.172.0 (Codex CLI)`, `8.1.8-pmx.4`): the number
    alone, never the text; None when it holds none."""
    m = VERSION_NUMBER.search(text or "")
    return m.group(0) if m else None


PI_AGENT_DIR = os.path.join(os.path.expanduser("~"), ".pi", "agent")
INSTALLED_EXTENSION = os.path.join(PI_AGENT_DIR, "npm", "node_modules", "pi-provimux")


def package_manifest(folder):
    try:
        with open(os.path.join(folder, "package.json")) as f:
            package = json.load(f)
        return package if isinstance(package, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def has_v3_reader(folder, subdir=("extensions", "readings")):
    """Verify the published endpoint and the client's default without executing extension code."""
    directory = Path(folder).joinpath(*subdir)
    try:
        sources = {p.name: p.read_text(encoding="utf-8") for p in directory.glob("*.ts")}
    except (OSError, UnicodeError):
        return False
    if any(re.search(r"/api/v2\b|\bPROVIDERS_DEV_V2_API\b", text) for text in sources.values()):
        return False
    endpoint = r"""(?m)^\s*export\s+const\s+PROVIDERS_DEV_V3_API\s*=\s*["']https://providers\.dev/api/v3["']"""
    default = r"(?m)^\s*baseUrl:\s*\(?options\.baseUrl\s*\?\?\s*PROVIDERS_DEV_V3_API\b"
    return bool(re.search(endpoint, sources.get("cache.ts", "")) and re.search(default, sources.get("client.ts", "")))


def _source(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _bridge(source):
    return bool(re.search(rf"""(?m)^export const PROVIMUX_BRIDGE_CHANNEL\s*=\s*["']{EXPECTED_BRIDGE_CHANNEL}["']""", source)
                and re.search(rf"(?m)^export const PROVIMUX_BRIDGE_VERSION\s*=\s*{EXPECTED_BRIDGE_VERSION}\b", source))


def _runtime(source):
    return bool(re.search(rf"""(?m)^(?:export )?const \w+\s*=\s*Symbol\.for\(["']{re.escape(EXPECTED_RUNTIME_SYMBOL)}["']\)""", source))


def has_bridge_v5_host(folder):
    root = Path(folder) / "extensions"
    return (_bridge(_source(root / "bridge-contract.ts")) and _runtime(_source(root / "runtime.ts"))
            and not any(re.search(r"(?:provimux:bridge:|pi-provimux\.runtime\.)v[0-4]\b", _source(p))
                        for p in root.glob("*.ts")))


def has_bridge_v5_client(folder):
    root = Path(folder)
    contract = root / "src" / "bridge-contract.ts"
    if not contract.exists():
        contract = root / "bridge-contract.ts"
    return _bridge(_source(contract))


def has_recorder_bridge_v5(here):
    helper = _source(Path(here) / "provimux_bridge_recorder.ts")
    return (_bridge(helper) and _runtime(helper)
            and all('import { attachProvimuxBridgeRecorder } from "./provimux_bridge_recorder.ts"' in _source(Path(here) / name)
                    for name in ("parity_recorder.ts", "codex_cache_ab_recorder.ts")))


def _compatible(package, name, minimum, folder):
    version = package.get("version")
    if package.get("name") != name or not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return False
    # Candidate checkouts can carry the previous release number until packaging.
    return (tuple(map(int, version.split("."))) >= minimum or
            (version == {"pi-provimux": "105.1.7", "pi-cache-keeper": "0.14.0"}[name]
             and (Path(folder) / ".git").exists()))


def require_v3_extension(folder, *, suggested=None):
    package = package_manifest(folder)
    if (_compatible(package, "pi-provimux", MIN_PROVIMUX_EXT_VERSION, folder) and has_v3_reader(folder)
            and has_bridge_v5_host(folder) and has_recorder_bridge_v5(HERE)):
        return package["version"]
    raise SystemExit(f"--extension {folder}: found {package.get('version') or 'no usable package.json version'}. "
                     "Require pi-provimux >= 105.1.8 with a V3 readings client and bridge v5 recorders. "
                     f"Try --extension {suggested or INSTALLED_EXTENSION}")


def require_session_keeper(folder):
    package = package_manifest(folder)
    if (_compatible(package, "pi-cache-keeper", MIN_KEEPER_EXT_VERSION, folder)
            and has_v3_reader(folder, ("readings",)) and has_bridge_v5_client(folder)):
        return package["version"]
    raise SystemExit(f"--cache-keeper {folder}: require pi-cache-keeper >= 0.15.0 with V3 readings and bridge v5")


def package_version(folder):
    """An extension's version, from its package.json; None when it has none."""
    return version_number(str(package_manifest(folder).get("version") or ""))


def pi_version(scratch, run=None, sandbox_profile_fn=None):
    """Pi's version (`pi --version`), run as the Pi arms run it: offline, its home and agent folder in the scratch
    folder."""
    if sandbox_profile_fn is None:
        from parity import sandbox_profile as sandbox_profile_fn
    run = run or subprocess.run
    agent = os.path.join(scratch, "agent-version")
    for d in (agent, os.path.join(scratch, "home"), os.path.join(scratch, "tmp")):
        os.makedirs(d, mode=0o700, exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    env.update(HOME=os.path.join(scratch, "home"), TMPDIR=os.path.join(scratch, "tmp"), PI_CODING_AGENT_DIR=agent,
               PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1")
    argv = ports.sandboxed(["pi", "--version"], sandbox_profile_fn(scratch), "pi --version")
    try:
        p = run(argv, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return version_number((p.stdout or "") + "\n" + (p.stderr or "")) if p.returncode == 0 else None


def window_versions(arms, drivers, extension, cache_keeper, provimux, scratch, pi=None):
    """{key: version number} of every client the window's arms run: `pi` (Pi's arms and the long session), the
    vendor's client (`own`), `pi_provimux` and `provimux` (the arms through the scratch gateway), `pi_cache_keeper`
    (the long session). Refused (SystemExit) when any of them is empty: a window that cannot say what sent its
    requests sends nothing. `provimux`: the scratch gateway's {"version", "commit"} (provimux_version). `pi`: a
    stand-in for pi_version (the tests)."""
    out = {}
    if any(a in ("pi", "gw") or a.startswith("session") for a in arms):
        out["pi"] = (pi or pi_version)(scratch)
    if "own" in arms:
        d = drivers["own"]
        out[OWN_VERSION_KEY[d.client]] = d.version()
    if any(a in GATEWAY_ARMS for a in arms):
        out["pi_provimux"] = package_version(extension)
        out["provimux"] = version_number((provimux or {}).get("version"))
    if any(a.startswith("session") for a in arms):
        out["pi_cache_keeper"] = package_version(cache_keeper)
    empty = sorted(k for k, v in out.items() if not v)
    if empty:
        raise SystemExit(f"--go: no version of {', '.join(empty)}: a window records every client's version "
                         "(its `versions` line) or sends nothing")
    return out


def provimux_version(binary, scratch=None):
    """The scratch gateway's Provimux, as its binary names itself (`-version` prints the version line, then refuses
    the flag): {"version", "commit"}, or None when it says neither."""
    env = {k: v for k, v in os.environ.items() if k != "GT_KEY"}
    if scratch:
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=scratch, TMPDIR=scratch, WRITABLE_PATH=scratch)
    try:
        p = subprocess.run([binary, "-version"], env=env, cwd=scratch, capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"Provimux Version: (\S+).*?Commit: ([0-9a-f]+)", p.stdout + p.stderr)
    return {"version": m.group(1), "commit": m.group(2)} if m else None


GEMINI_SETTINGS = "routing:\n  retry:\n    request-retry: 0\nrequests:\n  streaming:\n    bootstrap-retries: 0\n"


def gemini_model_settings(model):
    return ["      fixed-models: true", "      models:", f"        - name: {json.dumps(model)}",
            "          thinking:", '            levels: ["low"]']


def _loopback(port):
    # Seatbelt accepts the literal localhost for a loopback-only destination.
    return f'(deny network-outbound)(allow network-outbound (remote ip "localhost:{ports.check_port(port)}"))'


def _loopback_account(gateway, model):
    import urllib.request
    from parity_upstream import RECEIPT_ACCOUNT_RE
    headers = {"Authorization": "Bearer " + gateway.key, "X-Provimux-Protocol": "3"}
    with ports.open_url(urllib.request.Request(gateway.base_url + "/v1/models", headers=headers), timeout=5) as r:
        catalog = json.load(r)
    row, = catalog["data"]
    account, = row["accounts"]
    forecast = account["forecast"]
    # A local upstream has no official billing identity. Never relax the real route's forecast check.
    if (catalog["gateway_protocol"] != 3 or row["id"] != model or account["host"] != "127.0.0.1"
            or account["provider"] != "gemini" or account["kind"] != "apikey"
            or forecast["model"] != model or not RECEIPT_ACCOUNT_RE.fullmatch(forecast["account"])):
        raise SystemExit("Local bridge preflight: invalid gateway forecast")
    return forecast["account"]


def _recorded_turn(path, account, model):
    if not path.is_file():
        raise SystemExit("Local bridge preflight: Pi produced no recording")
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]

    def one(name):
        matches = [r for r in rows if r.get("ev") == name]
        if len(matches) != 1:
            raise SystemExit(f"Local bridge preflight: expected one {name}, saw {len(matches)}")
        return matches[0]

    request, response, answer, receipt = map(one, ("request", "response", "answer", "receipt"))
    if (request["effort"] != "low" or request["model"] != model or response["status"] != 200
            or response["account"] is not None or answer["type"] != "response.completed" or answer["model"] != model
            or answer["usage"]["input_tokens_details"]["cached_tokens"] != 80 or receipt["provimux_account"] != account
            or any(r["ev"] in ("error", "blocked") for r in rows)):
        raise SystemExit("Local bridge preflight: incomplete or conflicting recorder evidence")
    return request["model"], answer["model"]


def run_cli_bridge_preflight(extension, provimux_binary, model, *, recorder="parity_recorder.ts", verify=None,
                              responses_path=None):
    """Run the selected builds with a fake key. Each child may contact only its one loopback peer."""
    from http.server import ThreadingHTTPServer
    from tempfile import TemporaryDirectory
    from threading import Thread
    from types import SimpleNamespace
    from parity_loopback import google_stub
    import parity as W
    import parity_upstream as U
    import secrets

    ports.require_mac("local bridge preflight")
    if responses_path not in (None, "/v1/responses", "/backend-api/codex/responses"):
        raise ValueError("Invalid local Responses path")
    posts = []
    with TemporaryDirectory(prefix="gt-bridge-") as scratch, ThreadingHTTPServer(
            ("127.0.0.1", W.free_port()), google_stub(model, posts)) as upstream:
        origin = f"http://127.0.0.1:{upstream.server_port}"

        class LocalGateway(W.Gateway):
            sandbox_rules = _loopback(upstream.server_port)

            def model_settings(self):
                return gemini_model_settings(model)

            def up(self):
                return self._start()

        gateway = LocalGateway(scratch, W.free_port(), settings=GEMINI_SETTINGS, binary=provimux_binary,
                               upstream_key=("gemini", origin, "fake-gemini-preflight-key"), wait_s=15)
        worker = Thread(target=upstream.serve_forever, daemon=True)
        worker.start()
        try:
            gateway.up()
            account = _loopback_account(gateway, model)
            gateway.c3_account = "gw:" + W.h12(account)
            upstream.gateway = gateway.base_url
            upstream.responses_path = responses_path
            proxy = SimpleNamespace(base_url=origin, key=gateway.key)
            driver = W.PiDriver("gw", "loopback", model, "low", scratch, {}, proxy,
                                str(Path(extension).resolve()), max_calls=1)
            driver.sandbox_rules = _loopback(upstream.server_port)
            driver.recorder = recorder
            sid = f"gt-{secrets.token_hex(4)}-gw-real-900s-r1"
            folder = Path(gateway.dir) / "writable"
            requests = []
            for n, role in enumerate(("prime", "check"), 1):
                result = driver.prime(sid, 100, timeout=60) if n == 1 else driver.check(sid, None, timeout=60)
                record = Path(scratch, "records", f"{sid}-{n:03d}-{role}.jsonl")
                requested, answered = _recorded_turn(record, account, model)
                logs = U.read_logs(folder)
                if (posts != [True] * n or len(logs) != n or not result["ok"] or result.get("stop")
                        or result["account"] != gateway.c3_account or result["usage"]["input"] != 120
                        or logs[-1]["response"].get("account") != account or logs[-1]["response"].get("account_error")
                        or len(logs[-1]["upstream"]) != 1 or logs[-1]["websocket"]):
                    raise SystemExit(f"Local bridge preflight: {role} did not confirm one gateway turn")
                requests.append(dict(result, arm="gw", sample=sid, role=role, requested_model=requested, answer_model=answered))
                if verify:
                    verify(folder, requests, model, gateway.c3_account, origin)
            return [log["client"]["url"] for log in logs]
        finally:
            upstream.shutdown()
            worker.join()
            gateway.down()
