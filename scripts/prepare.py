"""Fetch the pinned archives, build local tools and prepare the static site."""

import gzip
import hashlib
import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import zipfile
import zlib

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BUILD = ROOT / "build"
SITE = DATA / "site"
PLAN = ROOT / "plan.json"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def get_archive(source):
    target = DATA / source["file"]
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=DATA) as scratch:
            download = Path(scratch) / target.name
            subprocess.run(
                ["/usr/bin/curl", "--fail", "--show-error", "--silent", "--location",
                 "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "20",
                 "--max-time", "180", "--retry", "2", "--output", download, source["url"]],
                check=True,
            )
            if sha256(download) != source["sha256"]:
                raise RuntimeError(f"下载的 SHA-256 与 plan.json 不符：{source['url']}")
            download.rename(target)
    if sha256(target) != source["sha256"]:
        raise RuntimeError(f"本地压缩包的 SHA-256 与 plan.json 不符：{target}")
    return target


def command_output(command):
    return subprocess.check_output(command, stderr=subprocess.STDOUT, text=True).strip()


def json_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def input_manifest():
    """Record the exact local sources/settings used by this preparation."""
    files = [ROOT / "run.sh", PLAN]
    files += sorted(path for path in (ROOT / "conf").rglob("*") if path.is_file())
    files += sorted(path for path in (ROOT / "scripts").rglob("*")
                    if path.is_file() and path.suffix in (".py", ".c", ".sh"))
    return {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}


def build_environment():
    return {
        "system": platform.system(), "release": platform.release(),
        "machine": platform.machine(),
        "clang": command_output(["/usr/bin/clang", "--version"]),
        "cc": command_output(["/usr/bin/cc", "--version"]),
        "sdk_path": command_output(["/usr/bin/xcrun", "--show-sdk-path"]),
        "sdk_version": command_output(["/usr/bin/xcrun", "--show-sdk-version"]),
        "environment": {key: os.environ.get(key) for key in
                        ("CC", "CFLAGS", "CPPFLAGS", "LDFLAGS", "SDKROOT",
                         "MACOSX_DEPLOYMENT_TARGET", "PATH")},
    }


def cached_build(manifest_path, identity, artifacts):
    """No mtime inference: both build inputs and all output hashes must match."""
    if not manifest_path.is_file():
        return None
    try:
        record = json.loads(manifest_path.read_text(encoding="utf-8"))
        if record["input_digest"] != json_digest(identity):
            return None
        if any(not path.is_file() or sha256(path) != record["artifact_sha256"][name]
               for name, path in artifacts.items()):
            return None
        # A copied binary without its retained command/log evidence is rebuilt.
        if not (BUILD / record["build_log"]).is_file():
            return None
        return record
    except (OSError, ValueError, KeyError, TypeError):
        return None


def logged_build(commands, cwd, identity, kind):
    """Unique history directories preserve failures and prior successful builds."""
    history = BUILD / "history"
    history.mkdir(exist_ok=True)
    record_dir = Path(tempfile.mkdtemp(prefix=f"{time.strftime('%Y%m%d-%H%M%S')}-{kind}-",
                                     dir=history))
    command_records = [{"argv": [str(item) for item in command], "cwd": str(cwd)}
                       for command in commands]
    evidence = {"input_digest": json_digest(identity), "inputs": identity,
                "commands": command_records,
                "build_log": (record_dir / "build.log").relative_to(BUILD).as_posix()}
    write_json(record_dir / "commands.json", evidence)
    with (record_dir / "build.log").open("wb") as output:
        for command in commands:
            result = subprocess.run(command, cwd=cwd, stdout=output, stderr=subprocess.STDOUT)
            if result.returncode:
                write_json(record_dir / "failure.json",
                           {"argv": [str(item) for item in command],
                            "returncode": result.returncode})
                raise RuntimeError(f"{kind} 编译失败，完整命令和输出保留在 {record_dir}")
    return evidence, record_dir


