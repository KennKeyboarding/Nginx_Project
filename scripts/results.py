"""Rebuild round statistics and an acceptance audit directly from raw evidence.

No performance summary is emitted unless every planned measurement passes.
Each latency is one completed HTTP request; P95 uses the nearest-rank rule.
"""

import argparse
from array import array
from collections import Counter
import csv
import gzip
import json
from pathlib import Path
from statistics import median

MIB = 1024 ** 2
GIB = 1024 ** 3
GROUPS = ("baseline", "A", "B", "AB")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def verification_audit(run, metadata):
    """Recheck headers, stored content hashes and path observations, not just ok flags."""
    plan = metadata["plan"]
    groups = list(dict.fromkeys(g for row in metadata["rounds"] for g in row["groups"]))
    aggregate_checks = read_json(run / "verification.json")
    count = 0
    checks_per_group = {}
    for group in groups:
        checks = read_json(run / "verify" / group / "checks.json")
        check(aggregate_checks.get(group) == checks, f"{group} 两份正确性记录不一致")
        by_key = {(c["uri"], c["accept_encoding"]): c for c in checks}
        expected = {(uri, enc) for uri in (p["uri"] for p in plan["pages"])
                    for enc in ("gzip", "identity")}
        zip_uri = "/offline/" + plan["python_docs"]["file"]
        expected.update({("/", "identity"), ("/docs/", "identity"), (zip_uri, "gzip")})
        check(len(checks) == len(expected) and set(by_key) == expected,
              f"{group} 正确性检查条目缺失或重复")
        for key, item in by_key.items():
            check(item["ok"] and item["http_status"] == 200 and item["received_bytes"] > 0,
                  f"{group} {key} 正确性检查失败")
            headers = item["headers"]
            if key[0] == zip_uri:
                check(item["received_sha256"] == item["expected_sha256"] == plan["python_docs"]["sha256"],
                      f"{group} ZIP 校验和不一致")
                check("content-encoding" not in headers and headers["content-type"] == "application/zip",
                      f"{group} ZIP 响应编码错误")
                check((item["sendfile_log_lines"] > 0) == (group in ("B", "AB")),
                      f"{group} ZIP sendfile 路径与配置不符")
            elif key[0] in {p["uri"] for p in plan["pages"]}:
                check(item["decoded_sha256"] == item["expected_sha256"],
                      f"{group} {key} 网页解压后校验和不符")
                check(headers["content-type"].startswith("text/html"), f"{group} 网页类型错误")
                if key[1] == "gzip":
                    check(headers.get("content-encoding") == "gzip" and
                          "accept-encoding" in headers.get("vary", "").lower(),
                          f"{group} {key} gzip 响应头错误")
                    check((item["gzip_filter_log_lines"] > 0) == (group in ("baseline", "B")),
                          f"{group} {key} 动态 gzip 路径不符")
                    check((item["sendfile_log_lines"] > 0) == (group == "AB"),
                          f"{group} {key} HTML sendfile 路径不符")
                    check(group not in ("A", "AB") or item["matches_published_gz"],
                          f"{group} {key} 非预先生成的 gzip 副本")
                else:
                    check("content-encoding" not in headers, f"{group} identity 回退错误")
        checks_per_group[group] = len(checks)
        count += len(checks)
    return {"checks": count, "passed": count, "by_group": checks_per_group,
            "scope": "Independent response headers, decoded/received hashes and debug path records; "
                     "timed HTML samples additionally check encoding and compressed byte count, "
                     "timed ZIP samples compare every byte to the SHA-256-verified reference."}


def cpu_clock_audit(run):
    clock = read_json(run / "environment.json")["cpu_clock_check"]
    numerator, denominator = clock["timebase_numerator"], clock["timebase_denominator"]
    check(numerator > 0 and denominator > 0, "CPU 时钟换算比例无效")
    converted = clock["raw_ticks"] * numerator / denominator / 1e9
    check(abs(converted - clock["converted_s"]) <= 0.000001,
          "CPU 时钟自检换算不一致")
    check(abs(converted - clock["getrusage_s"]) <= 0.005,
          "CPU 时钟与 getrusage 交叉检查未通过")
    return clock


