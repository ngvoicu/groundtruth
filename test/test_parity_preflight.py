"""Offline preflight. Set PI_PROVIMUX_REPO and PROVIMUX_BINARY to select local builds."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "harness"))
import parity as W
import parity_preflight as F
import standin_tools as T

EXTENSION = Path(os.environ.get("PI_PROVIMUX_REPO", ROOT.parent / "pi-provimux"))
BINARY = os.environ.get("PROVIMUX_BINARY", "/opt/homebrew/bin/provimux")
MODEL = "gemini-4-hydrogen"


class Preflight(unittest.TestCase):
    def test_both_extensions_checked_before_setup(self):
        ext = Path(T.pi_extension(self))
        keeper = ext / "keeper"
        T.write_pi_extension(keeper, "pi-cache-keeper")
        args = SimpleNamespace(extension=ext, cache_keeper=keeper)
        pair = {"arms": ["session"]}
        W.require_extensions(pair, args)
        (keeper / "bridge-contract.ts").unlink()
        with self.assertRaisesRegex(SystemExit, "cache-keeper"):
            W.require_extensions(pair, args)
        for version in ("105.1.7", "105.1.8"):
            (ext / "package.json").write_text(json.dumps({"name": "pi-provimux", "version": version}))
            if version == "105.1.8":
                (ext / "extensions/runtime.ts").unlink()
            with mock.patch.object(W, "Meter", side_effect=AssertionError), \
                    mock.patch.object(W, "Gateway", side_effect=AssertionError), \
                    mock.patch.object(W, "credential_env", side_effect=AssertionError):
                for run in (W.go, W.dry_run):
                    with self.assertRaisesRegex(SystemExit, "pi-provimux"):
                        run(pair, args)

    def test_keeper_bridge_contract_prefers_src_with_root_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            keeper = Path(tmp, "pi-cache-keeper")
            T.write_pi_extension(keeper, "pi-cache-keeper")
            root_contract = keeper / "bridge-contract.ts"
            contract_src = root_contract.read_text(encoding="utf-8")

            # Legacy root layout passes.
            self.assertTrue(F.has_bridge_v5_client(keeper))
            self.assertEqual(F.require_session_keeper(keeper), T.STANDIN_EXTENSIONS["pi-cache-keeper"])

            # Missing both src/ and root contracts fails closed.
            root_contract.unlink()
            self.assertFalse(F.has_bridge_v5_client(keeper))
            with self.assertRaisesRegex(SystemExit, "cache-keeper"):
                F.require_session_keeper(keeper)

            # Flat src/ layout passes when root bridge-contract.ts is absent.
            src_contract = keeper / "src" / "bridge-contract.ts"
            src_contract.parent.mkdir(parents=True, exist_ok=True)
            src_contract.write_text(contract_src, encoding="utf-8")
            self.assertTrue(F.has_bridge_v5_client(keeper))
            self.assertEqual(F.require_session_keeper(keeper), T.STANDIN_EXTENSIONS["pi-cache-keeper"])

            # When both exist, src/ takes precedence over root.
            stale = contract_src.replace("v5", "v4").replace("= 5", "= 4")
            root_contract.write_text(stale, encoding="utf-8")
            self.assertTrue(F.has_bridge_v5_client(keeper))
            src_contract.write_text(stale, encoding="utf-8")
            root_contract.write_text(contract_src, encoding="utf-8")
            self.assertFalse(F.has_bridge_v5_client(keeper))

    def test_no_header_or_duplicate_can_substitute_for_one_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "record")
            events = [{"ev": "request", "effort": "low", "model": MODEL},
                      {"ev": "response", "status": 200, "account": None},
                      {"ev": "answer", "type": "response.completed", "model": MODEL,
                       "usage": {"input_tokens_details": {"cached_tokens": 80}}}]
            receipt = {"ev": "receipt", "provimux_account": "match"}
            for receipts in ([], [receipt, receipt], [dict(receipt, provimux_account="wrong")]):
                path.write_text("".join(json.dumps(e) + "\n" for e in events + receipts))
                with self.assertRaises(SystemExit):
                    F._recorded_turn(path, "match", MODEL)


@unittest.skipUnless(sys.platform == "darwin" and EXTENSION.is_dir() and Path(BINARY).is_file()
                     and shutil.which("pi"), "requires macOS, Pi and the two local Provimux builds")
class LocalCLI(unittest.TestCase):
    def test_real_pi_and_gateway(self):
        F.require_v3_extension(EXTENSION)
        with tempfile.TemporaryDirectory() as scratch:
            version = F.pi_version(scratch)
            self.assertTrue(F.VERSION_NUMBER.fullmatch(version or ""), f"Invalid Pi version: {version!r}")
        for recorder in ("parity_recorder.ts", "codex_cache_ab_recorder.ts"):
            with self.subTest(recorder=recorder):
                paths = F.run_cli_bridge_preflight(EXTENSION, BINARY, MODEL, recorder=recorder)
                self.assertEqual(paths, ["/backend-api/codex/responses"] * 2)

    def test_mismatched_host_cannot_confirm_even_if_forced(self):
        with tempfile.TemporaryDirectory() as scratch:
            ext = Path(scratch)
            # A copied checkout has no .git marker to admit the previous release number.
            package = json.loads((EXTENSION / "package.json").read_text())
            package["version"] = "105.1.8"
            (ext / "package.json").write_text(json.dumps(package))
            shutil.copytree(EXTENSION / "extensions", ext / "extensions")
            self.assertEqual(F.require_v3_extension(ext), "105.1.8")
            for name in ("bridge-contract.ts", "runtime.ts"):
                path = ext / "extensions" / name
                path.write_text(path.read_text().replace("v5", "v4").replace("VERSION = 5", "VERSION = 4"))
            self.assertTrue(F.has_v3_reader(ext))
            self.assertFalse(F.has_bridge_v5_host(ext))
            with self.assertRaisesRegex(SystemExit, "bridge v5"):
                F.require_v3_extension(ext)
            with self.assertRaisesRegex(SystemExit, "one receipt, saw 0"):
                F.run_cli_bridge_preflight(ext, BINARY, MODEL)
