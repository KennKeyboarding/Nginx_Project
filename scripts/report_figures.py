"""Generate report figures from saved rounds; do not run or modify benchmarks.

Requires matplotlib==3.10.8. On macOS the default Chinese font is Hiragino Sans GB.
The JSON manifest records every plotted observation and the source/image hashes.
"""

import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import median
import tempfile

os.environ.setdefault("MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "nginx-report-mpl"))
import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
from matplotlib.ticker import MaxNLocator, FuncFormatter

GROUPS = ("baseline", "A", "B", "AB")
LABELS = {"baseline": "基线", "A": "A", "B": "B", "AB": "A+B"}
INK, BLUE, TEAL, GRAY = "#202B33", "#2A6184", "#287B74", "#697880"
LIGHT, GRID = "#9BB8CC", "#DFE5E9"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def csv_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def configure_font(name):
    font_manager.findfont(name, fallback_to_default=False)
    plt.rcParams.update({
        "font.family": name, "font.size": 13.5, "axes.titlesize": 15,
        "axes.labelsize": 13, "xtick.labelsize": 11.5, "ytick.labelsize": 13,
        "text.color": INK, "axes.labelcolor": INK, "xtick.color": GRAY,
        "ytick.color": INK, "axes.edgecolor": GRID, "axes.unicode_minus": False,
        "savefig.facecolor": "white", "figure.facecolor": "white",
    })


def panel_data(rows, summary, load, metric, unit):
    result = {"id": f"{load}_{metric}", "workload": load, "metric": metric,
              "unit": unit, "groups": []}
    for group in GROUPS:
        rr = sorted((r for r in rows if r["workload"] == load and r["group"] == group),
                    key=lambda r: int(r["round"]))
        assert [int(r["round"]) for r in rr] == [1, 2, 3, 4]
        values = []
        for r in rr:
            if metric in ("cpu_user_cost", "cpu_sys_cost"):
                cpu = float(r["server_user_s" if metric == "cpu_user_cost" else "server_sys_s"])
                v = cpu * (1e6 / int(r["ok"]) if load == "html"
                           else 2**30 / int(r["body_bytes_ok"]))
            elif metric == "cpu_cost":
                v = (float(r["server_user_s"]) + float(r["server_sys_s"])) * (
                    1e6 / int(r["ok"]) if load == "html" else 2**30 / int(r["body_bytes_ok"]))
            elif metric == "throughput":
                work = int(r["ok"]) if load == "html" else int(r["body_bytes_ok"]) / 2**20
                v = work / float(r["wall_s"])
            else:
                v = float(r[metric])
            assert math.isclose(v, float(r[metric]), rel_tol=1e-9, abs_tol=1e-12)
            values.append(v)
        data = {"group": group, "values": values, "median": median(values),
                "minimum": min(values), "maximum": max(values)}
        sr = summary[load, group, metric]
        for key in ("median", "minimum", "maximum"):
            assert math.isclose(data[key], float(sr[key]), rel_tol=1e-9, abs_tol=1e-12)
        result["groups"].append(data)
    return result


def number(v):
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:.1f}"
    if abs(v) >= 1:
        return f"{v:.2f}"
    if abs(v) >= .01:
        return f"{v:.3f}"
    return f"{v:.5f}"


def point_panel(ax, data, title, xlabel, *, compact=False):
    ax.set_title(title, loc="left", pad=16, fontweight="bold", fontsize=14 if compact else 15)
    high = max(r["maximum"] for r in data["groups"])
    ax.set_xlim(0, high * 1.08)
    ax.set_ylim(-.6, 3.6)
    ax.invert_yaxis()
    ax.set_yticks(range(4), [LABELS[g] for g in GROUPS])
    ax.xaxis.set_major_locator(MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.4f}".rstrip('0').rstrip('.')
                                               if v else "0"))
    ax.set_xlabel(xlabel, labelpad=10, fontsize=12.5 if compact else 13)
    ax.grid(axis="x", color=GRID, linewidth=.8)
    ax.set_axisbelow(True)
    for spine in ("top", "right", "left"):
        ax.spines[spine].set_visible(False)
    ax.tick_params(axis="y", length=0, pad=8)
    ax.tick_params(axis="x", length=3)
    for y, row in enumerate(data["groups"]):
        ax.plot([row["minimum"], row["maximum"]], [y, y], color=BLUE, linewidth=2, zorder=2)
        ax.scatter(row["values"], [y + d for d in (-.105, -.035, .035, .105)],
                   s=29 if compact else 36, facecolors="white", edgecolors=BLUE, linewidths=1.1,
                   zorder=3)
        ax.scatter([row["median"]], [y], s=40 if compact else 50, marker="D",
                   color=BLUE, zorder=4)
        ax.text(1.025, y, number(row["median"]), transform=ax.get_yaxis_transform(),
                ha="left", va="center", fontsize=11.5 if compact else 12, color=INK)
    ax.text(1.025, 1.03, "中位数", transform=ax.transAxes, fontsize=10.5,
            ha="left", color=GRAY)