def build_tools(nginx_source, version, rebuild=False):
    environment = build_environment()
    nginx_dir = BUILD / f"nginx-{version}"
    nginx = nginx_dir / "nginx"
    configure = ["./configure", "--with-http_gzip_static_module", "--with-debug",
                 "--without-http_rewrite_module"]
    make = ["/usr/bin/make", "-j", "4"]
    nginx_identity = {"source_sha256": sha256(nginx_source), "version": version,
                      "configure": configure, "make": make, "environment": environment}
    nginx_artifacts = {name: nginx_dir / name for name in ("nginx", "mime.types", "features.txt")}
    nginx_record = None if rebuild else cached_build(nginx_dir / "build-manifest.json",
                                                    nginx_identity, nginx_artifacts)
    nginx_rebuilt = nginx_record is None
    if nginx_rebuilt:
        print(f"在项目内从固定源码重新编译 Nginx {version}。", flush=True)
        with tempfile.TemporaryDirectory(dir=BUILD) as scratch:
            extract = ["/usr/bin/tar", "-xzf", str(nginx_source), "-C", scratch]
            subprocess.run(extract, check=True)
            source = Path(scratch) / f"nginx-{version}"
            nginx_record, record_dir = logged_build([configure, make], source, nginx_identity, "nginx")
            nginx_record["extract_command"] = extract
            staged_version = command_output([source / "objs/nginx", "-V"])
            if f"nginx/{version}" not in staged_version or "--with-http_gzip_static_module" not in staged_version:
                raise RuntimeError("新构建的 Nginx 版本或 gzip_static 模块不符。")
            staged = Path(scratch) / "ready"
            staged.mkdir()
            shutil.copy2(source / "objs/nginx", staged / "nginx")
            shutil.copy2(source / "conf/mime.types", staged / "mime.types")
            features = (source / "objs/ngx_auto_config.h").read_text()
            (staged / "features.txt").write_text(
                "\n".join(line for line in features.splitlines()
                          if line.startswith("#define NGX_HAVE_") and
                          ("SENDFILE" in line or "KQUEUE" in line)) + "\n"
            )
            nginx_record["artifact_sha256"] = {name: sha256(staged / name) for name in nginx_artifacts}
            nginx_record["nginx_V"] = staged_version
            write_json(record_dir / "build-manifest.json", nginx_record)
            nginx_dir.mkdir(exist_ok=True)
            for name in nginx_artifacts:
                (staged / name).replace(nginx_dir / name)
            write_json(nginx_dir / "build-manifest.json", nginx_record)

    nginx_version = command_output([nginx, "-V"])
    if f"nginx/{version}" not in nginx_version or "--with-http_gzip_static_module" not in nginx_version:
        raise RuntimeError("Nginx 版本或 gzip_static 模块与实验计划不符。")

    client = BUILD / "benchmark"
    source = ROOT / "scripts/benchmark.c"
    flags = ["-O2", "-std=c11", "-Wall", "-Wextra", "-Wno-deprecated-declarations"]
    link_flags = ["-lcurl", "-pthread"]
    client_identity = {"source_sha256": sha256(source), "compiler": "/usr/bin/clang",
                       "flags": flags, "link_flags": link_flags, "environment": environment}
    client_record = None if rebuild else cached_build(BUILD / "benchmark.build.json",
                                                      client_identity, {"benchmark": client})
    client_rebuilt = client_record is None
    if client_rebuilt:
        with tempfile.TemporaryDirectory(dir=BUILD) as scratch:
            staged_client = Path(scratch) / "benchmark"
            command = ["/usr/bin/clang"] + flags + [str(source), "-o", str(staged_client)] + link_flags
            client_record, record_dir = logged_build([command], ROOT, client_identity, "client")
            client_record["artifact_sha256"] = {"benchmark": sha256(staged_client)}
            write_json(record_dir / "build-manifest.json", client_record)
            staged_client.replace(client)
            write_json(BUILD / "benchmark.build.json", client_record)
    provenance = {
        "requested_rebuild": rebuild,
        "nginx_rebuilt": nginx_rebuilt, "client_rebuilt": client_rebuilt,
        "input_files_sha256": input_manifest(),
        "nginx": nginx_record, "client": client_record,
        "executed_binaries": {
            "nginx": {"path": str(nginx), "sha256": sha256(nginx)},
            "client": {"path": str(client), "sha256": sha256(client)},
        },
    }
    return nginx, client, nginx_version, provenance


