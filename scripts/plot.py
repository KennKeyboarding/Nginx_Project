"""Draw the four summary panels using stdlib and macOS sips."""

from math import ceil, floor, log10
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

W, H = 1500, 820
INK = (0.09, 0.17, 0.24)
MUTED = (0.28, 0.36, 0.42)
RULE = (0.87, 0.90, 0.93)
BLUE = (0.13, 0.34, 0.53)


def rgb(color):
    return " ".join(str(component) for component in color)


def text(commands, x, y, value, size, *, color=INK, bold=False):
    literal = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    font = "F2" if bold else "F1"
    commands.append(f"{rgb(color)} rg BT /{font} {size} Tf {x:.2f} {y:.2f} Td ({literal}) Tj ET")


def line(commands, x1, y1, x2, y2, color=RULE, width=2):
    commands.append(f"{rgb(color)} RG {width} w {x1:.2f} {y1:.2f} m {x2:.2f} {y2:.2f} l S")


def point(commands, x, y, r=8):
    # Four cubic Bezier curves form the marker.
    k = r * 0.5523
    commands.append(
        f"{rgb(BLUE)} rg {x+r:.2f} {y:.2f} m "
        f"{x+r:.2f} {y+k:.2f} {x+k:.2f} {y+r:.2f} {x:.2f} {y+r:.2f} c "
        f"{x-k:.2f} {y+r:.2f} {x-r:.2f} {y+k:.2f} {x-r:.2f} {y:.2f} c "
        f"{x-r:.2f} {y-k:.2f} {x-k:.2f} {y-r:.2f} {x:.2f} {y-r:.2f} c "
        f"{x+k:.2f} {y-r:.2f} {x+r:.2f} {y-k:.2f} {x+r:.2f} {y:.2f} c f"
    )


def ticks(low, high):
    span = max(high - low, high * 0.05, 0.001)
    step_guess = span / 4
    magnitude = 10 ** floor(log10(step_guess))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= step_guess)
    start = floor(max(0, low - 0.09 * span) / step)
    end = ceil((high + 0.09 * span) / step)
    return [i * step for i in range(start, end + 1)]


def panel(commands, left, top, title, unit, rows):
    text(commands, left, top, title, 33, bold=True)
    text(commands, left, top - 35, unit, 24, color=MUTED)
    labels = ticks(min(r["minimum"] for r in rows), max(r["maximum"] for r in rows))
    x0, x1, bottom = left + 116, left + 648, top - 275

    def xpos(value):
        return x0 + (x1 - x0) * (value - labels[0]) / (labels[-1] - labels[0])

    for value in labels:
        px = xpos(value)
        line(commands, px, bottom, px, top - 62)
        shown = f"{value:,.4f}".rstrip("0").rstrip(".")
        text(commands, px - len(shown) * 6, bottom - 29, shown, 23, color=MUTED)
    line(commands, x0, bottom, x1, bottom, MUTED, 1.4)
    for index, row in enumerate(rows):
        y = top - 89 - 49 * index
        label = {"baseline": "Base", "AB": "A+B"}.get(row["group"], row["group"])
        text(commands, left, y - 8, label, 25)
        lo, hi = xpos(row["minimum"]), xpos(row["maximum"])
        line(commands, lo, y, hi, y, BLUE, 4)
        for edge in (lo, hi):
            line(commands, edge, y - 7, edge, y + 7, BLUE, 3)
        point(commands, xpos(row["median"]), y)


def pdf_bytes(commands):
    """Package PDF drawing operators in a one-page vector document."""
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] "
         "/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>").encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    start = len(result)
    result.extend(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return result


def render_chart(summaries, output):
    commands = [f"1 1 1 rg 0 0 {W} {H} re f"]
    for load, metric, left, top, title, unit in (
        ("html", "throughput", 44, 755, "HTML throughput", "requests/s"),
        ("html", "p95_ms", 808, 755, "HTML P95 latency", "ms per completed HTTP request"),
        ("zip", "throughput", 44, 377, "ZIP throughput", "MiB/s of validated ZIP payload"),
        ("zip", "cpu_cost", 808, 377, "ZIP worker CPU cost", "CPU s/GiB of validated ZIP payload"),
    ):
        rows = [r for r in summaries if r["workload"] == load and r["metric"] == metric]
        panel(commands, left, top, title, unit, rows)
    line(commands, 45, 24, 98, 24, BLUE, 4)
    point(commands, 72, 24, r=6)
    text(commands, 115, 17, "Median and min-max over the four rounds", 23, color=MUTED)
    with TemporaryDirectory(dir=output.parent) as directory:
        pdf = Path(directory) / "chart.pdf"
        pdf.write_bytes(pdf_bytes(commands))
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", str(pdf), "--out", str(output)],
                       check=True, capture_output=True)


def render_cpu_chart(summaries, output):
    """Keep each component on its own scale; do not stack separate medians."""
    commands = [f"1 1 1 rg 0 0 {W} {H} re f"]
    for load, metric, left, top, title, unit in (
        ("html", "cpu_user_cost", 44, 755, "HTML user CPU", "CPU ms / 1,000 completed requests"),
        ("html", "cpu_sys_cost", 808, 755, "HTML system CPU", "CPU ms / 1,000 completed requests"),
        ("zip", "cpu_user_cost", 44, 377, "ZIP user CPU", "CPU s / GiB of validated ZIP payload"),
        ("zip", "cpu_sys_cost", 808, 377, "ZIP system CPU", "CPU s / GiB of validated ZIP payload"),
    ):
        rows = [r for r in summaries if r["workload"] == load and r["metric"] == metric]
        panel(commands, left, top, title, unit, rows)
    text(commands, 44, 17, "Per-round normalization, then component medians and min-max; separate axis scales", 23,
         color=MUTED)
    with TemporaryDirectory(dir=output.parent) as directory:
        pdf = Path(directory) / "cpu.pdf"
        pdf.write_bytes(pdf_bytes(commands))
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", str(pdf), "--out", str(output)],
                       check=True, capture_output=True)
