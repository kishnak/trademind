"""Regression and fail-closed tests for the private research launcher."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from datetime import date
from experiments.full_local import clean_env, read_tokens, verify, download, render, ROOT
from experiments.compare100 import codex_select, SETUPS


class LauncherTests(TestCase):
    def test_manifest_pinned_complete(self):
        m=json.loads((ROOT/"experiments"/"market_manifest.json").read_text())
        self.assertEqual(len(m["entries"]),546)
        self.assertEqual(len(set(m["days"])),182)
        self.assertEqual(m["days"][82],"2026-03-19")
        self.assertEqual(m["days"][-1],"2026-08-14")
        for e in m["entries"]:
            self.assertEqual(len(e["sha"]),40)
            self.assertGreater(e["size"],0)

    def test_hash_and_size_gate(self):
        with TemporaryDirectory() as t:
            p=Path(t)/"archive"
            p.write_bytes(b"abc")
            digest=hashlib.sha1(b"blob 3\0abc").hexdigest()
            self.assertTrue(verify(p,digest,3))
            self.assertFalse(verify(p,digest,4))
            p.write_bytes(b"xyz")
            self.assertFalse(verify(p,digest,3))

    def test_cached_blob_never_downloaded(self):
        with TemporaryDirectory() as t:
            p=Path(t)/"archive";p.write_bytes(b"abc")
            with mock.patch("experiments.full_local.urlopen") as network:
                download("https://example.invalid",p,hashlib.sha1(b"blob 3\0abc").hexdigest(),3)
                network.assert_not_called()

    def test_credentials_whitelist_permissions_and_no_source(self):
        with TemporaryDirectory() as t:
            p=Path(t)/".env"
            p.write_text("UPSTOX_ANALYTICS_TOKEN='dummy'\nUPSTOX_SANDBOX_ACCESS_TOKEN=demo\nTM_LIVE_TOKEN=NEVER\nSHELL=$(false)\n")
            p.chmod(0o600)
            self.assertEqual(read_tokens(p),{"UPSTOX_ANALYTICS_TOKEN":"dummy","UPSTOX_SANDBOX_ACCESS_TOKEN":"demo"})
            p.chmod(0o644)
            with self.assertRaises(PermissionError):read_tokens(p)

    def test_clean_child_env(self):
        with mock.patch.dict(os.environ,{"UPSTOX_ACCESS_TOKEN":"secret","TM_LIVE_TOKEN":"never","MLFLOW_TRACKING_URI":"remote","DATABRICKS_TOKEN":"secret"}):
            e=clean_env()
            for k in ("UPSTOX_ACCESS_TOKEN","TM_LIVE_TOKEN","MLFLOW_TRACKING_URI","DATABRICKS_TOKEN"):
                self.assertNotIn(k,e)

    def test_missing_result_not_reported_as_zero(self):
        with TemporaryDirectory() as t:
            p=Path(t)
            render(p,[("A/B/C","BLOCKED","no CLI")])
            self.assertIn("No completed actual Codex", (p/"report.html").read_text())
            self.assertTrue((p/"status.json").exists())


class ActualPolicyContract(TestCase):
    def request(self, answer, extras=(), status=0):
        events=[*extras,{"type":"item.completed","item":{"type":"agent_message","text":json.dumps(answer)}},{"type":"turn.completed","usage":{"input_tokens":20}}]
        return SimpleNamespace(returncode=status,stdout="\n".join(map(json.dumps,events)),stderr="SECRET ERROR DO NOT PRINT")

    def test_allowed_selection_and_sanitized_env(self):
        e={SETUPS[0]:{"active_days":20,"mean_net_bp":5,"lower_bp":3}}
        result=self.request({"setups":[SETUPS[0]]})
        with mock.patch("experiments.compare100.subprocess.run",return_value=result) as run, mock.patch.dict(os.environ,{"UPSTOX_ANALYTICS_TOKEN":"never","TM_OTHER_SECRET":"never"}):
            chosen,_=codex_select(e,date(2026,3,19),"/tmp")
            self.assertEqual(chosen,[SETUPS[0]])
            self.assertNotIn("UPSTOX_ANALYTICS_TOKEN",run.call_args.kwargs["env"])
            self.assertNotIn("TM_OTHER_SECRET",run.call_args.kwargs["env"])
            self.assertIn("read-only",run.call_args.args[0])

    def test_unapproved_and_extra_fields_rejected(self):
        for answer in ({"setups":[SETUPS[0]]},{"setups":[],"quantity":100},{"setups":[{}]}):
            with mock.patch("experiments.compare100.subprocess.run",return_value=self.request(answer)):
                with self.assertRaises(ValueError):codex_select({},date(2026,3,19),"/tmp")

    def test_tool_use_rejected(self):
        event={"type":"item.started","item":{"type":"command_execution"}}
        with mock.patch("experiments.compare100.subprocess.run",return_value=self.request({"setups":[]},[event])):
            with self.assertRaises(ValueError):codex_select({},date(2026,3,19),"/tmp")

    def test_failure_is_not_proxy_and_error_is_sanitized(self):
        with mock.patch("experiments.compare100.subprocess.run",return_value=self.request({"setups":[]},status=1)):
            with self.assertRaisesRegex(RuntimeError,"no proxy fallback") as err:
                codex_select({},date(2026,3,19),"/tmp")
            self.assertNotIn("SECRET",str(err.exception))