def staged_html(archive, version, level):
    """Measure the offline creation of one deterministic .gz for each HTML page."""
    top = f"python-{version}-docs-html"
    docs = SITE / "docs"
    with zipfile.ZipFile(archive) as bundle:
        if not docs.exists():
            with tempfile.TemporaryDirectory(dir=DATA) as scratch:
                bundle.extractall(scratch)
                SITE.mkdir(exist_ok=True)
                (Path(scratch) / top).rename(docs)
        pages = sorted(
            (info for info in bundle.infolist() if info.filename.endswith(".html")),
            key=lambda info: info.filename,
        )

    original_bytes = compressed_bytes = allocated_bytes = 0
    started = time.perf_counter()
    cpu_start = time.process_time()
    for info in pages:
        original = docs / Path(info.filename).relative_to(top)
        payload = original.read_bytes()
        if len(payload) != info.file_size or zlib.crc32(payload) != info.CRC:
            raise RuntimeError(f"站点的原始网页与固定 ZIP 不符：{original}")
        compressed = original.with_name(original.name + ".gz")
        with tempfile.NamedTemporaryFile(dir=original.parent, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            try:
                with gzip.GzipFile(filename="", mode="wb", fileobj=temporary,
                                   compresslevel=level, mtime=0) as writer:
                    writer.write(payload)
                temporary.close()
                original_stat = original.stat()
                os.utime(temporary_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
                temporary_path.replace(compressed)
            finally:
                if temporary_path.exists():
                    temporary_path.unlink()
        stat = compressed.stat()
        original_bytes += len(payload)
        compressed_bytes += stat.st_size
        allocated_bytes += stat.st_blocks * 512
    return {
        "html_count": len(pages),
        "gzip_level": level,
        "wall_seconds": time.perf_counter() - started,
        "process_cpu_seconds": time.process_time() - cpu_start,
        "html_original_bytes": original_bytes,
        "gzip_added_bytes": compressed_bytes,
        "gzip_allocated_bytes": allocated_bytes,
        "python_zlib": zlib.ZLIB_RUNTIME_VERSION,
    }


def prepare(plan, rebuild=False):
    DATA.mkdir(exist_ok=True)
    BUILD.mkdir(exist_ok=True)
    zip_source = get_archive(plan["python_docs"])
    nginx_source = get_archive(plan["nginx"])
    nginx, client, nginx_version, provenance = build_tools(
        nginx_source, plan["nginx"]["version"], rebuild=rebuild)
    print(nginx_version, flush=True)
    print("校验 HTML 原件并生成发布用 .gz。", flush=True)
    stats = staged_html(zip_source, plan["python_docs"]["version"], plan["gzip_level"])
    shutil.copyfile(ROOT / "conf/home.html", SITE / "index.html")
    stats["build_provenance"] = provenance
    stats["python_docs"] = dict(plan["python_docs"], bytes=zip_source.stat().st_size)
    stats["nginx_source"] = dict(plan["nginx"], bytes=nginx_source.stat().st_size)
    stats["measured_pages"] = [
        dict(entry, local_bytes=(SITE / entry["uri"].lstrip("/")).stat().st_size)
        for entry in plan["pages"]
    ]
    return nginx, client, zip_source, stats
