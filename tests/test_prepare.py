"""Regression tests for source/binary identity, independent of file mtimes."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / "scripts/prepare.py"
spec = importlib.util.spec_from_file_location("project_prepare", MODULE)
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)


class BuildCacheTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.patch = patch.object(prepare, "BUILD", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.output = self.root / "benchmark"
        self.output.write_bytes(b"compiled tool")
        self.manifest = self.root / "manifest.json"
        self.identity = {"source_sha256": "fixed-source", "flags": ["-O2"],
                         "platform": "Darwin-arm64"}
        self.log = self.root / "history/build.log"
        self.log.parent.mkdir()
        self.log.write_text("compiler output\n")
        self.record = {"input_digest": prepare.json_digest(self.identity),
                       "artifact_sha256": {"benchmark": prepare.sha256(self.output)},
                       "build_log": "history/build.log"}
        prepare.write_json(self.manifest, self.record)

    def read_cache(self, identity=None):
        return prepare.cached_build(self.manifest, identity or self.identity,
                                    {"benchmark": self.output})

    def test_valid_cached_build(self):
        self.assertEqual(self.read_cache(), self.record)

    def test_binary_without_manifest_is_rebuilt(self):
        self.manifest.unlink()
        self.assertIsNone(self.read_cache())

    def test_changed_source_flags_or_platform_requires_rebuild(self):
        for key, value in (("source_sha256", "changed-source"), ("flags", ["-O0"]),
                           ("platform", "Darwin-x86_64")):
            with self.subTest(key=key):
                identity = dict(self.identity, **{key: value})
                self.assertIsNone(self.read_cache(identity))

    def test_changed_binary_requires_rebuild(self):
        self.output.write_bytes(b"different binary")
        self.assertIsNone(self.read_cache())

    def test_missing_log_or_malformed_manifest_requires_rebuild(self):
        self.log.unlink()
        self.assertIsNone(self.read_cache())
        self.manifest.write_text("not JSON")
        self.assertIsNone(self.read_cache())


if __name__ == "__main__":
    unittest.main()