def round_metrics(run, metadata, entry, zip_bytes):
    """Validate one measurement, then calculate normalized metrics.

    May be called immediately after a measurement, before the batch is complete.
    requests_per_thread overrides the legacy count in the saved plan.
    """
    plan, mode = metadata["plan"], metadata["mode"]
    work, load = run / entry["directory"], entry["workload"]
    label = f"{entry['directory']} {load}"
    settings = plan["workloads"][load]
    per_thread = entry.get("requests_per_thread", settings.get(f"{mode}_per_thread"))
    check(isinstance(per_thread, int) and per_thread > 0, f"{label} 请求数无效")
    concurrency = plan["concurrency"]
    requests = concurrency * per_thread
    playlist = ([p["uri"] for p in plan["pages"] for _ in range(p["weight"])]
                if load == "html" else ["/offline/" + plan["python_docs"]["file"]])
    check(per_thread % len(playlist) == 0, f"{label} 请求数不是完整访问循环")
    expected = Counter(playlist)
    expected = {uri: amount * requests // len(playlist) for uri, amount in expected.items()}
    checks = read_json(run / "verify" / entry["group"] / "checks.json")
    html_bytes = {c["uri"]: c["received_bytes"] for c in checks
                  if c["accept_encoding"] == "gzip" and c["ok"]}
    latencies = array("Q")
    counts_by_uri, counts_by_thread = Counter(), Counter()
    total = errors = reconnects = payload = 0
    failures = Counter()
    with gzip.open(work / f"{load}.samples.csv.gz", "rt", encoding="utf-8", newline="") as stream:
        for record in csv.DictReader(stream):
            total += 1
            thread, sequence = int(record["thread"]), int(record["sequence"])
            check(1 <= thread <= concurrency, f"{label} 非法线程号 {thread}")
            counts_by_thread[thread] += 1
            check(sequence == counts_by_thread[thread], f"{label} 线程 {thread} 样本序号遗漏或重复")
            check(record["uri"] == playlist[((thread - 1) * 3 + sequence - 1) % len(playlist)],
                  f"{label} 线程 {thread} 第 {sequence} 次访问不符合固定清单")
            counts_by_uri[record["uri"]] += 1
            body_bytes, elapsed_ns = int(record["body_bytes"]), int(record["elapsed_ns"])
            new = int(record["new_connections"])
            check(new >= 0 and elapsed_ns > 0, f"{label} 延迟或连接计数无效")
            reconnects += new
            passed = record["http_status"] == "200" and record["curl_code"] == "0" and body_bytes > 0
            if load == "html":
                passed = passed and record["encoding"] == "gzip"
                body_ok = body_bytes == html_bytes.get(record["uri"])
            else:
                body_ok = body_bytes == zip_bytes and record["payload_matches_reference"] == "1"
                passed = passed and record["encoding"] == "identity" and body_ok
            # The legacy client has no per-request HTML hash; do not mislabel that scope.
            check(passed == (record["ok"] == "1"), f"{label} 客户端成功标记与原始字段不符")
            if not body_ok:
                failures["body_validation"] += 1
            if passed and body_ok:
                latencies.append(elapsed_ns)
                payload += body_bytes
            else:
                errors += 1
    check(total == requests, f"{label} 样本数错误：{total} / {requests}")
    check(counts_by_uri == expected, f"{label} 请求比例与计划不符")
    check(counts_by_thread == {i: per_thread for i in range(1, concurrency + 1)},
          f"{label} 各线程请求数与计划不符")
    stats = read_json(work / f"{load}.stdout.json")
    threads = stats["threads"]
    check(len(threads) == concurrency and {t["thread"] for t in threads} == set(counts_by_thread),
          f"{label} CPU 线程记录缺失或重复")
    warmup_errors = sum(t["warmup_errors"] for t in threads)
    check(warmup_errors == 0, f"{label} 预热错误 {warmup_errors}")
    criteria = metadata.get("acceptance", {})
    check(errors <= criteria.get("max_errors", 0),
          f"{label} 正式请求错误 {errors}；正文校验失败 {failures['body_validation']}")
    check(reconnects <= criteria.get("max_new_connections", 0),
          f"{label} 计时期间新建连接 {reconnects}，不满足长连接条件")
    check(latencies, f"{label} 无成功响应")
    wall = stats["wall_ns"] / 1e9
    check(wall > 0, f"{label} 总计时时长无效")
    check(wall >= criteria.get("min_wall_s", 0), f"{label} 窗口 {wall:.3f} s 短于预定下限")
    check(wall <= criteria.get("max_wall_s", float("inf")), f"{label} 窗口 {wall:.3f} s 长于预定上限")
    clock = cpu_clock_audit(run)
    for field, raw_field in (("server_user_ns", "server_user_mach_ticks"),
                             ("server_sys_ns", "server_sys_mach_ticks")):
        converted = int(stats[raw_field] * clock["timebase_numerator"] / clock["timebase_denominator"])
        check(stats[raw_field] >= 0 and abs(converted - stats[field]) <= 1,
              f"{label} {field} 与原始 Mach ticks 换算不一致")
    check(all(t["wall_ns"] > 0 and 0 <= t["cpu_ns"] <= t["wall_ns"] * 1.02 for t in threads),
          f"{label} 客户端线程 CPU / 墙钟数据不合理")
    client_max = max(100 * t["cpu_ns"] / t["wall_ns"] for t in threads)
    check(client_max < criteria.get("max_client_thread_pct", float("inf")),
          f"{label} 最忙客户端线程 {client_max:.2f}% 达到预定上限")
    elapsed_ms = sorted(ns / 1e6 for ns in latencies)
    succeeded = len(latencies)
    server_u, server_s = stats["server_user_ns"] / 1e9, stats["server_sys_ns"] / 1e9
    server_cpu = server_u + server_s
    client_cpu = stats["client_user_s"] + stats["client_sys_s"]
    throughput = (succeeded if load == "html" else payload / MIB) / wall
    scale = 1e6 / succeeded if load == "html" else GIB / payload
    return dict(entry, requests_per_thread=per_thread, requests=requests, ok=succeeded, errors=errors,
                warmup_errors=warmup_errors, new_connections=reconnects, wall_s=wall,
                body_bytes_ok=payload, throughput=throughput,
                throughput_unit="req/s" if load == "html" else "MiB/s",
                median_ms=median(elapsed_ms), p95_ms=elapsed_ms[(95 * succeeded + 99) // 100 - 1],
                server_user_s=server_u, server_sys_s=server_s, server_cpu_pct=100 * server_cpu / wall,
                cpu_cost=server_cpu * scale, cpu_user_cost=server_u * scale, cpu_sys_cost=server_s * scale,
                cpu_cost_unit="ms/1000 requests" if load == "html" else "s/GiB",
                client_cpu_pct=100 * client_cpu / wall, client_max_thread_pct=client_max)


def aggregate(rows):
    metrics = ("throughput", "median_ms", "p95_ms", "cpu_cost", "cpu_user_cost", "cpu_sys_cost",
               "server_cpu_pct", "client_cpu_pct", "client_max_thread_pct", "wall_s", "new_connections")
    summaries = []
    for load in ("html", "zip"):
        for group in GROUPS:
            items = [r for r in rows if r["group"] == group and r["workload"] == load]
            if not items:
                continue
            units = {"throughput": items[0]["throughput_unit"], "median_ms": "ms", "p95_ms": "ms",
                     "cpu_cost": items[0]["cpu_cost_unit"], "cpu_user_cost": items[0]["cpu_cost_unit"],
                     "cpu_sys_cost": items[0]["cpu_cost_unit"], "server_cpu_pct": "% of one core",
                     "client_cpu_pct": "% of one core", "client_max_thread_pct": "% of one core",
                     "wall_s": "s", "new_connections": "connections"}
            info = {"workload": load, "group": group, "rounds": len(items)}
            for key in metrics:
                values = [r[key] for r in items]
                summaries.append(dict(info, metric=key, unit=units[key],
                                      median=median(values), minimum=min(values), maximum=max(values)))
            errors = [r["errors"] for r in items]
            summaries.append(dict(info, metric="errors", unit="requests", median=median(errors),
                                  minimum=min(errors), maximum=max(errors)))
            summaries.append(dict(info, metric="total_errors", unit="requests",
                                  median=sum(errors), minimum="", maximum=""))
    return summaries


def paired_changes(rows):
    subsets = {(r["workload"], r["round"], r["group"]): r for r in rows}
    cycles = sorted({r["round"] for r in rows})
    output = []
    for load in ("html", "zip"):
        for old, new in (("baseline", "A"), ("B", "AB"), ("baseline", "B"), ("A", "AB")):
            for metric in ("throughput", "median_ms", "p95_ms", "cpu_cost", "cpu_user_cost", "cpu_sys_cost"):
                old_values = [subsets[(load, cycle, old)][metric] for cycle in cycles]
                new_values = [subsets[(load, cycle, new)][metric] for cycle in cycles]
                changes = [100 * (n / o - 1) for n, o in zip(new_values, old_values)]
                output.append({"workload": load, "metric": metric, "from": old, "to": new,
                               "ratio_of_group_medians_pct": 100 * (median(new_values) / median(old_values) - 1),
                               "median_change_pct": median(changes), "min_change_pct": min(changes),
                               "max_change_pct": max(changes), "by_round_pct": json.dumps(changes)})
    return output


def summarize(run, target):
    target.mkdir(parents=True, exist_ok=True)
    audit = {"schema": 2, "source_run": run.name, "status": "invalid", "acceptance": {},
             "failures": [], "measurements": [], "statistical_unit": "one repeated round",
             "latency_percentile": "nearest-rank P95 of completed requests within each round",
             "summary_statistic": "median and min-max across rounds; components normalized before medians",
             "comparison_statistics": {"ratio_of_group_medians_pct": "100 * (median(new) / median(old) - 1)",
                                       "median_change_pct": "median of 100 * (new_round / old_round - 1)"}}
    rows = []
    try:
        metadata = read_json(run / "metadata.json")
        preparation = read_json(run / "preparation.json")
        audit["acceptance"] = metadata.get("acceptance", {})
        expected = [(row["round"], position, group, load)
                    for row in metadata["rounds"] for position, group in enumerate(row["groups"], 1)
                    for load in row["workloads"]]
        observed = [(r["round"], r["position"], r["group"], r["workload"])
                    for r in metadata["measurements"]]
        check(expected == observed, "运行目录没有按预定顺序完成全部逐轮测量，或存在重复条目")
        if metadata["mode"] == "formal":
            check(len(metadata["rounds"]) == len(metadata["plan"]["formal_order"]), "正式轮次数不符")
            for cycle, groups in zip(metadata["rounds"], metadata["plan"]["formal_order"]):
                check(cycle["groups"] == groups and set(cycle["workloads"]) == {"html", "zip"},
                      "正式组别或工作负载与计划不符")
        audit["correctness"] = verification_audit(run, metadata)
        audit["cpu_clock_check"] = cpu_clock_audit(run)
        for entry in metadata["measurements"]:
            item = dict(entry)
            try:
                check(entry.get("status", "valid") != "invalid", entry.get("reason", "入口已判定该轮无效"))
                row = round_metrics(run, metadata, entry, preparation["python_docs"]["bytes"])
                rows.append(row)
                item.update(status="valid", requests=row["requests"], errors=row["errors"],
                            warmup_errors=row["warmup_errors"], new_connections=row["new_connections"],
                            wall_s=row["wall_s"], client_max_thread_pct=row["client_max_thread_pct"])
            except (ValueError, KeyError, OSError, TypeError) as error:
                item.update(status="invalid", reason=str(error))
                audit["failures"].append(f"{entry['directory']} {entry['workload']}: {error}")
            audit["measurements"].append(item)
        check(not audit["failures"], "至少一项测量不满足实验条件")
        audit["totals"] = {load: {"requests": sum(r["requests"] for r in rows if r["workload"] == load),
                                  "errors": sum(r["errors"] for r in rows if r["workload"] == load),
                                  "new_connections": sum(r["new_connections"] for r in rows if r["workload"] == load)}
                            for load in ("html", "zip")}
        audit["status"] = "valid"
    except (ValueError, KeyError, OSError, TypeError) as error:
        audit["failures"].append(str(error))
    write_json(target / "audit.json", audit)
    if audit["status"] != "valid":
        # Never leave stale normal-result files beside a newly failed audit.
        for name in ("rounds.csv", "summary.csv", "paired.csv", "comparison.png", "cpu_breakdown.png"):
            (target / name).unlink(missing_ok=True)
        failures = [{"directory": e.get("directory", ""), "workload": e.get("workload", ""),
                     "reason": e["reason"]} for e in audit["measurements"] if e["status"] == "invalid"]
        if failures:
            write_csv(target / "invalid_rounds.csv", failures)
        raise ValueError("实验审计未通过，原始证据已保留；见 " + str(target / "audit.json"))
    (target / "invalid_rounds.csv").unlink(missing_ok=True)
    summaries = aggregate(rows)
    write_csv(target / "rounds.csv", rows)
    write_csv(target / "summary.csv", summaries)
    if metadata["mode"] == "formal":
        from plot import render_chart, render_cpu_chart
        write_csv(target / "paired.csv", paired_changes(rows))
        render_chart(summaries, target / "comparison.png")
        render_cpu_chart(summaries, target / "cpu_breakdown.png")
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, required=True, help="重算输出到新目录，保留原批次")
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    try:
        result = summarize(args.run, args.out)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    print(json.dumps({"status": result["status"], "totals": result["totals"],
                      "correctness_checks": result["correctness"]["checks"]}, ensure_ascii=False))
