"""Portability and explicit-artifact failure semantics for the independent audit."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'reproduction/independent_audit.py'
spec = importlib.util.spec_from_file_location('independent_audit', SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)


class ArtifactAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.good = self.root / 'relocated-nginx'
        self.good.write_bytes(b'original compiled artifact')
        self.expected = hashlib.sha256(self.good.read_bytes()).hexdigest()
        self.recorded = {name: {
            'path': '/original/unavailable/machine/' + name,
            'sha256': self.expected,
        } for name in ('nginx', 'client')}

    def test_default_does_not_open_historical_paths(self):
        with patch.object(audit, 'digest', side_effect=AssertionError('must not open a binary')):
            result = audit.check_binaries(self.recorded, {})
        self.assertEqual(result['status'], 'not_checked')
        self.assertTrue(all(item['reason'] == 'no_path_supplied' for item in result['files'].values()))

    def test_explicit_missing_file_is_clearly_unchecked(self):
        result = audit.check_binaries(self.recorded, {'nginx': self.root / 'absent'})
        self.assertEqual(result['status'], 'not_checked')
        self.assertEqual(result['files']['nginx']['reason'], 'supplied_file_missing')
        self.assertIsNone(result['files']['client']['supplied_path'])

    def test_relocated_artifact_compares_by_hash(self):
        result = audit.check_binaries(self.recorded, {'nginx': self.good, 'client': self.good})
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['files']['nginx']['actual_sha256'], self.expected)

    def test_one_provided_artifact_does_not_claim_both_verified(self):
        result = audit.check_binaries(self.recorded, {'nginx': self.good})
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['files']['client']['status'], 'not_checked')

    def test_hash_mismatch_is_failure(self):
        wrong = self.root / 'different-build'
        wrong.write_bytes(b'a different artifact')
        result = audit.check_binaries(self.recorded, {'nginx': wrong})
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['files']['nginx']['reason'], 'sha256_mismatch')

    def test_cli_hash_failure_is_nonzero_and_keeps_data_result(self):
        (self.root / 'preparation.json').write_text(json.dumps({
            'build_provenance': {'executed_binaries': self.recorded}}))
        wrong = self.root / 'wrong-build'
        wrong.write_bytes(b'wrong')
        out = self.root / 'out.json'
        with patch.object(audit, 'audit_saved_data', return_value={'status': 'passed', 'saved_data_status': 'passed'}):
            with contextlib.redirect_stdout(io.StringIO()):
                exit_code = audit.main([str(self.root), '--out', str(out), '--nginx-binary', str(wrong)])
        self.assertEqual(exit_code, 1)
        report = json.loads(out.read_text())
        self.assertEqual(report['saved_data_status'], 'passed')
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['binary_checks']['files']['nginx']['reason'], 'sha256_mismatch')


if __name__ == '__main__':
    unittest.main()
