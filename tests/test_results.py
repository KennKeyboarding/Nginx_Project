"""Small synthetic fixtures test rejection paths; these are not performance data.

Run: python3 -B -m unittest discover -s tests -v
All evidence mutations take place in a temporary directory.
"""
import copy
import csv
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from results import aggregate, paired_changes, summarize, write_json


class EvidenceAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.run = Path(self.temp.name) / "fixture"
        self.out = Path(self.temp.name) / "result"
        self.raw = self.run / "raw" / "01-01-baseline"
        self.raw.mkdir(parents=True)
        checks_path = self.run / "verify" / "baseline"
        checks_path.mkdir(parents=True)
        self.plan = {"concurrency": 2, "python_docs": {"file": "test.zip", "sha256": "a" * 64},
                     "pages": [{"uri": f"/docs/p{i}.html", "weight": weight}
                               for i, weight in enumerate((4, 3, 2, 1))],
                     "workloads": {"html": {"pilot_per_thread": 10}, "zip": {"pilot_per_thread": 1}}}
        self.meta = {"mode": "pilot", "plan": self.plan,
                     "rounds": [{"round": 1, "groups": ["baseline"], "workloads": ["html", "zip"]}],
                     "measurements": [{"round": 1, "position": 1, "group": "baseline", "workload": load,
                                       "directory": "raw/01-01-baseline"} for load in ("html", "zip")]}
        self.checks = []
        for uri in ("/", "/docs/"):
            self.checks.append({"uri": uri, "accept_encoding": "identity", "ok": True,
                                "http_status": 200, "received_bytes": 50, "headers": {}})
        for page in self.plan["pages"]:
            for encoding in ("gzip", "identity"):
                headers = {"content-type": "text/html"}
                if encoding == "gzip":
                    headers.update({"content-encoding": "gzip", "vary": "Accept-Encoding"})
                self.checks.append({"uri": page["uri"], "accept_encoding": encoding, "ok": True,
                                    "http_status": 200, "received_bytes": 50, "headers": headers,
                                    "decoded_sha256": "b" * 64, "expected_sha256": "b" * 64,
                                    "sendfile_log_lines": 0, "gzip_filter_log_lines": int(encoding == "gzip"),
                                    "matches_published_gz": False})
        self.checks.append({"uri": "/offline/test.zip", "accept_encoding": "gzip", "ok": True,
                            "http_status": 200, "received_bytes": 100, "headers": {"content-type": "application/zip"},
                            "received_sha256": "a" * 64, "expected_sha256": "a" * 64, "sendfile_log_lines": 0})
        write_json(checks_path / "checks.json", self.checks)
        write_json(self.run / "verification.json", {"baseline": self.checks})
        write_json(self.run / "metadata.json", self.meta)
        write_json(self.run / "preparation.json", {"python_docs": {"bytes": 100}})
        write_json(self.run / "environment.json", {"cpu_clock_check": {
            "timebase_numerator": 125, "timebase_denominator": 3,
            "raw_ticks": 4800000, "converted_s": 0.2, "getrusage_s": 0.2}})
        playlist = [p["uri"] for p in self.plan["pages"] for _ in range(p["weight"])]
        self.records = {}
        self.stats = {}
        for load, uris, count in (("html", playlist, 10), ("zip", ["/offline/test.zip"], 1)):
            records = []
            for t in (1, 2):
                for seq in range(1, count + 1):
                    records.append(dict(thread=t, sequence=seq, uri=uris[((t - 1) * 3 + seq - 1) % len(uris)],
                                        http_status=200, curl_code=0, elapsed_ns=seq * 1000,
                                        body_bytes=50 if load == "html" else 100, new_connections=0,
                                        encoding="gzip" if load == "html" else "identity",
                                        payload_matches_reference="" if load == "html" else 1, ok=1))
            self.records[load] = records
            self.stats[load] = {"wall_ns": 15000000000, "server_user_mach_ticks": 2400000,
                                "server_sys_mach_ticks": 4800000, "server_user_ns": 100000000,
                                "server_sys_ns": 200000000, "client_user_s": 0.01, "client_sys_s": 0.01,
                                "threads": [{"thread": t, "warmup_errors": 0, "cpu_ns": 10000000,
                                             "wall_ns": 15000000000} for t in (1, 2)]}
            self.save(load)

    def save(self, load):
        records = self.records[load]
        with gzip.open(self.raw / f"{load}.samples.csv.gz", "wt", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
        write_json(self.raw / f"{load}.stdout.json", self.stats[load])

    def assert_rejected(self, message):
        with self.assertRaises(ValueError):
            summarize(self.run, self.out)
        audit = json.loads((self.out / "audit.json").read_text())
        self.assertEqual(audit["status"], "invalid")
        self.assertIn(message, json.dumps(audit["failures"], ensure_ascii=False))
        self.assertFalse((self.out / "summary.csv").exists())
        self.assertTrue((self.raw / "html.samples.csv.gz").exists())

    def test_valid_fixture_reconstructs_counts_and_percentiles(self):
        audit = summarize(self.run, self.out)
        self.assertEqual(audit["totals"]["html"]["requests"], 20)
        self.assertEqual(audit["totals"]["zip"]["requests"], 2)
        self.assertEqual(audit["correctness"]["checks"], 11)
        with (self.out / "rounds.csv").open() as stream:
            html = next(csv.DictReader(stream))
        self.assertEqual(float(html["p95_ms"]), 0.01)
        self.assertAlmostEqual(float(html["cpu_user_cost"]), 5000)
        self.assertAlmostEqual(float(html["cpu_sys_cost"]), 10000)

    def test_formal_http_error_invalidates_previously_valid_output(self):
        summarize(self.run, self.out)
        self.records["html"][0].update(http_status=500, ok=0)
        self.save("html")
        self.assert_rejected("正式请求错误")

    def test_html_body_length_failure(self):
        self.records["html"][0]["body_bytes"] = 49
        self.save("html")
        self.assert_rejected("正文校验失败 1")

    def test_zip_body_mismatch_failure(self):
        self.records["zip"][0].update(payload_matches_reference=0, ok=0)
        self.save("zip")
        self.assert_rejected("正文校验失败 1")

    def test_reconnection_failure(self):
        self.records["html"][0]["new_connections"] = 1
        self.save("html")
        self.assert_rejected("计时期间新建连接 1")

    def test_missing_samples(self):
        self.records["html"].pop()
        self.save("html")
        self.assert_rejected("样本数错误")

    def test_duplicate_sequence(self):
        self.records["html"][1]["sequence"] = 1
        self.save("html")
        self.assert_rejected("样本序号遗漏或重复")

    def test_wrong_visit_order(self):
        self.records["html"][0]["uri"] = "/docs/p3.html"
        self.save("html")
        self.assert_rejected("不符合固定清单")

    def test_warmup_error(self):
        self.stats["zip"]["threads"][0]["warmup_errors"] = 1
        self.save("zip")
        self.assert_rejected("预热错误 1")

    def test_wrong_cpu_timebase_conversion(self):
        self.stats["html"]["server_user_ns"] += 100
        self.save("html")
        self.assert_rejected("Mach ticks 换算不一致")

    def test_window_and_client_acceptance(self):
        self.meta["acceptance"] = {"min_wall_s": 16}
        write_json(self.run / "metadata.json", self.meta)
        self.assert_rejected("短于预定下限")
        self.meta["acceptance"] = {"max_client_thread_pct": 85}
        write_json(self.run / "metadata.json", self.meta)
        self.stats["html"]["threads"][0]["cpu_ns"] = 14900000000
        self.save("html")
        self.assert_rejected("最忙客户端线程")

    def test_incomplete_batch(self):
        self.meta["measurements"].pop()
        write_json(self.run / "metadata.json", self.meta)
        self.assert_rejected("全部逐轮测量")

    def test_independent_hash_mismatch(self):
        self.checks[2]["decoded_sha256"] = "c" * 64
        write_json(self.run / "verify/baseline/checks.json", self.checks)
        write_json(self.run / "verification.json", {"baseline": self.checks})
        self.assert_rejected("网页解压后校验和不符")

    def test_comparison_estimands_are_distinct(self):
        rows = []
        for load in ("html", "zip"):
            for cycle in (1, 2, 3, 4):
                for group in ("baseline", "A", "B", "AB"):
                    value = (1, 2, 3, 4)[cycle - 1] if group == "baseline" else (2, 8, 12, 10)[cycle - 1]
                    rows.append(dict(workload=load, round=cycle, group=group,
                                     **{m: value for m in ("throughput", "median_ms", "p95_ms", "cpu_cost",
                                                          "cpu_user_cost", "cpu_sys_cost")}))
        result = paired_changes(rows)[0]
        self.assertEqual(result["ratio_of_group_medians_pct"], 260)
        self.assertEqual(result["median_change_pct"], 225)


if __name__ == "__main__":
    unittest.main()