def legend(fig, y=.025):
    handles = [Line2D([], [], marker="o", linestyle="none", markerfacecolor="white",
                      markeredgecolor=BLUE, label="每轮观察"),
               Line2D([], [], marker="D", color=BLUE, linewidth=1.7, label="中位数及最小—最大值")]
    fig.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, y), ncol=2,
               frameon=False, fontsize=11.5, handlelength=2.1, columnspacing=2.4)


def save(fig, path, panels):
    width, height = (int(round(v * 150)) for v in fig.get_size_inches())
    fig.savefig(path, dpi=150, metadata={"Software": "matplotlib " + matplotlib.__version__})
    plt.close(fig)
    return {"sha256": sha(path), "width_px": width, "height_px": height, "panels": panels}


def performance(out, load, panels):
    fig, axes = plt.subplots(1, 2, figsize=(10, 650/150))
    fig.subplots_adjust(left=.075, right=.89, top=.82, bottom=.24, wspace=.65)
    if load == "html":
        titles = ["HTML 成功吞吐  ↑", "HTTP P95 响应时间  ↓"]
        units = ["请求/秒", "毫秒"]
    else:
        titles = ["ZIP 有效吞吐  ↑", "ZIP 单位 worker CPU  ↓"]
        units = ["MiB/s", "CPU 秒/GiB"]
    for ax, data, title, unit in zip(axes, panels, titles, units):
        point_panel(ax, data, title, unit)
    legend(fig)
    return save(fig, out / f"{load}_performance.png", panels)


def cpu_breakdown(out, panels):
    fig, axes = plt.subplots(2, 2, figsize=(10, 780/150))
    fig.subplots_adjust(left=.075, right=.895, top=.89, bottom=.16, hspace=.95, wspace=.67)
    titles = ["HTML 用户态 CPU", "HTML 系统态 CPU", "ZIP 用户态 CPU", "ZIP 系统态 CPU"]
    units = ["毫秒/千请求", "毫秒/千请求", "秒/GiB", "秒/GiB"]
    for ax, data, title, unit in zip(axes.flat, panels, titles, units):
        point_panel(ax, data, title, unit, compact=True)
    legend(fig, y=-.002)
    return save(fig, out / "cpu_breakdown.png", panels)


def combination(out, rows, pairs):
    fig, axes = plt.subplots(1, 2, figsize=(10, 600/150))
    fig.subplots_adjust(left=.125, right=.98, top=.83, bottom=.21, wspace=.35)
    panels = []
    for ax, load, old, title, color in zip(axes, ("html", "zip"), ("A", "B"),
            ("HTML：A+B 相对 A", "ZIP：A+B 相对 B"), (BLUE, TEAL)):
        rr = {(int(r["round"]), r["group"]): float(r["throughput"])
              for r in rows if r["workload"] == load}
        values = [100 * (rr[i, "AB"] / rr[i, old] - 1) for i in (1, 2, 3, 4)]
        baseline = median([rr[i, old] for i in (1, 2, 3, 4)])
        ratio = 100 * (median([rr[i, "AB"] for i in (1, 2, 3, 4)]) / baseline - 1)
        pp = pairs[load, old, "AB", "throughput"]
        for v, saved in zip(values, json.loads(pp["by_round_pct"])):
            assert math.isclose(v, saved, rel_tol=1e-9, abs_tol=1e-12)
        panels.append({"id": f"{load}_{old}_AB", "workload": load, "from": old, "to": "AB",
                       "metric": "throughput_change_pct", "rounds": [1, 2, 3, 4], "values": values,
                       "median": median(values), "ratio_of_group_medians_pct": ratio})
        ax.set_title(title, loc="left", fontweight="bold", pad=15)
        ax.set_ylim(-24, 46)
        ax.set_xlim(.55, 4.45)
        ax.set_xticks([1, 2, 3, 4], ["第1轮", "第2轮", "第3轮", "第4轮"])
        ax.set_yticks([-20, 0, 20, 40], ["-20%", "0", "+20%", "+40%"])
        ax.axhline(0, color=GRAY, linewidth=1.3, linestyle="--")
        ax.grid(axis="y", color=GRID, linewidth=.8)
        ax.set_axisbelow(True)
        for spine in ("top", "right", "left"):
            ax.spines[spine].set_visible(False)
        ax.tick_params(axis="y", length=0)
        ax.vlines([1, 2, 3, 4], 0, values, color=color, alpha=.5, linewidth=2)
        ax.scatter([1, 2, 3, 4], values, s=65, color=color, zorder=3)
        for i, value in enumerate(values, 1):
            ax.annotate(f"{value:+.1f}%", (i, value), xytext=(0, 8 if value >= 0 else -8),
                        textcoords="offset points", ha="center", va="bottom" if value >= 0 else "top",
                        fontsize=12, color=color)
    axes[0].set_ylabel("同轮吞吐变化", labelpad=9)
    return save(fig, out / "combination.png", panels)


