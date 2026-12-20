"""Guard the recorder and the Pi observer against silently diverging bridge versions."""
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "harness"))
import parity_preflight as F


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
