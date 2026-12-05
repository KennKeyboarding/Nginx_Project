"""Failure evidence and calibrated-count checks; no server or benchmark is started."""
from contextlib import contextmanager
import gzip
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "scripts"))
import experiment


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.zip_path = self.root / "source.zip"
        self.zip_path.write_bytes(b"reference")
        self.plan = json.loads((PROJECT / "plan.json").read_text())

    def test_failed_client_keeps_compressed_samples_and_outputs(self):
        work = self.root / "raw"
        work.mkdir()
        evidence = b"thread,sequence,ok\n1,1,0\n"
        def fail(args, stdout, stderr):
            Path(args[7]).write_bytes(evidence)
            stdout.write(b'{"failure": "connection"}\n')
            stderr.write(b"formal request failed\n")
            return subprocess.CompletedProcess(args, 1)
        with patch.object(experiment.subprocess, "run", side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, "退出码 1"):
                experiment.measure(work, Path("benchmark"), 18765, 123,
                                   self.zip_path, self.plan, "pilot", "html", 10)
        self.assertEqual(gzip.decompress((work / "html.samples.csv.gz").read_bytes()), evidence)
        self.assertFalse((work / "html.samples.csv").exists())
        self.assertIn("connection", (work / "html.stdout.json").read_text())
        self.assertIn("failed", (work / "html.stderr.log").read_text())
        self.assertTrue((work / "html.command.json").is_file())

    def test_non_integral_html_cycle_never_starts_client(self):
        with patch.object(experiment.subprocess, "run") as execute:
            with self.assertRaisesRegex(ValueError, "整数倍"):
                experiment.measure(self.root, Path("benchmark"), 18765, 123,
                                   self.zip_path, self.plan, "pilot", "html", 11)
            execute.assert_not_called()

    def test_calibration_reuses_completed_cycles_and_fixes_counts(self):
        @contextmanager
        def instance(work, *args, **kwargs):
            work.mkdir(parents=True)
            yield None, 123
        trial_counts = []
        def measure(work, client, port, worker, zip_path, plan, mode, load, count):
            trial_counts.append((load, count))
        def metrics(run, metadata, entry, zip_bytes):
            # First trial is short; second trial is 2.5 s, then stop calibrating.
            return dict(entry, wall_s=0.5 if entry["position"] == 1 else 2.5,
                        client_max_thread_pct=30)
        meta = {"plan": self.plan}
        with patch.object(experiment, "nginx_instance", side_effect=instance), \
             patch.object(experiment, "measure", side_effect=measure), \
             patch.object(experiment, "round_metrics", side_effect=metrics), \
             patch.object(experiment.time, "sleep"):
            chosen = experiment.calibration(self.root, self.plan, 18765,
                                             Path("nginx"), Path("benchmark"), self.zip_path, meta)
        self.assertEqual(len(trial_counts), 16)
        for group in experiment.GROUPS:
            self.assertEqual(chosen[group]["html"], 7500)
            self.assertEqual(chosen[group]["zip"], 1440)
        recorded = json.loads((self.root / "calibration.json").read_text())
        self.assertEqual(recorded["counts"], chosen)
        self.assertEqual(len(recorded["attempts"]), 16)

    def test_failed_measurement_is_marked_invalid_and_server_context_closes(self):
        cleanup = []
        @contextmanager
        def instance(work, *args, **kwargs):
            work.mkdir(parents=True)
            try:
                yield None, 123
            finally:
                cleanup.append(True)
        fixed = {g: {"html": 10, "zip": 1} for g in experiment.GROUPS}
        with patch.object(experiment, "verify", return_value=[]), \
             patch.object(experiment, "calibration", return_value=fixed), \
             patch.object(experiment, "nginx_instance", side_effect=instance), \
             patch.object(experiment, "measure", side_effect=RuntimeError("sample mismatch")), \
             patch.object(experiment, "summarize") as summarize:
            with self.assertRaisesRegex(RuntimeError, "sample mismatch"):
                experiment.run_experiment(self.root, self.plan, 18765, "formal",
                                          Path("nginx"), Path("benchmark"), self.zip_path)
            summarize.assert_not_called()
        metadata = json.loads((self.root / "metadata.json").read_text())
        self.assertEqual(metadata["measurements"][0]["status"], "invalid")
        self.assertEqual(metadata["measurements"][0]["reason"], "sample mismatch")
        self.assertEqual(cleanup, [True])


if __name__ == "__main__":
    unittest.main()
