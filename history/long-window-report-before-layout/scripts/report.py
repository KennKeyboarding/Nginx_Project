"""Build the editable report from the exact batch that it cites."""

import argparse
import csv
import hashlib
import re
from statistics import median
import json
from pathlib import Path
import sys

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Inches, Pt, RGBColor

PROJECT = Path(__file__).resolve().parent.parent
OLD = PROJECT / "runs/20261119-015858-formal-1nchmx32"
PILOT = PROJECT / "runs/20261119-015658-pilot-3w3x0aa_"
FIRST_PILOT = PROJECT / "runs/diagnostics/20261119-015030-pilot-jc1dvrmf"
TITLE = "Nginx 静态文档服务的性能优化：网页预压缩与文件发送路径的实测比较"
GROUPS = {"baseline": "基线", "A": "A", "B": "B", "AB": "A+B"}
ZH_FONT, LATIN_FONT = "Hiragino Sans GB", "Arial"
INK, MUTED, NAVY = "18242E", "456071", "223F55"


def csv_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def text_font(font, size, color=INK, bold=False):
    font.name = LATIN_FONT
    font.size = Pt(size)
    font.bold = bold
    font.color.rgb = RGBColor.from_string(color)


def style_font(style, size, color=INK, bold=False):
    text_font(style.font, size, color, bold)
    props = style.element.get_or_add_rPr()
    fonts = props.get_or_add_rFonts()
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn(f"w:{key}"), None)
    fonts.set(qn("w:eastAsia"), ZH_FONT)


def style_setup(doc):
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin, section.bottom_margin = Inches(0.72), Inches(0.62)
    section.left_margin, section.right_margin = Inches(0.80), Inches(0.80)
    section.footer_distance = Inches(0.34)
    grid = section._sectPr.find(qn("w:docGrid"))
    if grid is not None:
        section._sectPr.remove(grid)
    st = doc.styles
    for name, size, color, bold, before, after, spacing in (
        ("Normal", 11.2, INK, False, 0, 8, 1.19),
        ("Title", 21, "000000", True, 0, 14, 1.10),
        ("Heading 1", 15, "000000", True, 12, 7, 1.13),
        ("Heading 2", 11.8, "000000", True, 9, 5, 1.13),
        ("Caption", 9.4, MUTED, False, 5, 5, 1.10),
    ):
        item = st[name]
        style_font(item, size, color, bold)
        layout = item.paragraph_format
        layout.space_before, layout.space_after = Pt(before), Pt(after)
        layout.line_spacing = Pt(18.5) if name == "Normal" else spacing
        layout.keep_together = True
        if name.startswith("Heading") or name == "Title":
            layout.keep_with_next = True
        border = item.element.xpath("./w:pPr/w:pBdr")
        if border:
            border[0].getparent().remove(border[0])
    for name, size, color, after in (
        ("Course", 10, MUTED, 8), ("Reference", 9.6, INK, 5),
        ("Table Text", 9.7, INK, 0), ("Footer Note", 8.7, MUTED, 0),
    ):
        item = st.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        item.base_style = st["Normal"]
        style_font(item, size, color)
        item.paragraph_format.space_after = Pt(after)
        item.paragraph_format.line_spacing = Pt(14) if name == "Reference" else 1.12
    footer = section.footer.paragraphs[0]
    footer.style = st["Footer Note"]
    footer.paragraph_format.tab_stops.add_tab_stop(Inches(6.9), WD_TAB_ALIGNMENT.RIGHT)
    footer.add_run("软件系统优化课程项目\t")
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    footer._p.append(fld)


