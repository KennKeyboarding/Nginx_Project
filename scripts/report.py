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


def add_table(doc, headings, rows, widths, left_columns=(), key=None):
    table = doc.add_table(rows=0, cols=len(headings))
    table.alignment, table.autofit = WD_TABLE_ALIGNMENT.CENTER, False
    for col, width in zip(table.columns, widths):
        col.width = Inches(width)
    props = table._tbl.tblPr
    if key:
        identity = OxmlElement("w:tblCaption")
        identity.set(qn("w:val"), key)
        props.append(identity)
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


def build_report(run, old_run, output, facts_out=None, assets=None):
    assets = assets or PROJECT / 'report_assets'
    new, old = Batch(run), Batch(old_run)
    audit = read_json(run / 'audit.json')
    calibration = read_json(run / 'calibration.json')
    manifest = read_json(assets / 'manifest.json')
    for name, expected in manifest['inputs_sha256'].items():
        if hashlib.sha256((run/name).read_bytes()).hexdigest() != expected:
            raise ValueError('报告图表与所选批次不同：'+name)
    for name, item in manifest['figures'].items():
        if hashlib.sha256((assets/name).read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('报告图文件与清单不一致：'+name)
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
    prep, clock, hw = new.prep, new.env['cpu_clock_check'], new.env['hardware']
    initial = next(r for r in csv_rows(FIRST_PILOT / 'rounds.csv')
                   if r['group'] == 'AB' and r['workload'] == 'zip')
    pilot = {(r['group'], r['workload']): r for r in csv_rows(PILOT / 'rounds.csv')}
    dynamic, static = new.gzip_bytes('baseline'), new.gzip_bytes('A')
    body_delta = max(abs(dynamic[k]-static[k]) for k in dynamic)
    html_ratio = new.v('html','A','throughput')/new.v('html','baseline','throughput')
    doc = Document()
    doc.core_properties.title = TITLE
    doc.core_properties.subject = '软件系统优化课程项目'
    doc.core_properties.author = ''
    doc.core_properties.comments = ''
    style_setup(doc)
    def p(*args, **kwargs):
        paragraph = doc.add_paragraph(*args, **kwargs)
        previous = paragraph._p.getprevious()
        if previous is not None and previous.tag == qn('w:tbl'):
            paragraph.paragraph_format.space_before = Pt(4)
        return paragraph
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
    figures = []
    def fig(name, note):
        figure(doc, assets/name, note)
        figures.append({'file':name,'caption':note,'sha256':hashlib.sha256((assets/name).read_bytes()).hexdigest()})
    p('《软件系统优化》课程项目', 'Course')
    title = p(style='Title')
    title.add_run('Nginx 静态文档服务的性能优化：')
    title.add_run().add_break()
    title.add_run('网页预压缩与文件发送路径的实测比较')
    intro = p()
    intro.add_run('摘要　').bold = True
    intro.add_run('本项目以 Nginx 静态文档服务为对象，研究发布时预压缩和文件发送路径优化对服务性能的影响。'
        '实验使用同一版本的 Python 官方文档，分别测量 HTML 查阅与离线 ZIP 下载，采用两因素四组对照，每组重复四轮，'
        f'通过工作量校准使正式窗口达到 {window_min:.2f}–{window_max:.2f} 秒。'
        f'预压缩使 HTML 吞吐达到基线的 {html_ratio:.1f} 倍；sendfile 使 ZIP 有效吞吐'
        f"{effect(new.change('zip','baseline','B'))}，单位数据 worker CPU {effect(new.change('zip','baseline','B','cpu_cost'))}。"
        'CPU 分解分别显示用户态和系统态成本下降，与两项优化所作用的环节一致。组合效果存在轮次波动，未形成始终优于单项的排序。'
        '这些结果反映本机回环网络、单 worker 和固定并发下的表现。')
    h1('1 背景与目标')
    h2('1.1 应用场景')
    p('技术文档站有两类常见操作：查阅网页与下载完整离线资料。前者关注请求响应速度，后者关注完整文件的传输效率。'
      '两类请求共享内容来源，却可能受不同成本限制。固定网页可以提前生成压缩表示，已经打包的下载文件则适合单独评价发送路径。'
      '在内容正确的约束下区分这些成本，有助于选择与业务相匹配的优化措施。')
    h2('1.2 研究问题')
    p('第一个问题是：固定网页反复在线压缩的成本有多大，提前压缩是否值得？待检验的假设是，'
      '预压缩能够减少单位请求的用户态 CPU，并改善吞吐和请求完成时间。第二个问题是：提供现成 ZIP 时，'
      '改变文件发送路径能否改善吞吐或降低单位数据 CPU？对应假设是，sendfile 能够降低该路径的系统态成本。')
    p('报告先依据公开文档说明两项机制，再通过预实验检查测量工具和资源使用，随后完成配置对照、内容核验和重复测量。'
      '结果按网页查阅、离线下载和 CPU 成本组织，最后结合逐轮波动讨论组合方案的价值。')

    page()
    h1('2 研究方案')
    h2('2.1 资料依据')
    p('Nginx 将 gzip 描述为响应压缩过滤器[2]，gzip_static 则选择已存在的 .gz 文件[3]。这为将压缩工作提前到发布阶段提供了依据。'
      'sendfile 指令控制 sendfile() 的使用[4]；Darwin 接口说明其用于把常规文件内容发送到流套接字[5]。'
      '资料给出了机制和适用条件，具体收益仍需由本机实验确定。课程案例中的端到端测量和资源定位方法[7]用于组织这一检验。')
    h2('2.2 优化设计')
    p(f"A 属于应用／发布阶段优化：将固定 HTML 以 {new.plan['gzip_level']} 级 gzip 提前压缩，并由 gzip_static 提供副本。"
      'B 属于操作系统文件发送路径优化：切换 sendfile，改变现成文件向套接字发送的方式。图 1 标出了两项措施作用的环节。')
    fig('processing_paths.png','图 1  两项优化的处理环节。发布时生成的 .gz 可复用；发送路径是否产生收益由测量判断。')
    h2('2.3 对照设置')
    caption(doc,'表 1  两因素四组对照')
    add_table(doc,('组别','网页压缩','文件发送','主要用途'),[
        ('基线','动态 gzip','sendfile off','提供参考条件'),
        ('A','发布时预压缩','sendfile off','与基线比较预压缩作用'),
        ('B','动态 gzip','sendfile on','与基线比较发送路径'),
        ('A+B','发布时预压缩','sendfile on','检验组合及另一因素下的作用')],
        (0.65,1.55,1.45,3.25),(3,),key='design')
    p('四组构成两因素对照，用于比较预压缩与文件发送路径优化的独立作用及组合效果。ZIP 路由在各组均关闭动态 gzip 和 gzip_static；'
      '它已是压缩文件，固定其内容与大小可避免把再次 HTTP 压缩的计算开销混入 sendfile 对照。')

    page()
    h1('3 实验方法')
    h2('3.1 环境与负载')
    os_version = re.search(r'ProductVersion:\s*([^\n]+)',new.env['os']).group(1).strip()
    os_build = re.search(r'BuildVersion:\s*([^\n]+)',new.env['os']).group(1).strip()
    p(f"实验机器为 {hw['machdep.cpu.brand_string']}（{hw['hw.model']}），{int(hw['hw.memsize'])/2**30:g} GiB 内存，"
      f"macOS {os_version}（{os_build}），{new.env['arch']}。项目内 Nginx {new.plan['nginx']['version']} 使用一个 worker，"
      f"监听 127.0.0.1:{new.meta['port']}。{threads} 个 libcurl 线程各自顺序复用一条 HTTP/1.1 连接，发送 Accept-Encoding: gzip；"
      f"动态与预压缩均用 {new.plan['gzip_level']} 级。独立配置、日志与 PID 文件使实验不影响原有服务。")
    caption(doc,'表 2  HTML 访问负载')
    add_table(doc,('页面','请求路径','原始字节','比例'),
        [(r['name'],r['uri'],f"{r['local_bytes']:,}",f"{100*r['weight']/sum(x['weight'] for x in prep['measured_pages']):.0f}%")
         for r in prep['measured_pages']],(1.25,3.42,1.25,0.98),(0,1),key='workload')
    p('4:3:2:1 是人工设定的访问分布：增加较小页面的重复访问，同时覆盖教程与较大的库参考页。'
      '它用于构造稳定、可解释的请求组合，不代表真实访问日志。网页延迟从发起请求到接收完 HTML 正文，'
      '不包含浏览器解压、解析、其他资源和渲染。'
      f"离线下载使用同一版本 Python {prep['python_docs']['version']} 的原始 ZIP，大小 {prep['python_docs']['bytes']:,} B（{prep['python_docs']['bytes']/2**20:.2f} MiB）。")
    h2('3.2 预实验与校准')
    p(f"最初在接收 ZIP 时计算 SHA-256，A+B 的最忙客户端线程达到单核 {float(initial['client_max_thread_pct']):.1f}%。"
      '据此将参考副本的 SHA-256 校验移到计时前，计时中逐字节核对每份 ZIP，另保留非计时完整下载的 SHA-256 检查。'
      f"复测最忙线程降至 {float(pilot[('AB','zip')]['client_max_thread_pct']):.1f}%，为服务端比较留下客户端余量。"
      'CPU 采样也用同进程 getrusage 交叉核对，确认 proc_pid_rusage 原始值需按 Mach 时间基准换算。')
    p(f"修正后的预实验中，基线 HTML worker 约占单核 {float(pilot[('baseline','html')]['server_cpu_pct']):.1f}%，以用户态为主；"
      f"基线 ZIP 约占 {float(pilot[('baseline','zip')]['server_cpu_pct']):.1f}%，以系统态为主。这使两项假设具有资源观察依据。"
      f"初轮 A 的 HTML 窗口只有 {old.v('html','A','wall_s','minimum'):.3f}–{old.v('html','A','wall_s','maximum'):.3f} 秒，"
      '因此随后按各条件校准工作量，以避免优化组过早结束。校准至少观察 2 秒，按目标 15 秒锁定请求数，四轮内不再调整；'
      'HTML 按完整十次访问循环取整。正式接受范围预设为 10–25 秒，实际为 '
      f'{window_min:.2f}–{window_max:.2f} 秒；完整参数见附录表 A1。')

    page()
    h2('3.3 测量与验证')
    p(f"每次计时前，分别预热 HTML {threads*new.plan['workloads']['html']['warmup_per_thread']:,} 次或 ZIP "
      f"{threads*new.plan['workloads']['zip']['warmup_per_thread']:,} 次。四轮平衡交错安排四组次序，使每组分别处于第一至第四位置；"
      'HTML 与 ZIP 的先后按轮交替。连接请求上限统一为 10,000,000，计时内要求新建连接数为零。正式计时关闭访问与调试日志。')
    p('HTML 吞吐为每秒成功请求数；每轮 P95 从原始延迟样本按最近秩求第 95 百分位。ZIP 吞吐为每秒成功接收且内容正确的有效文件大小，'
      '使用 MiB/s；单次完整下载耗时取每轮中位数。worker CPU 分别记录用户态和系统态，按千请求或 GiB 归一化。'
      '正文以组中位数之比概括总体差异，并通过同轮配对结果观察收益的一致性。图中点为逐轮结果，区间为最小至最大值，均不代表置信区间。')
    p(f"nginx -V 确认编译启用了 gzip_static。独立正确性检查共 {audit['correctness']['checks']} 项，全部通过。HTML gzip 响应包含 Content-Encoding: gzip 和 Vary: Accept-Encoding，"
      '解压后与源文件一致；identity 响应也与源文件一致。A 和 A+B 的 gzip 正文逐字节等于发布副本。'
      '四组 ZIP 完整下载的 SHA-256 均与固定官方包的本地校验值一致。计时期间，HTML 检查状态、编码及已验证的正文长度，ZIP 逐字节核对内容。')
    trace = '、'.join(str(next(r['sendfile_log_lines'] for r in new.verify[g] if r['uri'].startswith('/offline/'))) for g in GROUPS)
    p(f'展开配置确认开关设置，独立调试请求中基线、A、B、A+B 的 ZIP sendfile 日志分别为 {trace} 条。'
      '固定版本 Darwin 发送代码在系统调用附近输出该日志[6]；结合成功响应，可核对实际选用的发送路径。'
      '这些日志在计时外采集，条数不作为性能指标。')
    p('脚本发现请求错误、正文条件不符、重连、访问比例异常，或窗口与客户端 CPU 不满足预定条件时，保留证据并将该轮标为无效。'
      '正式数据由逐请求样本重建统计，再核对汇总表；源码、配置、计划、构建命令和执行二进制均有哈希记录。'
      f"本批共完成 HTML {new.count('html'):,} 次和 ZIP {new.count('zip'):,} 次，错误与计时内新建连接均为零。"
      f"最忙客户端线程最高分别为单核 {new.max_thread('html'):.1f}% 和 {new.max_thread('zip'):.1f}%，低于预定的 85% 上限。")
    p(f"本机 CPU 时间换算系数为 {clock['timebase_numerator']}/{clock['timebase_denominator']} 纳秒/刻度，"
      f"与 getrusage 的同进程交叉检查相差约 {abs(clock['converted_s']-clock['getrusage_s'])*1e6:.0f} 微秒。"
      '每批保留原始刻度与换算记录，复现时重新检查。')

    page()
    h1('4 结果分析')
    h2('4.1 网页查阅')
    p(f"预压缩后，HTML 成功吞吐从 {new.f('html','baseline','throughput',0)} 增至 {new.f('html','A','throughput',0)} 请求/秒，"
      f"为基线的 {html_ratio:.1f} 倍；P95 从 {new.f('html','baseline','p95_ms',3)} 降至 {new.f('html','A','p95_ms',3)} ms。"
      f"在 sendfile 开启的另一对照中，B 到 A+B 的吞吐为原来的 {new.v('html','AB','throughput')/new.v('html','B','throughput'):.1f} 倍。"
      '两个对照均显示预压缩对该网页负载有明显收益。')
    fig('html_performance.png','图 2  网页查阅性能。圆点为各轮，菱形为中位数，线段为观察范围；吞吐越高越好，P95 越低越好。')
    caption(doc,'表 3  HTML 性能中位数')
    add_table(doc,('组别','吞吐 req/s','P95 ms','CPU ms/千请求'),[
        (GROUPS[g],new.f('html',g,'throughput',0),new.f('html',g,'p95_ms',3),new.f('html',g,'cpu_cost',1)) for g in GROUPS],
        (0.8,2.1,1.8,2.2),key='html_main')
    p(f"基线与 A 的单位请求 CPU 从 {new.f('html','baseline','cpu_cost',1)} 降至 {new.f('html','A','cpu_cost',1)} ms/千请求。"
      '吞吐、延迟和单位工作量 CPU 的变化相互印证，说明收益并非仅表现为某个单一指标的改善。用户态与系统态的贡献在 4.3 节进一步分解。')
    p(f"对动态 gzip 网页，基线到 B 的同轮吞吐变化为 {new.pair_span('html','baseline','B')}，四轮均未改善。"
      '动态响应仍需在线生成压缩输出，ZIP 上的路径收益不能直接推广到它；仅凭这四轮数据也无法确定小幅下降的原因与跨批次稳定性。')

    page()
    h2('4.2 离线下载')
    p(f"基线到 B 的 ZIP 有效吞吐由 {new.f('zip','baseline','throughput',0)} 增至 {new.f('zip','B','throughput',0)} MiB/s，"
      f"{effect(new.change('zip','baseline','B'))}；单位数据 CPU {effect(new.change('zip','baseline','B','cpu_cost'))}。"
      f"A 到 A+B 的吞吐{effect(new.change('zip','A','AB'))}，单位数据 CPU {effect(new.change('zip','A','AB','cpu_cost'))}。"
      '两组发送路径对照的变化方向一致。')
    fig('zip_performance.png','图 3  离线 ZIP 下载性能。圆点为各轮，菱形为中位数，线段为观察范围；有效吞吐与单位数据 CPU 共同衡量效率。')
    caption(doc,'表 4  ZIP 性能中位数')
    add_table(doc,('组别','吞吐 MiB/s','单次耗时 ms','CPU s/GiB'),[
        (GROUPS[g],new.f('zip',g,'throughput',0),new.f('zip',g,'median_ms',2),new.f('zip',g,'cpu_cost',4)) for g in GROUPS],
        (0.8,2.1,1.8,2.2),key='zip_main')
    p(f"基线与 B 的 worker CPU 占单核分别为 {new.f('zip','baseline','server_cpu_pct')}% 和 {new.f('zip','B','server_cpu_pct')}%。"
      '接近的占用率下，B 完成了更多有效数据传输，因此单位 GiB 的 CPU 时间更能说明效率变化。这里的 MiB/s 是热文件通过本地回环传输的速率。')
    p(f"A 对 ZIP 没有直接的预压缩作用。基线到 A 的吞吐中位数变化为 {new.change('zip','baseline','A'):+.1f}%，"
      f"同轮变化范围为 {new.pair_span('zip','baseline','A')}。这个路由保持内容与压缩设置不变，因而可以辅助观察额外运行波动。")

    page()
    h2('4.3 CPU分解')
    p('单位工作量 CPU 的分解帮助解释两项措施分别减少了什么成本。图 4 对每轮用户态和系统态时间先归一化，再分别取中位数与范围。'
      '各面板使用独立刻度，便于看清较小分量；分量中位数之和未必等于总 CPU 中位数。')
    fig('cpu_breakdown.png','图 4  单位工作量的用户态与系统态 CPU。各分量独立统计，未将分量中位数相加作为总量。')
    p(f"HTML 基线用户态为 {new.component('html','baseline','user'):.2f} ms/千请求，A 为 {new.component('html','A','user'):.2f}；"
      f"系统态分别为 {new.component('html','baseline','sys'):.2f} 和 {new.component('html','A','sys'):.2f}。"
      '用户态成本的显著降低，与减少重复在线压缩的解释一致。'
      f'四页动态 gzip 与预压缩正文长度最多相差 {body_delta} B，内容解压后相同，'
      f'因此 {html_ratio:.1f} 倍的吞吐变化不能用响应正文显著缩小来解释。')
    p(f"ZIP 基线的用户态和系统态分别为 {new.component('zip','baseline','user'):.5f}、{new.component('zip','baseline','sys'):.5f} s/GiB，"
      f"B 为 {new.component('zip','B','user'):.5f}、{new.component('zip','B','sys'):.5f} s/GiB。"
      '节省主要发生在系统态，与发送路径改变的解释一致。配置、调试日志和资源分量提供了不同层面的证据：'
      '分别说明启用的设置、经过的代码路径以及完成单位工作所消耗的 CPU。')

    page()
    h2('4.4 组合效果')
    html_pair = new.pair('html','A','AB')
    p(f"A+B 相对 A 的 HTML 吞吐，组中位数之比为 {new.change('html','A','AB'):+.1f}%，"
      f"同轮变化中位数为 {float(html_pair['median_change_pct']):+.1f}%。逐轮变化有升有降，"
      '两个统计口径概括同一批波动时得到了不同方向，因此本批实验未形成稳定的配置排序。')
    fig('combination.png','图 5  组合配置相对单项配置的逐轮吞吐变化。正值表示 A+B 更高，虚线为零；每个点代表一个重复轮次。')
    zip_b_last = next(r for r in new.rows if r['workload']=='zip' and r['group']=='B' and int(r['round'])==4)
    p(f"ZIP 中 A+B 相对 B 的同轮变化为 {new.pair_span('zip','B','AB')}，同样跨过零。"
      f"B 第四轮为 {float(zip_b_last['throughput']):,.0f} MiB/s，计时 {float(zip_b_last['wall_s']):.2f} 秒，"
      '仍满足预先规定的窗口与其他有效性条件，因此完整保留。延长窗口旨在降低瞬时状态对短测量的影响，但仍不能消除所有运行波动。')
    p(f"对于收益较大的单项对照，基线到 B 的 ZIP 吞吐四轮配对变化为 {new.pair_span('zip','baseline','B')}，方向一致。"
      '组合与单项之间的小差异则需要保留更谨慎的判断。附录表 A4 给出两种统计口径的完整数值，以便复核。')
    p('这表明两项措施分别针对不同成本，组合配置可以同时覆盖两类请求的需求。是否选择组合配置，应结合业务中网页和下载的占比、'
      '维护预压缩副本的代价以及实际运行环境判断；本实验没有证明它在每项指标上都优于单项。')

    page()
    h1('5 讨论与反思')
    h2('5.1 测量修正')
    p('测量条件决定结果能支持多强的判断。预实验中的客户端哈希开销提示必须先确认压测端有余量，CPU 单位检查保证资源指标可解释。'
      '初轮优化组不足一秒的窗口则提示，相同请求数未必形成同样充分的观察。按各条件校准并锁定工作量后，'
      '四组获得足够长的窗口，比较仍使用吞吐、延迟和单位 CPU，保留了公平的指标口径。')
    p('校准后的实验继续支持两项主要收益，但组合效果仍随轮次波动。因此，结论应说明每项措施适合哪类成本，并区分主要收益与小幅波动。'
      '初轮与校准后的数据分别保存；两批工作量与窗口不同，不合并为八次同条件实验。大量请求提高了轮内统计的基础，正式重复的统计单位仍是四轮。')
    h2('5.2 发布代价')
    p(f"为 {prep['html_count']} 个 HTML 生成预压缩副本耗时 {prep['wall_seconds']:.3f} 秒，"
      f"增加逻辑文件大小 {prep['gzip_added_bytes']/2**20:.2f} MiB，文件系统分配量为 {prep['gzip_allocated_bytes']/2**20:.2f} MiB。"
      '预压缩以发布时间和存储空间换取较低的在线计算成本。源页面更新时须同步生成 .gz，否则客户端可能收到过期副本。'
      '因此收益判断也包含发布流程能否可靠维护两种表示。')
    h2('5.3 适用范围')
    p('结论适用于本机 Mac、单 worker、四条闭环 HTTP/1.1 长连接、热文件与本地回环。吞吐不代表磁盘或外网速度；'
      '同机收发、异构核心调度、背景任务和接收端校验仍可能影响结果。未检验 TLS、冷缓存、其他并发数或独立客户端。'
      'CPU 指标仅包括 Nginx worker，不能据此推断整机能耗。')
    p('机制资料与本机 CPU 变化相符，但完整服务路径也会变化，例如预压缩还改变响应生成与传输方式，差值并非单独测得的 zlib 函数时间。'
      'sendfile 日志证明采用了相应路径，未直接测清内核中的拷贝次数。相关资料没有提供与本机相同的基准条件，故仅比较机制，不直接比较外部性能数字。')
    h1('6 结论')
    p(f"本实验中，预压缩使 HTML 吞吐达到基线的 {html_ratio:.1f} 倍，单位请求 CPU {effect(new.change('html','baseline','A','cpu_cost'))}；"
      f"sendfile 使 ZIP 有效吞吐{effect(new.change('zip','baseline','B'))}，单位数据 CPU {effect(new.change('zip','baseline','B','cpu_cost'))}。"
      '对固定文档服务，预压缩能够以发布代价换取较低的在线计算成本；现成下载文件则需要单独评价发送路径。'
      '组合配置可以覆盖两类请求的不同成本，其价值应结合负载组成判断。')

    page()
    h1('附录 A 完整参数与结果')
    p('下列表格的性能数值均为四轮中位数，括号为最小至最大值。所有正式请求成功，计时内新建连接为零。完整逐轮数据保存在 rounds.csv。','Reference')
    caption(doc,'表 A1  每轮请求数与计时范围')
    add_table(doc,('组别','HTML 次数','HTML 秒','ZIP 次数','ZIP 秒'),[
        (GROUPS[g],f"{counts[g]['html']*threads:,}",f"{new.v('html',g,'wall_s','minimum'):.2f}–{new.v('html',g,'wall_s','maximum'):.2f}",
         f"{counts[g]['zip']*threads:,}",f"{new.v('zip',g,'wall_s','minimum'):.2f}–{new.v('zip',g,'wall_s','maximum'):.2f}") for g in GROUPS],
        (0.65,1.55,1.55,1.5,1.65),key='calibration')
    caption(doc,'表 A2  HTML 结果及波动范围')
    add_table(doc,('组别','成功吞吐 req/s','HTTP P95 ms','CPU ms/千请求'),[
        (GROUPS[g],new.span('html',g,'throughput',0),new.span('html',g,'p95_ms',3),new.span('html',g,'cpu_cost',1)) for g in GROUPS],
        (0.65,2.2,1.9,2.15),key='html_full')
    caption(doc,'表 A3  ZIP 结果及波动范围')
    add_table(doc,('组别','有效吞吐 MiB/s','单次中位耗时 ms','CPU s/GiB'),[
        (GROUPS[g],new.span('zip',g,'throughput',0),new.span('zip',g,'median_ms',2),new.span('zip',g,'cpu_cost',4)) for g in GROUPS],
        (0.65,2.2,1.9,2.15),key='zip_full')
    p('四轮配置次序依次为：基线／A／A+B／B，A／B／基线／A+B，B／A+B／A／基线，A+B／基线／B／A。'
      '奇数轮先测 HTML，偶数轮先测 ZIP。', 'Reference')

    page()
    h1('附录 B 统计口径与证据')
    p('组中位数之比变化 = 100% ×（新组吞吐中位数 ÷ 参考组吞吐中位数 − 1）；同轮变化先按对应轮次计算相对差异，'
      '再取四轮的中位数和范围。它们分别概括总体水平与配对收益的一致性。','Reference')
    caption(doc,'表 A4  吞吐变化的两种统计口径')
    comparisons=[('html','baseline','A'),('html','B','AB'),('html','baseline','B'),('html','A','AB'),
                 ('zip','baseline','B'),('zip','A','AB'),('zip','baseline','A'),('zip','B','AB')]
    add_table(doc,('负载与对照','组中位数之比\n变化','同轮变化\n中位数','同轮变化范围'),[
        (f'{load.upper()} {GROUPS[a]}→{GROUPS[b]}',f'{new.change(load,a,b):+.1f}%',
         f"{float(new.pair(load,a,b)['median_change_pct']):+.1f}%",new.pair_span(load,a,b)) for load,a,b in comparisons],
        (1.6,1.42,1.42,2.46),(0,),key='paired')
    p(f'正文批次：runs/{run.name}/；初轮批次：runs/{old_run.name}/。','Reference')
    p('表 2 与发布代价来自 preparation.json；表 A1 来自 calibration.json 与 rounds.csv；'
      '性能表与图 2–5 由 rounds.csv、summary.csv、paired.csv 生成。原始延迟样本在 raw/*.samples.csv.gz，'
      'CPU 快照在 *.stdout.json，正确性与路径记录在 verify/。图 1 是机制示意。README 列出复现与独立审计命令。','Reference')
    p('官方 ZIP 的 SHA-256：'+prep['python_docs']['sha256'],'Reference')
    h1('参考资料')
    reference(doc,'[1] Python Software Foundation. ',f"Python {prep['python_docs']['version']} 官方 HTML 文档 ZIP",prep['python_docs']['url'])
    reference(doc,'[2] Nginx. ','ngx_http_gzip_module','https://nginx.org/en/docs/http/ngx_http_gzip_module.html')
    reference(doc,'[3] Nginx. ','ngx_http_gzip_static_module','https://nginx.org/en/docs/http/ngx_http_gzip_static_module.html')
    reference(doc,'[4] Nginx. ','HTTP Core Module sendfile 与 keepalive_requests','https://nginx.org/en/docs/http/ngx_http_core_module.html#sendfile')
    reference(doc,'[5] Apple Developer 文档归档. ','Darwin sendfile(2) 接口说明','https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/sendfile.2.html')
    reference(doc,f"[6] Nginx {new.plan['nginx']['version']} 发布源码. ",'src/os/unix/ngx_darwin_sendfile_chain.c',new.plan['nginx']['url'])
    reference(doc,'[7] 郭健美. ','《系统优化的两个案例》，课程讲义，第 48–49 页。')
    output.parent.mkdir(parents=True,exist_ok=True)
    doc.save(output)
    if facts_out:
        facts={
            'schema':2,'run':str(run),'old_run':str(old_run),
            'requests':{load:new.count(load) for load in ('html','zip')},
            'window_s':[window_min,window_max],'verification_checks':audit['correctness']['checks'],
            'html_baseline_A_throughput_ratio':html_ratio,
            'zip_baseline_B_throughput_change_pct':new.change('zip','baseline','B'),
            'zip_baseline_B_cpu_change_pct':new.change('zip','baseline','B','cpu_cost'),
            'maximum_gzip_body_difference_bytes':body_delta,
            'report_sha256':hashlib.sha256(output.read_bytes()).hexdigest(),
            'figures':figures,'figure_manifest_sha256':hashlib.sha256((assets/'manifest.json').read_bytes()).hexdigest(),
            'context_sources_sha256':{str(x.relative_to(PROJECT)):hashlib.sha256(x.read_bytes()).hexdigest() for x in
                (old_run/'summary.csv',PILOT/'rounds.csv',FIRST_PILOT/'rounds.csv')},
            'sources_sha256':{x:hashlib.sha256((run/x).read_bytes()).hexdigest() for x in
                ('metadata.json','environment.json','preparation.json','summary.csv','rounds.csv','paired.csv','audit.json','calibration.json','verification.json')},
        }
        facts_out.parent.mkdir(parents=True,exist_ok=True)
        facts_out.write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(output)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True,help='审计通过的正式批次')
    parser.add_argument('--old-run',type=Path,default=OLD,help='保留的初轮正式数据')
    parser.add_argument('--assets',type=Path,default=PROJECT/'report_assets',help='report_figures.py 生成的图表目录')
    parser.add_argument('--out',type=Path,required=True,help='输出可编辑 .docx')
    parser.add_argument('--facts-out',type=Path,help='报告数字与来源哈希清单，建议置于 report_assets')
    args=parser.parse_args()
    build_report(args.run.resolve(),args.old_run.resolve(),args.out.resolve(),args.facts_out,args.assets.resolve())
