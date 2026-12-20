"""Guard the recorders and Pi observer against bridge drift.

Set PI_PROVIMUX_PATH and/or PI_CACHE_KEEPER_PATH to check sibling package roots.
Each supplied path must contain a compatible bridge. Neither is required standalone.
"""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "harness"))
import parity_preflight as F
import standin_tools as T


class RecorderSync(unittest.TestCase):
    def test_one_bridge_contract(self):
        self.assertTrue(F.has_recorder_bridge_v5(ROOT / "harness"))
        observer = (ROOT / "e2e/src/harness/pi-session.ts").read_text()
        self.assertIn(f'BRIDGE_CHANNEL = "{F.EXPECTED_BRIDGE_CHANNEL}"', observer)
        self.assertIn(f'BRIDGE_VERSION = {F.EXPECTED_BRIDGE_VERSION};', observer)
        retired = re.compile(r"(?:provimux:bridge:|pi-provimux\.runtime\.)v[0-4]\b")
        for root in ("test", "harness", "e2e/src", "e2e/tests", "e2e/scripts"):
            for path in (ROOT / root).rglob("*"):
                if path.suffix in (".ts", ".mjs", ".py"):
                    self.assertIsNone(retired.search(path.read_text()), path)

    def test_extension_contracts(self):
        for variable, check in (("PI_PROVIMUX_PATH", F.has_bridge_v5_host),
                                ("PI_CACHE_KEEPER_PATH", F.has_bridge_v5_client)):
            if variable in os.environ:
                root = os.environ[variable]
                with self.subTest(variable=variable):
                    self.assertTrue(root and check(root), f"{variable}={root!r} missing or incompatible with bridge v5")

        for package, file, old, new, check in (
            ("pi-provimux", "extensions/bridge-contract.ts", "v5", "v6", F.has_bridge_v5_host),
            ("pi-provimux", "extensions/runtime.ts", "v5", "v4", F.has_bridge_v5_host),
            ("pi-cache-keeper", "bridge-contract.ts", "VERSION = 5", "VERSION = 6", F.has_bridge_v5_client),
        ):
            with self.subTest(package=package, file=file):
                root = Path(T.pi_extension(self, package))
                self.assertTrue(check(root))
                path = root / file
                path.write_text(path.read_text().replace(old, new))
                self.assertFalse(check(root))

    def test_retired_channel_alongside_current_host_is_rejected(self):
        ext = Path(T.pi_extension(self))
        self.assertTrue(F.has_bridge_v5_host(ext))
        (ext / "extensions/old.ts").write_text(F.EXPECTED_BRIDGE_CHANNEL.replace("v5", "v4"))
        self.assertFalse(F.has_bridge_v5_host(ext))

    def test_both_recorders_forward_bridge_and_runtime_receipts(self):
        for recorder in ("parity_recorder.ts", "codex_cache_ab_recorder.ts"):
            with self.subTest(recorder=recorder), tempfile.TemporaryDirectory() as tmp:
                env = {"PATH": os.environ["PATH"], "HOME": tmp, "PI_CODING_AGENT_DIR": tmp,
                       "GT_RECORD": str(Path(tmp) / "record.jsonl")}
                subprocess.run(["node", "--input-type=module", "-e", r"""
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
const { default: register } = await import("./harness/" + process.argv[1]);
const hooks = new Map();
const agentDir = process.env.PI_CODING_AGENT_DIR;
let receive;
register({
  agentDir,
  on(name, fn) { hooks.set(name, fn); },
  events: {
    on() { return () => {}; },
    emit(channel, event) {
      if (channel !== "provimux:bridge:v5" || event.version !== 5 || event.kind !== "discover") return;
      event.reply({agentDir, version: 5, onConfirmedTurnOutcome(fn) {
        receive = fn;
        return () => { receive = undefined; };
      }});
    }
  }
});
const receipts = () => readFileSync(process.env.GT_RECORD, "utf8").trim().split("\n")
  .map(line => JSON.parse(line)).filter(row => row.ev === "receipt").map(row => row.provimux_account);
assert.equal(typeof receive, "function");
const receipt = {account: "bridge", attempt_id: "one"};
receive({kind: "attributed", receipt});
assert.deepEqual(receipts(), ["bridge"]);
const key = Symbol();
globalThis[Symbol.for("pi-provimux.runtime.v5")] = {confirmedAttemptKey: key};
const end = receipt => hooks.get("message_end")({message: {role: "assistant", [key]: {receipt}}});
end(receipt);
end({account: "runtime", attempt_id: "two"});
assert.deepEqual(receipts(), ["bridge", "runtime"]);
hooks.get("session_shutdown")();
assert.equal(receive, undefined);
""", recorder], cwd=ROOT, env=env, check=True)

    def test_bounded_dedup_scope_and_shutdown(self):
        subprocess.run(["node", "--input-type=module", "-e", """
import assert from "node:assert/strict";
import { attachProvimuxBridgeRecorder as attach } from "./harness/provimux_bridge_recorder.ts";
let receive, discover, releases = 0;
const seen = [];
const agentDir = process.cwd();
const pi = {agentDir, on() {}, events: {
  on() { return () => releases++; },
  emit(_, event) { discover = event; }
}};
const recorder = attach(pi, account => seen.push(account));
const bridge = {version: 5, agentDir, onConfirmedTurnOutcome(fn) { receive = fn; return () => releases++; }};
for (const change of [{agentDir: "/"}, {instanceScope:"other"}, {version:4}]) {
  discover.reply({...bridge, ...change});
  assert.equal(receive, undefined);
}
discover.reply(bridge);
const send = id => receive({kind:"attributed", receipt:{account:"test", attempt_id:String(id)}});
for (let i=0; i<256; ++i) send(i);
send(0);
assert.equal(seen.length,256);
send(256);
send(0);
assert.equal(seen.length,258);
recorder.dispose();
send(257);
assert.equal(releases,2);
assert.equal(seen.length,258);
"""], cwd=ROOT, check=True)