def add_table(doc, headings, rows, widths, left_columns=()):
    table = doc.add_table(rows=0, cols=len(headings))
    table.alignment, table.autofit = WD_TABLE_ALIGNMENT.CENTER, False
    for col, width in zip(table.columns, widths):
        col.width = Inches(width)
    props = table._tbl.tblPr
    size = props.first_child_found_in("w:tblW")
    size.set(qn("w:type"), "dxa")
    size.set(qn("w:w"), str(round(sum(widths) * 1440)))
    edges = OxmlElement("w:tblBorders")
    for tag in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement(f"w:{tag}")
        for name, value in (("val", "single"), ("sz", "6"), ("color", "D9D9D9")):
            edge.set(qn(f"w:{name}"), value)
        edges.append(edge)
    props.append(edges)
    margins = OxmlElement("w:tblCellMar")
    for side, padding in (("top", "62"), ("bottom", "62"), ("left", "92"), ("right", "92")):
        margin = OxmlElement(f"w:{side}")
        margin.set(qn("w:w"), padding)
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    props.append(margins)
    for index, values in enumerate([headings, *rows]):
        row = table.add_row()
        row_props = row._tr.get_or_add_trPr()
        row_props.append(OxmlElement("w:cantSplit"))
        if index == 0:
            row_props.append(OxmlElement("w:tblHeader"))
        for col, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Inches(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            shade = OxmlElement("w:shd")
            shade.set(qn("w:fill"), "294A62" if index == 0 else ("F2F6F8" if index % 2 == 0 else "FFFFFF"))
            cell._tc.get_or_add_tcPr().append(shade)
            para = cell.paragraphs[0]
            para.style = doc.styles["Table Text"]
            para.alignment = (WD_ALIGN_PARAGRAPH.LEFT if col in left_columns
                              else WD_ALIGN_PARAGRAPH.CENTER)
            lines = str(value).split("\n")
            for line_number, line in enumerate(lines):
                if line_number:
                    para.add_run().add_break()
                run = para.add_run(line)
                if index == 0:
                    text_font(run.font, 9.6, "FFFFFF", True)
                elif line_number:
                    text_font(run.font, 8.6, MUTED)
    return table


def caption(doc, value, after=False):
    p = doc.add_paragraph(value, "Caption")
    p.paragraph_format.keep_with_next = not after
    return p


def reference(doc, prefix, label, url=None):
    p = doc.add_paragraph(prefix, "Reference")
    if url is None:
        p.add_run(label)
        return
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), p.part.relate_to(url, RT.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    formatting = OxmlElement("w:rPr")
    for tag, value in (("color", "1D527D"), ("u", "single")):
        node = OxmlElement(f"w:{tag}")
        node.set(qn("w:val"), value)
        formatting.append(node)
    run.append(formatting)
    word = OxmlElement("w:t")
    word.text = label
    run.append(word)
    link.append(run)
    p._p.append(link)


class Batch:
    """Use only saved evidence; never substitute current machine observations."""
    def __init__(self, root):
        self.root = root
        self.meta = read_json(root / 'metadata.json')
        self.plan = self.meta['plan']
        self.prep = read_json(root / 'preparation.json')
        self.env = read_json(root / 'environment.json')
        self.verify = read_json(root / 'verification.json')
        self.rows = csv_rows(root / 'rounds.csv')
        self.stats = {(r['workload'], r['group'], r['metric']): r
                      for r in csv_rows(root / 'summary.csv')}
        self.pairs = {(r['workload'], r['from'], r['to'], r['metric']): r
                      for r in csv_rows(root / 'paired.csv')}

    def v(self, load, group, metric, col='median'):
        return float(self.stats[(load, group, metric)][col])

    def f(self, load, group, metric, digits=1):
        return f'{self.v(load, group, metric):,.{digits}f}'

    def span(self, load, group, metric, digits=1):
        return f"{self.v(load, group, metric):,.{digits}f}\n(" + '–'.join(
            f'{self.v(load, group, metric, key):,.{digits}f}' for key in ('minimum','maximum')) + ')'

    def change(self, load, old, new, metric='throughput'):
        return 100 * (self.v(load, new, metric) / self.v(load, old, metric) - 1)

    def pair(self, load, old, new, metric='throughput'):
        return self.pairs[(load, old, new, metric)]

    def pair_span(self, load, old, new, metric='throughput'):
        p = self.pair(load, old, new, metric)
        return f"{float(p['min_change_pct']):+.1f}% 至 {float(p['max_change_pct']):+.1f}%"

    def component(self, load, group, which):
        values = []
        for r in self.rows:
            if r['workload'] == load and r['group'] == group:
                factor = 1e6 / int(r['ok']) if load == 'html' else 2**30 / int(r['body_bytes_ok'])
                values.append(float(r['server_user_s' if which == 'user' else 'server_sys_s']) * factor)
        return median(values)

    def count(self, load):
        return sum(int(r['ok']) for r in self.rows if r['workload'] == load)

    def max_thread(self, load):
        return max(float(r['client_max_thread_pct']) for r in self.rows if r['workload'] == load)

    def gzip_bytes(self, group):
        return {r['uri']: r['received_bytes'] for r in self.verify[group]
                if r['uri'].startswith('/docs/') and r['accept_encoding'] == 'gzip'}


def effect(change):
    return f"{'增加' if change >= 0 else '减少'} {abs(change):.1f}%"


def direction_statement(batch, load, old, new):
    pair = batch.pair(load, old, new)
    low, high = float(pair['min_change_pct']), float(pair['max_change_pct'])
    if low <= 0 <= high:
        return '四轮变化跨过零，未显示一致的吞吐改善。'
    if low > 0:
        return '四轮吞吐均增加，但这只是本批条件下的方向一致，不能推广为所有负载的规律。'
    return '四轮吞吐均下降，但仅凭这些样本还不能确定原因或跨批次稳定性。'


def figure(doc, path, caption_text):
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.line_spacing = 1.0
    para.paragraph_format.space_after = Pt(1)
    para.paragraph_format.keep_with_next = True
    image = para.add_run().add_picture(str(path), width=Inches(6.85))
    image._inline.docPr.set('descr', caption_text)
    caption(doc, caption_text, after=True)


def build_report(run, old_run, output, facts_out=None):
    new, old = Batch(run), Batch(old_run)
    audit = read_json(run / 'audit.json')
    calibration = read_json(run / 'calibration.json')
    if audit.get('status') != 'valid':
        raise ValueError('报告只接受审计通过的正式批次。')
    if new.meta['mode'] != 'formal' or len(new.plan['formal_order']) != 4:
        raise ValueError('此报告叙述限定为四轮正式实验。')
    for load in ('html','zip'):
        if audit['totals'][load]['requests'] != new.count(load):
            raise ValueError('报告的成功计数与审计不一致。')
        if audit['totals'][load]['errors'] or audit['totals'][load]['new_connections']:
            raise ValueError('报告不能将错误或重连批次表述为正常结果。')
    counts = new.meta['calibrated_requests_per_thread']
    if counts != calibration['counts']:
        raise ValueError('校准记录与正式锁定次数不一致。')
    threads = new.plan['concurrency']
    window_min = min(float(r['wall_s']) for r in new.rows)
    window_max = max(float(r['wall_s']) for r in new.rows)
    target = calibration['target_seconds']
    prep, clock, hw = new.prep, new.env['cpu_clock_check'], new.env['hardware']
    level = new.plan['gzip_level']
    initial = next(r for r in csv_rows(FIRST_PILOT / 'rounds.csv')
                   if r['group'] == 'AB' and r['workload'] == 'zip')
    pilot = {(r['group'], r['workload']): r for r in csv_rows(PILOT / 'rounds.csv')}
    cpu_delta_us = abs(clock['converted_s'] - clock['getrusage_s']) * 1e6
    doc = Document()
    doc.core_properties.title = TITLE
    doc.core_properties.subject = '软件系统优化课程项目 长窗口复核版'
    doc.core_properties.author = ''
    doc.core_properties.comments = ''
    style_setup(doc)
    p = doc.add_paragraph
    pending_page = False
    def heading(text, level):
        nonlocal pending_page
        paragraph = doc.add_heading(text, level)
        if pending_page:
            paragraph.paragraph_format.page_break_before = True
            pending_page = False
        return paragraph
    h1 = lambda text: heading(text, 1)
    h2 = lambda text: heading(text, 2)
    def page():
        nonlocal pending_page
        pending_page = True
    p('《软件系统优化》课程项目  2026 年 12 月 4 日复核版', 'Course')
    title = p(style='Title')
    title.add_run('Nginx 静态文档服务的性能优化：')
    title.add_run().add_break()
    title.add_run('网页预压缩与文件发送路径的实测比较')
    intro = p()
    intro.add_run('摘要　').bold = True
    intro.add_run(
        '本项目用 Nginx 提供 Python 官方 HTML 文档及原始离线 ZIP，比较发布时预压缩和文件发送路径两项优化。'
        f'在原批次基础上追加四组各四轮的长窗口复核，每个计时窗口实际为 {window_min:.2f}–{window_max:.2f} 秒。'
        f"基线与 A 的 HTML 成功吞吐为 {new.f('html','baseline','throughput',0)} 和 {new.f('html','A','throughput',0)} 请求/秒，"
        f"P95 为 {new.f('html','baseline','p95_ms',3)} 和 {new.f('html','A','p95_ms',3)} ms。"
        f"基线改为 B 后，ZIP 有效吞吐{effect(new.change('zip','baseline','B'))}，单位数据 worker CPU "
        f"{effect(new.change('zip','baseline','B','cpu_cost'))}。数字限定于本机回环、单 worker、四条长连接和预热后的文件。")
    h1('一 项目背景与研究目标')
    p('文档服务中，在线查阅关注一次请求能否迅速完成，离线下载关注完整资料的传输效率。'
      '两类请求共享资料来源，但服务成本不同。固定网页可以提前计算压缩表示，ZIP 则已经是准备好的文件。'
      '因此，本项目分别检验重复在线压缩的成本，以及改变静态文件发送方式的作用；所有性能比较都以响应内容正确为前提。')
    caption(doc, '表 1  人为构造的 HTML 请求清单')
    add_table(doc, ('页面','请求路径','原始字节','比例'),
              [(r['name'], r['uri'], f"{r['local_bytes']:,}", f"{100*r['weight']/sum(x['weight'] for x in prep['measured_pages']):.0f}%")
               for r in prep['measured_pages']], (1.25,3.42,1.25,0.98),(0,1))
    p('四页覆盖首页、教程和不同体量的库参考。4:3:2:1 是为反复访问较小页面、同时保留大页面而设定的实验分布，'
      '并非真实用户日志。测量对象仅为 HTML 正文，一次请求的延迟止于正文接收完成，不包括浏览器解压、解析、其他资源和渲染。')
    p(f"离线下载使用同一版本的官方 ZIP，大小 {prep['python_docs']['bytes']:,} B（{prep['python_docs']['bytes']/2**20:.2f} MiB）。"
      '选择已经压缩的 ZIP，是为了固定有效文件内容，并在该路由明确关闭动态 gzip 和 gzip_static。'
      '这样，sendfile 对照中的差异不会混入再次 HTTP 压缩的计算与数据量变化。')

    page()
    h1('二 资料依据与研究方案')
    p('Nginx 官方文档把 gzip 描述为请求响应阶段的压缩过滤器[2]，把 gzip_static 描述为选择现成 .gz 文件的模块[3]。'
      '据此，优化 A 将固定网页的压缩计算提前到发布阶段，属于应用与发布阶段优化。'
      'sendfile 指令控制 sendfile() 的使用[4]；Darwin 接口将常规文件描述符中的内容发送到流套接字[5]。'
      '优化 B 因此作用于操作系统文件发送路径。两项都由 Nginx 配置启用，但改变的环节不同。')
    caption(doc, '表 2  资料提供的机制与本项目的检验方式')
    add_table(doc, ('机制','适用条件','采用与检验','本机观察与边界'),[
        ('动态 gzip','请求时压缩响应','作为网页基线；观察用户态 CPU','基线网页主要消耗用户态 CPU；机制不能预告具体倍数'),
        ('gzip_static','固定网页有同步更新的 .gz','同压缩等级；核对解压内容、时间与空间','用户态 CPU 明显降低；页面更新须同步更新副本'),
        ('sendfile()','现成文件与受支持的系统接口','固定 ZIP；核对路径日志及单位数据 CPU','ZIP 系统态 CPU 降低；未直接测量内核拷贝次数'),
    ],(1.02,1.38,2.30,2.20),(0,1,2,3))
    p('这些资料支持方案选择和机制解释，没有给出与本机条件相同的性能基准。'
      '本报告只在同批、同环境的组间直接比较数字。课程案例强调端到端测量与资源定位相结合[7]，本项目沿用这一方法。')
    caption(doc, '表 3  两因素四组对照')
    add_table(doc, ('组别','网页压缩','文件发送','主要比较用途'),[
        ('基线','动态 gzip','sendfile off','两项优化的参考条件'),
        ('A','发布时预压缩','sendfile off','基线对 A 检验预压缩'),
        ('B','动态 gzip','sendfile on','基线对 B 检验发送路径'),
        ('A+B','发布时预压缩','sendfile on','B 对 AB、A 对 AB 复核单项作用'),
    ],(0.65,1.60,1.42,3.23),(3,))
    p('四组用于分辨各项措施的作用，不是“基线到 A 再到 B 最后到 AB”的升级顺序。'
      '研究假设是：若重复压缩是主要成本，A 应降低 HTML 的单位请求用户态 CPU；'
      '若现成文件的发送路径是重要成本，B 应降低 ZIP 的单位数据 CPU，并可能改善吞吐。'
      '这些是待检验假设，不能仅凭配置开关推定收益。')

    page()
    h1('三 预实验与测量修正')
    h2('先检查测量工具是否限制吞吐')
    p(f"最初预实验在接收 ZIP 时计算 SHA-256，A+B 的最忙客户端线程达到单核的 {float(initial['client_max_thread_pct']):.1f}%。"
      '这提示吞吐可能已受到接收端校验计算限制。随后在计时前校验内存参考副本的 SHA-256，计时中对每份 ZIP 响应逐字节比较，'
      f"另保留各组的非计时完整下载 SHA-256 核验。复测中最忙线程降至 {float(pilot[('AB','zip')]['client_max_thread_pct']):.1f}%。"
      '修正保留了完整性约束，也为比较服务端路径留下客户端余量。')
    p('CPU 采样还经过单位核对：同进程的 proc_pid_rusage 与 getrusage 比对表明，本机前者需要按 Mach 时间基准换算。'
      f"新批次的换算系数为 {clock['timebase_numerator']}/{clock['timebase_denominator']} 纳秒/刻度，"
      f'交叉检查的 CPU 时间差约 {cpu_delta_us:.0f} 微秒。每批都保留原始刻度、换算结果和检查记录。'
      '这些修正发生在性能结论之前，不能把错误单位或客户端受限时的结果用于评价优化。')
    p(f"修正后的预实验中，基线 HTML worker 约占单核 {float(pilot[('baseline','html')]['server_cpu_pct']):.1f}%，"
      f"客户端进程约 {float(pilot[('baseline','html')]['client_cpu_pct']):.1f}%；"
      f"基线 ZIP worker 约占单核 {float(pilot[('baseline','zip')]['server_cpu_pct']):.1f}%，以系统态为主。"
      '这些资源观察使两个研究问题更具体：分别检验用户态重复压缩和文件发送的系统态成本。')
    h2('从相同请求数调整为足够长的观察窗口')
    p(f"首批 A 的 HTML 每轮只有 {old.v('html','A','wall_s','minimum'):.3f}–{old.v('html','A','wall_s','maximum'):.3f} 秒，"
      f"B 的 ZIP 为 {old.v('zip','B','wall_s','minimum'):.3f}–{old.v('zip','B','wall_s','maximum'):.3f} 秒。"
      '大幅差异已有证据，但不足一秒的窗口不适合细论几个百分点。复核保留原批，先为各条件校准，再锁定请求数完成四轮。'
      f"校准至少观察 {new.plan['measurement']['calibration_min_seconds']} 秒，按吞吐推算目标 {target:g} 秒的工作量；"
      'HTML 数量向完整的十次访问循环取整，保持 4:3:2:1。四轮内不再随结果调整工作量。'
      f"事先接受正式窗口 {new.meta['acceptance']['min_wall_s']:g}–{new.meta['acceptance']['max_wall_s']:g} 秒，"
      f"最忙客户端线程须低于单核 {new.meta['acceptance']['max_client_thread_pct']:g}%。")
    caption(doc, '表 4  校准后每轮正式请求数与实际时间范围')
    add_table(doc, ('组别','HTML 次数','HTML 秒','ZIP 次数','ZIP 秒'),[
        (GROUPS[g],f"{counts[g]['html']*threads:,}",
         f"{new.v('html',g,'wall_s','minimum'):.2f}–{new.v('html',g,'wall_s','maximum'):.2f}",
         f"{counts[g]['zip']*threads:,}",
         f"{new.v('zip',g,'wall_s','minimum'):.2f}–{new.v('zip',g,'wall_s','maximum'):.2f}") for g in GROUPS],
        (0.65,1.55,1.55,1.50,1.65))
    p('各组连接请求上限统一提高到 10,000,000，并继续核对计时内新建连接数为零。'
      '它只用于保持原定连接复用条件，不作为新增优化。吞吐和 CPU 均按实际完成的工作量归一化，因而不要求各组请求总数相同。')

    page()
    h1('四 优化实现与正确性验证')
    h2('统一环境与配置差异')
    os_version = re.search(r'ProductVersion:\s*([^\n]+)',new.env['os']).group(1).strip()
    os_build = re.search(r'BuildVersion:\s*([^\n]+)',new.env['os']).group(1).strip()
    p(f"复核使用 {hw['hw.model']}，{hw['machdep.cpu.brand_string']}，{int(hw['hw.memsize'])/2**30:g} GiB 内存，"
      f"macOS {os_version}（{os_build}），{new.env['arch']}。"
      f"项目内 Nginx {new.plan['nginx']['version']} 使用一个 worker，在 127.0.0.1:{new.meta['port']} 服务。"
      f"两种网页压缩均为 {level} 级，客户端为 {threads} 个 libcurl 线程，每线程顺序复用一条 HTTP/1.1 连接，明确发送 Accept-Encoding: gzip。")
    warm_html = threads*new.plan['workloads']['html']['warmup_per_thread']
    warm_zip = threads*new.plan['workloads']['zip']['warmup_per_thread']
    p(f'每个计时窗口先预热 HTML {warm_html:,} 次或 ZIP {warm_zip:,} 次。'
      '四轮采用平衡交错顺序，每组在四轮中分别处于第一至第四位置；HTML 和 ZIP 的先后按轮交替。'
      '正式计时关闭访问日志和调试日志。每个实例有自己的配置、日志、PID 文件和本地非特权端口，退出时只停止该实例。')
    h2('验证内容与实际发送路径')
    p(f"独立正确性验证共 {audit['correctness']['checks']} 项，全部通过。"
      'HTML 的 gzip 响应有 Content-Encoding: gzip 与 Vary: Accept-Encoding，解压后与源 HTML 相同；identity 请求也与源文件一致。'
      'A 与 AB 返回的压缩正文逐字节等于发布的 .gz，四组 ZIP 的完整响应 SHA-256 均等于官方源包的本地校验值。')
    trace = '、'.join(str(next(r['sendfile_log_lines'] for r in new.verify[g]
                                  if r['uri'].startswith('/offline/'))) for g in GROUPS)
    p(f'独立调试请求中，基线、A、B、AB 的 ZIP sendfile 日志条数分别为 {trace}。'
      '固定版本源码中该日志位于 Darwin 路径系统调用附近[6]，可与展开配置和成功响应一起确认实际发送路径。'
      '动态 gzip 的网页仍需生成压缩输出；AB 的现成 .gz 则可进入文件发送路径。日志条数不是性能指标，也不是内核拷贝次数。')
    h2('发布代价与失败判定')
    p(f"本次为 {prep['html_count']} 个 HTML 生成预压缩副本耗时 {prep['wall_seconds']:.3f} 秒，"
      f"新增逻辑大小 {prep['gzip_added_bytes']/2**20:.2f} MiB，文件系统报告分配 {prep['gzip_allocated_bytes']/2**20:.2f} MiB。"
      '这是将在线成本移到发布阶段的代价。页面更新后必须同时更新 .gz；否则可能把过期压缩内容提供给接受 gzip 的客户端。')
    p('复现入口增加强制重新构建选项，记录源码、配置、计划和实际二进制的 SHA-256、编译命令及日志。'
      '预热或正式请求错误、ZIP 正文不符、HTML 长度不符、重连、访问构成不符，以及窗口或客户端 CPU 不满足约束时，'
      '保留原始证据并将该轮标为无效，不生成正常性能结论。审计入口从逐请求样本重建计数、延迟和资源指标，避免仅信任已有汇总表。')
    p(f"本批计时内共完成 HTML {new.count('html'):,} 次和 ZIP {new.count('zip'):,} 次，错误数和新建连接数均为零。"
      f"两类负载的最忙客户端线程最高分别为 {new.max_thread('html'):.1f}% 和 {new.max_thread('zip'):.1f}% 单核。")

    page()
    h1('五 正式实验与结果分析')
    p('以下结果以长窗口复核为主，表中为四轮中位数，括号内为最小至最大值。'
      'HTML 吞吐为成功请求数除以墙钟时间，P95 使用每轮原始延迟样本的最近秩第 95 百分位；'
      'ZIP 吞吐只计完整且校验通过的有效文件字节，单次耗时为每轮完整下载耗时的中位数。'
      '单位 CPU 使用 worker 用户态和系统态时间之和，不包含客户端或其他进程。'
      '这里的 MiB/s 是热文件在本机回环网络上的有效传输率，不代表磁盘读取速度或外网下载速度。')
    caption(doc, '表 5  长窗口 HTML 查阅结果')
    add_table(doc, ('组别','成功吞吐\nreq/s','HTTP P95\nms','worker CPU\nms/千请求','错误'),[
        (GROUPS[g],new.span('html',g,'throughput',0),new.span('html',g,'p95_ms',3),
         new.span('html',g,'cpu_cost',1),f"{new.v('html',g,'total_errors'):.0f}") for g in GROUPS],
        (0.65,1.95,1.42,2.10,0.78))
    caption(doc, '表 6  长窗口 ZIP 下载结果')
    add_table(doc, ('组别','有效吞吐\nMiB/s','单次中位耗时\nms','worker CPU\ns/GiB','错误'),[
        (GROUPS[g],new.span('zip',g,'throughput',0),new.span('zip',g,'median_ms',2),
         new.span('zip',g,'cpu_cost',4),f"{new.v('zip',g,'total_errors'):.0f}") for g in GROUPS],
        (0.65,1.95,1.42,2.10,0.78))
    h2('网页预压缩是否值得')
    p(f"基线对 A 的吞吐为原来的 {new.v('html','A','throughput')/new.v('html','baseline','throughput'):.1f} 倍，"
      f"P95 从 {new.f('html','baseline','p95_ms',3)} 变为 {new.f('html','A','p95_ms',3)} ms。"
      f"B 对 AB 的吞吐为原来的 {new.v('html','AB','throughput')/new.v('html','B','throughput'):.1f} 倍。"
      '两个对照同时观察吞吐、时延和单位 CPU，避免只用某一个指标判断优化。')
    h2('现成文件的发送路径是否有效')
    p(f"基线对 B 的 ZIP 吞吐{effect(new.change('zip','baseline','B'))}，"
      f"单位 worker CPU {effect(new.change('zip','baseline','B','cpu_cost'))}；"
      f"A 对 AB 的吞吐{effect(new.change('zip','A','AB'))}，单位 worker CPU "
      f"{effect(new.change('zip','A','AB','cpu_cost'))}。"
      f"基线与 B 的 worker CPU 占单核分别为 {new.f('zip','baseline','server_cpu_pct')}% 和 {new.f('zip','B','server_cpu_pct')}%。"
      'CPU 占用率接近并不意味着效率接近；需要看完成同一 GiB 数据所消耗的 CPU 时间。')

    page()
    h2('用户态和系统态成本解释了什么')
    figure(doc, run/'cpu_breakdown.png',
           '图 1  单位工作量的 CPU 分解。点为四轮中位数，线为最小至最大值；各面板使用独立刻度。')
    p('图中先对每轮的用户态、系统态时间分别按请求数或有效字节数归一化，再分别取中位数。'
      '两个分量的中位数之和未必等于总 CPU 的中位数，不能把图中分量简单相加后替代表 5、表 6。')
    p(f"HTML 基线的用户态与系统态为 {new.component('html','baseline','user'):.2f} 和 {new.component('html','baseline','sys'):.2f} ms/千请求，"
      f"A 为 {new.component('html','A','user'):.2f} 和 {new.component('html','A','sys'):.2f}。"
      '用户态成本的变化直接对应重复在线压缩这一研究问题。'
      f"ZIP 基线的两项分量为 {new.component('zip','baseline','user'):.5f} 和 {new.component('zip','baseline','sys'):.5f} s/GiB，"
      f"B 为 {new.component('zip','B','user'):.5f} 和 {new.component('zip','B','sys'):.5f}。"
      '系统态分量的变化与文件发送路径改变的解释相联系。')
    dynamic, static = new.gzip_bytes('baseline'),new.gzip_bytes('A')
    body_delta = max(abs(dynamic[k]-static[k]) for k in dynamic)
    p(f'四个页面在动态 gzip 和预压缩下的压缩正文长度最多相差 {body_delta} B。'
      '响应内容相同、传输正文大小几乎相同，而 CPU 分量发生明显变化，这使“收益主要来自减少重复计算”的解释更有依据。'
      '预压缩也改变了分块传输等完整服务路径，不能把全部差值当成单独测出的 zlib 函数时间。')
    p('sendfile 的展开配置、调试路径和系统态 CPU 证据彼此补充。前者说明选择了什么路径，性能样本说明在本机条件下结果如何，'
      '减少用户空间缓冲处理是与结果相容的机制解释。本实验没有直接跟踪内核中的每一次拷贝，不能声称已经测清拷贝次数。')

    page()
    h2('配对比较与未改善的结果')
    p('正文中的百分比采用“优化组四轮中位数 ÷ 参考组四轮中位数 − 1”。'
      '表 7 同时列出“每轮先算相对变化，再取四轮中位数”及范围。两种口径回答的问题不同，不能把数值差异当成计算错误。')
    caption(doc, '表 7  吞吐变化的两种统计口径')
    comparisons = [('html','baseline','A'),('html','B','AB'),('html','baseline','B'),('html','A','AB'),
                   ('zip','baseline','B'),('zip','A','AB'),('zip','baseline','A'),('zip','B','AB')]
    add_table(doc, ('负载与对照','组中位数之比\n变化','同轮变化\n中位数','同轮变化范围'),[
        (f"{load.upper()} {GROUPS[a]}→{GROUPS[b]}",f"{new.change(load,a,b):+.1f}%",
         f"{float(new.pair(load,a,b)['median_change_pct']):+.1f}%",new.pair_span(load,a,b))
        for load,a,b in comparisons],(1.60,1.42,1.42,2.46),(0,))
    p(f"对动态 gzip 网页，基线对 B 的同轮吞吐变化为 {new.pair_span('html','baseline','B')}。"
      + direction_statement(new,'html','baseline','B')
      + '该开关的作用取决于响应如何生成，不能从 ZIP 的结果推出动态网页必然获益。')
    p(f"A 对 ZIP 没有预期的直接压缩作用，因为此路由明确关闭两种 HTTP gzip。基线对 A 的吞吐中位数变化为 "
      f"{new.change('zip','baseline','A'):+.1f}%，同轮范围为 {new.pair_span('zip','baseline','A')}。"
      '它可以作为观察额外干扰的对照；即使出现差异，也不能归因于 ZIP 预压缩。')
    html_pair = new.pair('html','A','AB')
    estimand_note = ('两个口径方向不同，本批数据不能确立稳定排序。'
        if new.change('html','A','AB') * float(html_pair['median_change_pct']) < 0
        else '两种口径均需结合逐轮变化范围解释，不能只凭中位数确认稳定排序。')
    zip_pair = new.pair('zip','B','AB')
    zip_note = ('ZIP 的 AB 对 B 同轮变化也跨过零；'
        if float(zip_pair['min_change_pct']) <= 0 <= float(zip_pair['max_change_pct'])
        else 'ZIP 的 AB 对 B 在本批呈同方向变化；')
    zip_b_last = next(r for r in new.rows if r['workload']=='zip' and r['group']=='B' and int(r['round'])==4)
    p(f"AB 相对 A 的 HTML 吞吐，组中位数之比为 {new.change('html','A','AB'):+.1f}%，"
      f"同轮变化中位数却为 {float(new.pair('html','A','AB')['median_change_pct']):+.1f}%，"
      f"范围为 {new.pair_span('html','A','AB')}。{estimand_note}"
      f"{zip_note}其中 B 第四轮吞吐为 {float(zip_b_last['throughput']):,.0f} MiB/s，"
      f"窗口为 {float(zip_b_last['wall_s']):.2f} 秒，仍满足预定条件并完整保留。"
      '长窗口减少了不足一秒的测量问题，但没有消除运行状态波动，不能预设组合方案各项指标最优。')
    p(f"首批基线对 A 的 HTML 吞吐为 {old.v('html','A','throughput')/old.v('html','baseline','throughput'):.1f} 倍，"
      f"ZIP 基线对 B 的组中位数变化为 {old.change('zip','baseline','B'):+.1f}%、同轮变化中位数为 "
      f"{float(old.pair('zip','baseline','B')['median_change_pct']):+.1f}%。"
      '新旧批次分开保存和分析，不合并为八次同条件实验；窗口与请求数量已改变，跨批次用于检查结论方向，不用于估计改动本身带来的收益。')

    page()
    h1('六 思考与结论')
    p('本项目的主要判断经历了测量条件的修正。最初先确认内容与配置正确，再发现并减少客户端校验开销，'
      '核对 CPU 时间单位；首批对照得到大幅差异后，又因优化组窗口过短而延长观察时间。'
      '这样得到的结论既依赖结果，也说明哪些测量条件使结果可以被解释。请求数量多，并不能替代足够长的窗口和独立轮次。')
    p(f"在本次固定负载下，预压缩对应 HTML 吞吐 {new.v('html','A','throughput')/new.v('html','baseline','throughput'):.1f} 倍的组中位数之比，"
      f"以及单位请求 CPU {effect(new.change('html','baseline','A','cpu_cost'))}。"
      f"sendfile 对 ZIP 的有效吞吐{effect(new.change('zip','baseline','B'))}，单位数据 CPU "
      f"{effect(new.change('zip','baseline','B','cpu_cost'))}。"
      '分别观察 CPU 分量，有助于把两项作用联系到发布阶段计算和操作系统发送路径，而不是仅比较开关名称。')
    p('结论的适用范围为这台 Mac、单 worker、四路闭环 HTTP/1.1 长连接、热文件和本地回环网络。'
      '同机收发、异构核心调度、背景任务及客户端逐字节校验可能影响结果。未检验 TLS、真实外网、独立客户端、'
      '冷缓存或其他并发数，也没有测量整台机器的全部 CPU 能耗。正式重复的统计单位为四轮，大量请求只是各轮中的样本。'
      '最小至最大值描述所见波动，不是置信区间；小差异若与轮次波动相当，最多能说明本次未观察到确定收益。')
    h2('证据与复现位置')
    p(f'长窗口批次：runs/{run.name}/。首批：runs/{old_run.name}/。', 'Reference')
    p('表 1 和发布代价来自 preparation.json；表 4 来自 calibration.json、metadata.json 与 rounds.csv；'
      '表 5、表 6 和 CPU 图来自逐轮汇总；表 7 来自 paired.csv。原始请求在 raw/*.samples.csv.gz，'
      'CPU 原始值在 *.stdout.json，配置和路径核对在 verify/，完整审计在 audit.json。'
      'README 给出重建、全流程复现、独立审计和报告生成命令；新运行写入独立目录。', 'Reference')
    p('官方 ZIP 的 SHA-256：'+prep['python_docs']['sha256'], 'Reference')
    h2('参考资料')
    reference(doc,'[1] Python Software Foundation. ',f"Python {prep['python_docs']['version']} 官方 HTML 文档 ZIP",prep['python_docs']['url'])
    reference(doc,'[2] Nginx. ','ngx_http_gzip_module','https://nginx.org/en/docs/http/ngx_http_gzip_module.html')
    reference(doc,'[3] Nginx. ','ngx_http_gzip_static_module','https://nginx.org/en/docs/http/ngx_http_gzip_static_module.html')
    reference(doc,'[4] Nginx. ','HTTP Core Module sendfile 与 keepalive_requests','https://nginx.org/en/docs/http/ngx_http_core_module.html#sendfile')
    reference(doc,'[5] Apple Developer 文档归档. ','Darwin sendfile(2) 接口说明','https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/sendfile.2.html')
    reference(doc,f"[6] Nginx {new.plan['nginx']['version']} 发布源码. ",'src/os/unix/ngx_darwin_sendfile_chain.c',new.plan['nginx']['url'])
    reference(doc,'[7] 郭健美. ','《系统优化的两个案例》，课程讲义，第 48–49 页。')
    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(output)
    if facts_out:
        facts = {
            'run':str(run),'old_run':str(old_run),'requests':{load:new.count(load) for load in ('html','zip')},
            'window_s':[window_min,window_max],'verification_checks':audit['correctness']['checks'],
            'html_baseline_A_throughput_ratio':new.v('html','A','throughput')/new.v('html','baseline','throughput'),
            'zip_baseline_B_throughput_change_pct':new.change('zip','baseline','B'),
            'zip_baseline_B_cpu_change_pct':new.change('zip','baseline','B','cpu_cost'),
            'maximum_gzip_body_difference_bytes':body_delta,
            'report_sha256':hashlib.sha256(output.read_bytes()).hexdigest(),
            'sources_sha256':{x:hashlib.sha256((run/x).read_bytes()).hexdigest() for x in
                ('metadata.json','preparation.json','summary.csv','rounds.csv','paired.csv','audit.json','calibration.json','cpu_breakdown.png')},
        }
        facts_out.write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True,help='审计通过的长窗口正式批次')
    parser.add_argument('--old-run',type=Path,default=OLD,help='保留的首批正式数据')
    parser.add_argument('--out',type=Path,required=True,help='输出可编辑的 .docx')
    parser.add_argument('--facts-out',type=Path,help='可选的报告数字与来源哈希清单')
    args = parser.parse_args()
    build_report(args.run.resolve(),args.old_run.resolve(),args.out.resolve(),args.facts_out)
