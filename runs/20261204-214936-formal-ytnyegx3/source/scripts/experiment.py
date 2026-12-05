"""Run the observation, the four-way experiment, or a foreground demo."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
import gzip
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

from prepare import ROOT, SITE, PLAN, command_output, prepare, write_json
from results import summarize, round_metrics

GROUPS = ("baseline", "A", "B", "AB")
STATIC_GZIP = {"A", "AB"}
SENDFILE = {"B", "AB"}


def now():
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def zip_uri(plan):
    return "/offline/" + plan["python_docs"]["file"]


def write_configs(work, nginx, group, port, plan, zip_path, trace):
    conf = work / "conf"
    conf.mkdir()
    (work / "logs").mkdir()
    for path in (ROOT / "conf/main.conf", ROOT / "conf/http.conf",
                 ROOT / f"conf/{group}.conf", nginx.parent / "mime.types"):
        shutil.copy2(path, conf)
    substitutions = {
        "@PORT@": str(port),
        "@SITE_ROOT@": json.dumps(str(SITE), ensure_ascii=False),
        "@ZIP_URI@": zip_uri(plan),
        "@ZIP_FILE@": json.dumps(str(zip_path), ensure_ascii=False),
    }
    server = (ROOT / "conf/server.conf.in").read_text(encoding="utf-8")
    for key, value in substitutions.items():
        server = server.replace(key, value)
    (conf / "server.conf").write_text(server, encoding="utf-8")
    (conf / "gzip-level.conf").write_text(f'gzip_comp_level {plan["gzip_level"]};\n')
    log_level = "debug" if trace else "warn"
    command = [str(nginx), "-p", str(work) + "/", "-c", f"conf/{group}.conf",
               "-e", "stderr", "-g", f"error_log logs/error.log {log_level};"]
    write_json(work / "nginx-command.json", command)
    with (work / "nginx-T.txt").open("wb") as config_log:
        subprocess.run(command + ["-T"], stdout=config_log, stderr=subprocess.STDOUT, check=True)
    return command


def stop_nginx(master):
    if master.poll() is not None:
        return
    master.send_signal(signal.SIGQUIT)
    try:
        master.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # This process group was created by this script for this Nginx instance.
        os.killpg(master.pid, signal.SIGTERM)
        master.wait(timeout=5)


@contextmanager
def nginx_instance(work, nginx, group, port, plan, zip_path, trace=False):
    work.mkdir(parents=True)
    command = write_configs(work, nginx, group, port, plan, zip_path, trace)
    with socket.socket() as available:
        available.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            available.bind(("127.0.0.1", port))
        except OSError as error:
            raise RuntimeError(f"端口 {port} 无法绑定，见 {work}。可以用 --port 指定另一端口。") from error

    with (work / "nginx-stderr.log").open("wb") as stderr:
        master = subprocess.Popen(command, stdout=stderr, stderr=stderr, start_new_session=True)
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline:
                if master.poll() is not None:
                    raise RuntimeError(f"Nginx 启动失败，见 {work}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        pid_file = work / "logs/nginx.pid"
                        if pid_file.exists() and pid_file.read_text().strip() == str(master.pid):
                            break
                except OSError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError(f"Nginx 未就绪，见 {work}")
            worker_ids = command_output(["/usr/bin/pgrep", "-P", str(master.pid)]).splitlines()
            if len(worker_ids) != 1:
                raise RuntimeError(f"预期 1 个 Nginx worker，实际得到 {worker_ids}")
            worker_pid = int(worker_ids[0])
            write_json(work / "processes.json", {"master_pid": master.pid, "worker_pid": worker_pid})
            yield master, worker_pid
        finally:
            stop_nginx(master)


def response(port, uri, encoding, trace):
    offset = trace.stat().st_size
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request("GET", uri, headers={"Accept-Encoding": encoding, "Connection": "close"})
        res = connection.getresponse()
        body = res.read()
        headers = {key.lower(): value for key, value in res.getheaders()}
    finally:
        connection.close()
    with trace.open("rb") as log:
        log.seek(offset)
        entries = log.read()
    return body, {
        "uri": uri,
        "accept_encoding": encoding,
        "http_status": res.status,
        "headers": headers,
        "received_bytes": len(body),
        "sendfile_log_lines": entries.count(b"sendfile: @"),
        "gzip_filter_log_lines": entries.count(b"http gzip filter"),
    }


def verify(run, nginx, group, port, plan, zip_path):
    work = run / "verify" / group
    trace = work / "logs/error.log"
    checks = []
    with nginx_instance(work, nginx, group, port, plan, zip_path, trace=True):
        home, entry = response(port, "/", "identity", trace)
        entry["ok"] = (entry["http_status"] == 200 and b'href="/docs/"' in home and
                       f'href="{zip_uri(plan)}"'.encode() in home)
        checks.append(entry)
        doc_index, entry = response(port, "/docs/", "identity", trace)
        entry["ok"] = (entry["http_status"] == 200 and doc_index ==
                       (SITE / "docs/index.html").read_bytes())
        checks.append(entry)
        for page in plan["pages"]:
            uri = page["uri"]
            original = SITE / uri.lstrip("/")
            expected = original.read_bytes()
            expected_digest = hashlib.sha256(expected).hexdigest()
            local_gzip = original.with_name(original.name + ".gz").read_bytes()
            for encoding in ("gzip", "identity"):
                body, entry = response(port, uri, encoding, trace)
                headers = entry["headers"]
                coded = headers.get("content-encoding")
                decoded = gzip.decompress(body) if coded == "gzip" else body
                entry["decoded_sha256"] = hashlib.sha256(decoded).hexdigest()
                entry["expected_sha256"] = expected_digest
                entry["matches_published_gz"] = body == local_gzip
                if encoding == "gzip":
                    selected_encoding = (coded == "gzip" and "accept-encoding" in
                                         headers.get("vary", "").lower())
                    stable_representation = (
                        (entry["gzip_filter_log_lines"] > 0) == (group not in STATIC_GZIP) and
                        (group not in STATIC_GZIP or body == local_gzip) and
                        (entry["sendfile_log_lines"] > 0) == (group == "AB")
                    )
                else:
                    selected_encoding = coded is None
                    stable_representation = True
                entry["ok"] = (entry["http_status"] == 200 and selected_encoding and
                               headers.get("content-type", "").startswith("text/html") and
                               decoded == expected and stable_representation)
                checks.append(entry)

        body, entry = response(port, zip_uri(plan), "gzip", trace)
        entry["received_sha256"] = hashlib.sha256(body).hexdigest()
        entry["expected_sha256"] = plan["python_docs"]["sha256"]
        entry["ok"] = (
            entry["http_status"] == 200 and entry["received_bytes"] == zip_path.stat().st_size and
            entry["received_sha256"] == entry["expected_sha256"] and
            "content-encoding" not in entry["headers"] and
            entry["headers"].get("content-type") == "application/zip" and
            (entry["sendfile_log_lines"] > 0) == (group in SENDFILE)
        )
        checks.append(entry)
        write_json(work / "checks.json", checks)
    archive_log(trace)
    failures = [check["uri"] for check in checks if not check["ok"]]
    if failures:
        raise RuntimeError(f"{group} 正确性检查失败：{failures}，见 {work / 'checks.json'}")
    return checks


def archive_log(path):
    with path.open("rb") as source, path.with_suffix(path.suffix + ".gz").open("wb") as output:
        with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as writer:
            shutil.copyfileobj(source, writer)
    path.unlink()


def measure(work, client, port, worker, zip_path, plan, mode, workload, count=None):
    settings = plan["workloads"][workload]
    count = settings[f"{mode}_per_thread"] if count is None else count
    warmup = settings["warmup_per_thread"]
    if workload == "html":
        playlist = [page["uri"] for page in plan["pages"] for _ in range(page["weight"])]
    else:
        playlist = [zip_uri(plan)]
    if count % len(playlist) or warmup % len(playlist):
        raise ValueError("每线程的预热和正式请求数必须是清单长度的整数倍。")
    samples = work / f"{workload}.samples.csv"
    args = [str(client), workload, f"http://127.0.0.1:{port}", str(worker),
            str(plan["concurrency"]), str(warmup), str(count), str(samples),
            str(zip_path.stat().st_size), str(zip_path), plan["python_docs"]["sha256"], *playlist]
    write_json(work / f"{workload}.command.json", args)
    stdout = work / f"{workload}.stdout.json"
    with stdout.open("wb") as out, (work / f"{workload}.stderr.log").open("wb") as err:
        result = subprocess.run(args, stdout=out, stderr=err)
    if samples.exists():
        archive_log(samples)
    if result.returncode:
        raise RuntimeError(f"客户端退出码 {result.returncode}；原始输出保留于 {work}")
    run = json.loads(stdout.read_text())
    if any(worker["warmup_errors"] for worker in run["threads"]):
        raise RuntimeError(f"统一预热出现错误，见 {stdout}")
    return run


def record_environment(run, nginx, client, codecs):
    sysctl_keys = ("hw.model", "machdep.cpu.brand_string", "hw.memsize", "hw.physicalcpu",
                   "hw.logicalcpu", "hw.perflevel0.physicalcpu", "hw.perflevel1.physicalcpu")
    hardware = {}
    for name in sysctl_keys:
        try:
            hardware[name] = command_output(["/usr/sbin/sysctl", "-n", name])
        except subprocess.CalledProcessError:
            continue
    write_json(run / "environment.json", {
        "hardware": hardware,
        "os": command_output(["/usr/bin/sw_vers"]),
        "arch": platform.machine(),
        "power": command_output(["/usr/bin/pmset", "-g", "batt"]).splitlines()[0],
        "python": sys.version,
        "python_zlib": codecs["python_zlib"],
        "clang": command_output(["/usr/bin/clang", "--version"]),
        "libcurl": command_output([client, "--version"]),
        "cpu_clock_check": json.loads(command_output([client, "--check-cpu-clock"])),
        "nginx": command_output([nginx, "-V"]),
        "nginx_features": (nginx.parent / "features.txt").read_text().splitlines(),
    })


def calibration(run, plan, port, nginx, client, zip_path, metadata):
    """Establish one fixed request count per condition before the four rounds."""
    chosen = {}
    record = {"target_seconds": plan["measurement"]["target_seconds"], "attempts": [], "counts": chosen}
    write_json(run / "calibration.json", record)
    for group in GROUPS:
        chosen[group] = {}
        for load in ("html", "zip"):
            multiple = sum(page["weight"] for page in plan["pages"]) if load == "html" else 1
            count = plan["workloads"][load]["pilot_per_thread"]
            for attempt in range(1, 5):
                work = run / "calibration" / f"{group}-{load}-{attempt}"
                print(f"校准 {group} {load}：每线程 {count} 次。", flush=True)
                entry = {"round": 0, "position": attempt, "group": group, "workload": load,
                         "directory": work.relative_to(run).as_posix(), "requests_per_thread": count}
                with nginx_instance(work, nginx, group, port, plan, zip_path) as (_, worker):
                    measure(work, client, port, worker, zip_path, plan, "pilot", load, count)
                trial_meta = dict(metadata, mode="pilot", acceptance={})
                metrics = round_metrics(run, trial_meta, entry, zip_path.stat().st_size)
                record["attempts"].append(metrics)
                wall = metrics["wall_s"]
                if metrics["client_max_thread_pct"] >= 85:
                    raise RuntimeError(f"校准时客户端最忙线程接近单核上限：{group} {load}")
                if wall >= plan["measurement"]["calibration_min_seconds"]:
                    chosen[group][load] = math.ceil(count * record["target_seconds"] / wall / multiple) * multiple
                    break
                count = math.ceil(count * plan["measurement"]["calibration_target_seconds"] / wall / multiple) * multiple
                if count > 1000000:
                    raise RuntimeError("校准次数超过安全上限，请检查计划。")
                write_json(run / "calibration.json", record)
            else:
                raise RuntimeError(f"校准未达到最短窗口：{group} {load}")
            if chosen[group][load] + plan["workloads"][load]["warmup_per_thread"] >= 10000000:
                raise RuntimeError("请求数超过预定连接复用上限。")
            write_json(run / "calibration.json", record)
            time.sleep(0.4)
    return chosen


def run_experiment(run, plan, port, mode, nginx, client, zip_path):
    order = [["baseline", "AB"]] if mode == "pilot" else plan["formal_order"]
    started = now().isoformat(timespec="seconds")
    metadata = {"schema_version": 2, "mode": mode, "port": port, "started_at": started, "plan": plan,
                "rounds": [], "measurements": []}
    if mode == "formal":
        metadata["acceptance"] = {"min_wall_s": 10.0, "max_wall_s": 25.0,
                                  "max_client_thread_pct": 85.0, "max_new_connections": 0, "max_errors": 0}
    write_json(run / "metadata.json", metadata)
    groups = tuple(dict.fromkeys(group for row in order for group in row))
    verification = {group: verify(run, nginx, group, port, plan, zip_path) for group in groups}
    write_json(run / "verification.json", verification)
    fixed_counts = calibration(run, plan, port, nginx, client, zip_path, metadata) if mode == "formal" else None
    if fixed_counts:
        metadata["calibrated_requests_per_thread"] = fixed_counts
        write_json(run / "metadata.json", metadata)
    for cycle, row in enumerate(order, 1):
        loads = ["html", "zip"] if cycle % 2 else ["zip", "html"]
        metadata["rounds"].append({"round": cycle, "groups": row, "workloads": loads})
        for position, group in enumerate(row, 1):
            print(f"{mode} 第 {cycle}/{len(order)} 轮，{group}（{'、'.join(loads)}）。", flush=True)
            work = run / "raw" / f"{cycle:02d}-{position:02d}-{group}"
            with nginx_instance(work, nginx, group, port, plan, zip_path) as (_, worker):
                for load in loads:
                    count = fixed_counts[group][load] if fixed_counts else plan["workloads"][load]["pilot_per_thread"]
                    entry = {"round": cycle, "position": position, "group": group, "workload": load,
                             "directory": work.relative_to(run).as_posix(), "started_at": now().isoformat(timespec="seconds"),
                             "requests_per_thread": count, "status": "running"}
                    metadata["measurements"].append(entry)
                    write_json(run / "metadata.json", metadata)
                    try:
                        measure(work, client, port, worker, zip_path, plan, mode, load, count)
                        metric = round_metrics(run, metadata, entry, zip_path.stat().st_size)
                    except Exception as error:
                        entry.update(status="invalid", reason=str(error))
                        write_json(run / "metadata.json", metadata)
                        raise
                    entry["status"] = "valid"
                    print(f"  {load} {metric['wall_s']:.2f} 秒，{metric['throughput']:.1f} {metric['throughput_unit']}，"
                          f"最忙客户端线程 {metric['client_max_thread_pct']:.1f}% 。", flush=True)
                    write_json(run / "metadata.json", metadata)
            time.sleep(0.4)
    metadata["finished_at"] = now().isoformat(timespec="seconds")
    write_json(run / "metadata.json", metadata)
    summarize(run, run)


def snapshot_source(run):
    dest = run / "source"
    dest.mkdir()
    for name in ("scripts", "conf"):
        shutil.copytree(ROOT / name, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("run.sh", "plan.json"):
        shutil.copy2(ROOT / name, dest / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["all", "pilot", "prepare", "serve"], nargs="?", default="all")
    parser.add_argument("group", choices=GROUPS, nargs="?", default="baseline")
    parser.add_argument("--port", type=int)
    parser.add_argument("--rebuild", action="store_true", help="强制从已校验的源码重新编译两个可执行文件")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("本项目的客户端 CPU 采样使用 macOS API。")
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    port = plan["port"] if args.port is None else args.port
    if not 1024 <= port <= 65535:
        parser.error("--port 需要使用 1024 至 65535 的本地端口。")
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    with (runs / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("本项目已有一个入口实例在运行，请等它结束。")
        mode = "formal" if args.mode == "all" else args.mode
        run = Path(tempfile.mkdtemp(prefix=f"{now():%Y%m%d-%H%M%S}-{mode}-", dir=runs))
        print(f"运行目录 {run}", flush=True)
        snapshot_source(run)
        write_json(run / "status.json", {"status": "running", "started_at": now().isoformat()})
        try:
            nginx, client, zip_path, stats = prepare(plan, rebuild=args.rebuild)
            write_json(run / "preparation.json", stats)
            record_environment(run, nginx, client, stats)
            if mode == "serve":
                with nginx_instance(run / "nginx", nginx, args.group, port, plan, zip_path) as (master, _):
                    print(f"http://127.0.0.1:{port}/  Ctrl+C 停止本项目服务。", flush=True)
                    master.wait()
            elif mode != "prepare":
                run_experiment(run, plan, port, mode, nginx, client, zip_path)
                print(f"汇总文件 {run / 'summary.csv'}", flush=True)
            write_json(run / "status.json", {"status": "valid", "finished_at": now().isoformat()})
        except BaseException as error:
            failure = {"status": "invalid", "reason": str(error) or type(error).__name__,
                       "finished_at": now().isoformat(), "raw_evidence_preserved": True}
            write_json(run / "status.json", failure)
            if not (run / "audit.json").exists():
                write_json(run / "audit.json", failure)
            print(f"本批次不满足实验条件，保留全部证据：{run}\n原因：{failure['reason']}", file=sys.stderr)
            raise


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