def processing_paths(out):
    fig, ax = plt.subplots(figsize=(10, 550/150))
    fig.subplots_adjust(left=.005, right=.995, top=.99, bottom=.01)
    ax.set_xlim(0, 15)
    ax.set_ylim(0, 5.5)
    ax.axis("off")

    def box(x, y, w, h, label, accent=False):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.06,rounding_size=0.05",
                                   linewidth=1.2, edgecolor=BLUE if accent else "#A5B4BF",
                                   facecolor="#EAF2F7" if accent else "#F8FAFB"))
        ax.text(x+w/2, y+h/2, label, ha="center", va="center", fontsize=12.2,
                color=INK, linespacing=1.4)

    def arrow(x1, y1, x2, y2, color=GRAY):
        ax.add_patch(FancyArrowPatch((x1,y1), (x2,y2), arrowstyle="-|>",
                                    mutation_scale=13, linewidth=1.3, color=color))

    ax.text(.15, 4.68, "动态 gzip", fontsize=13, fontweight="bold", va="center")
    for x, w, label, accent in [(2.15, 2.1, "HTML 原文件", False),
                                 (5.1, 2.7, "请求时读取并压缩", True),
                                 (8.65, 2.1, "压缩响应", False),
                                 (11.65, 2.2, "客户端", False)]:
        box(x, 4.26, w, .83, label, accent)
    for a,b in [(4.35,5), (7.9,8.55), (10.85,11.55)]:
        arrow(a,4.68,b,4.68)
    ax.text(.15, 3.14, "预压缩 A", fontsize=13, fontweight="bold", va="center")
    for x,w,label,accent in [(2.15,1.65,"HTML",False),(4.35,2.5,"发布时 gzip",True),
                              (7.45,1.65,".gz",False),(9.7,2.25,"静态发送",False),
                              (12.55,1.85,"客户端",False)]:
        box(x, 2.72, w, .83, label, accent)
    for a,b in [(3.9,4.25),(6.95,7.35),(9.2,9.6),(12.05,12.45)]:
        arrow(a,3.14,b,3.14)
    ax.text(5.6, 2.38, "每次发布执行一次", fontsize=10.7, ha="center", color=GRAY)
    ax.text(.15, 1.15, "发送路径 B", fontsize=13, fontweight="bold", va="center")
    box(2.15, .73, 2.3, .83, "现成 .gz / ZIP")
    box(5.65, 1.15, 4.15, .73, "off：读取文件后发送")
    box(5.65, .17, 4.15, .73, "on：调用 sendfile()", True)
    box(11.65, .73, 2.2, .83, "客户端")
    arrow(4.55, 1.15, 5.55, 1.52)
    arrow(4.55, 1.15, 5.55, .53)
    arrow(9.9, 1.52, 11.55, 1.15)
    arrow(9.9, .53, 11.55, 1.15)
    return save(fig, out / "processing_paths.png", [])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--font", default="Hiragino Sans GB", help="Installed font with Chinese glyphs")
    args = parser.parse_args()
    run, out = args.run.resolve(), args.out.resolve()
    if out == run or run in out.parents:
        parser.error("报告配图必须写入批次目录之外，保留原批次文件。")
    out.mkdir(parents=True, exist_ok=True)
    configure_font(args.font)
    rows = csv_rows(run / "rounds.csv")
    assert len(rows) == 32 and all(r["status"] == "valid" for r in rows)
    summary = {(r["workload"], r["group"], r["metric"]): r for r in csv_rows(run / "summary.csv")}
    pairs = {(r["workload"], r["from"], r["to"], r["metric"]): r for r in csv_rows(run / "paired.csv")}
    data = lambda l,m,u: panel_data(rows, summary, l, m, u)
    figures = {}
    figures["processing_paths.png"] = processing_paths(out)
    figures["html_performance.png"] = performance(out, "html", [data("html","throughput","req/s"), data("html","p95_ms","ms")])
    figures["zip_performance.png"] = performance(out, "zip", [data("zip","throughput","MiB/s"), data("zip","cpu_cost","s/GiB")])
    figures["cpu_breakdown.png"] = cpu_breakdown(out, [data(l,m,u) for l,m,u in (
        ("html","cpu_user_cost","ms/1000 requests"),("html","cpu_sys_cost","ms/1000 requests"),
        ("zip","cpu_user_cost","s/GiB"),("zip","cpu_sys_cost","s/GiB"))])
    figures["combination.png"] = combination(out, rows, pairs)
    manifest = {"schema_version": 1, "run": str(run), "matplotlib_version": matplotlib.__version__,
                "font": args.font, "generator_sha256": sha(Path(__file__)),
                "inputs_sha256": {name: sha(run/name) for name in ("rounds.csv","summary.csv","paired.csv")},
                "figures": figures}
    manifest["sources_sha256"] = dict(manifest["inputs_sha256"])
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n', encoding="utf-8")
    print(json.dumps({"output": str(out), "figures": list(figures), "input_status": "matched_saved_results"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
