import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from archivepreflight import cli
from archivepreflight._acceptance.preflight_runtime import until_preflight_query as runtime


class ReleaseTests(unittest.TestCase):
    def test_frozen_acceptance(self):
        result = cli.verify()
        self.assertEqual(result["agreement"], "19/20 (95%)")
        self.assertEqual(result["replayed"], 20)
        self.assertEqual(result["false_usable"], 0)
        self.assertEqual(result["required_faults"], "5/5")
        self.assertEqual(result["receipt_pairs_verified"], 62)

    def test_offline_example_and_index(self):
        result = cli.check("kepler", "KIC 11904151", "independent-kepler-10",
                           Path("/unused"), replay=True, example=True)
        self.assertEqual(result["verdict"], "usable")
        self.assertTrue(Path(result["receipt"]).is_file())
        [row] = cli.select(cli.ACCEPTANCE, None, "query failed")
        self.assertEqual(row["source"], "HD 160691")

    def test_harps_incomplete_calibration_has_consistent_saved_and_replayed_verdict(self):
        engine, _, _ = runtime.engine(cli.ACCEPTANCE)
        original_eval = runtime.evaluate

        def archive_outcome(window, fetch, parse):
            return original_eval(window, fetch, lambda receipt, body: [{
                "dp_id": "synthetic", "target_name": "HD82943", "instrument_name": "HARPS",
                "dataproduct_type": "spectrum", "t_min": "53050", "t_max": "53050.1",
                "obs_release_date": "2010-01-01T00:00:00Z", "calib_level": "2", "n_obs": "1",
                "em_res_power": "115000", "snr": "",
            }])

        def capture(path, endpoint, params):
            return engine["capture"](path, endpoint, params)

        with tempfile.TemporaryDirectory() as temp, patch.object(runtime, "evaluate", archive_outcome):
            state = Path(temp) / "independent-state"
            fixtures, protocol, hashes = runtime.engine(cli.ACCEPTANCE)
            fixtures["capture"] = capture
            with patch.dict(engine["capture"].__globals__, {
                "exchange": lambda endpoint, params, **kwargs: ({
                    "endpoint": endpoint, "params": params, "http_status": 200, "transport_error": None,
                    "received_at": "2026-12-07T00:00:00+00:00", "bytes": 0, "sha256": engine["digest"](b""),
                }, b""),
            }), patch.object(runtime, "engine", return_value=(fixtures, protocol, hashes)):
                fresh = cli.check("harps", "HD 82943", "missing", state)
                self.assertEqual(fresh["verdict"], "missing calibration")
                self.assertEqual(json.loads(Path(fresh["receipt"]).read_text())["verdict"], fresh["verdict"])
                self.assertEqual(cli.check("harps", "HD 82943", "missing", state, replay=True), fresh)

    def test_replay_requires_a_completed_receipt(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            incomplete = state / "incomplete"
            incomplete.mkdir()
            with self.assertRaisesRegex(ValueError, "completed saved verdict"):
                cli.check("kepler", "KIC 11904151", "incomplete", state, replay=True)
            self.assertFalse((incomplete / "writer.lock").exists())
