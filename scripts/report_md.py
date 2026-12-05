"""Build a reader-facing Markdown report from saved evidence, without rerunning benchmarks."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
from statistics import median

PROJECT=Path(__file__).resolve().parent.parent
DEFAULT_RUN=PROJECT/'runs/20261204-214936-formal-ytnyegx3'
OLD=PROJECT/'runs/20261119-015858-formal-1nchmx32'
PILOT=PROJECT/'runs/20261119-015658-pilot-3w3x0aa_'
FIRST=PROJECT/'runs/diagnostics/20261119-015030-pilot-jc1dvrmf'
SOURCES=('metadata.json','environment.json','preparation.json','summary.csv','rounds.csv','paired.csv','audit.json','calibration.json','verification.json')
LABELS={'baseline':'基线','A':'A','B':'B','AB':'A+B'}

def read(p):return json.loads(p.read_text(encoding='utf-8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def rows(p):
    with p.open(encoding='utf-8',newline='') as f:return list(csv.DictReader(f))

class Evidence:
    def __init__(self,run,validate=True):
        self.run=run;self.rounds=rows(run/'rounds.csv')
        self.summary={(r['workload'],r['group'],r['metric']):r for r in rows(run/'summary.csv')}
        self.pairs={(r['workload'],r['from'],r['to'],r['metric']):r for r in rows(run/'paired.csv')}
        self.prep=read(run/'preparation.json');self.meta=read(run/'metadata.json')
        self.audit=read(run/'audit.json');self.env=read(run/'environment.json');self.verify=read(run/'verification.json')
        if not validate:return
        if self.audit['status']!='valid':raise ValueError('Report requires a valid saved batch')
        for load in ('html','zip'):
            total=self.audit['totals'][load]
            assert self.count(load)==total['requests']
            assert total['errors']==total['new_connections']==0
    def v(self,l,g,m,key='median'):return float(self.summary[l,g,m][key])
    def f(self,l,g,m,d=1):return f'{self.v(l,g,m):,.{d}f}'
    def ratio(self,l,a,b,m='throughput'):return self.v(l,b,m)/self.v(l,a,m)
    def pct(self,l,a,b,m='throughput'):return 100*(self.ratio(l,a,b,m)-1)
    def pair(self,l,a,b):return self.pairs[l,a,b,'throughput']
    def span(self,l,a,b):
        p=self.pair(l,a,b);return f"{float(p['min_change_pct']):+.1f}% 至 {float(p['max_change_pct']):+.1f}%"
    def component(self,l,g,which):
        return median(float(r['server_'+which+'_s'])*(1e6/int(r['ok']) if l=='html' else 2**30/int(r['body_bytes_ok']))
            for r in self.rounds if r['workload']==l and r['group']==g)
    def count(self,l):return sum(int(r['ok']) for r in self.rounds if r['workload']==l)
    def peak(self,l):return max(float(r['client_max_thread_pct']) for r in self.rounds if r['workload']==l)


def build(run,old_run,figures,out):
    b=Evidence(run);old=Evidence(old_run,validate=False);prep=b.prep
    manifest=read(figures/'manifest.json')
    for n,h in manifest['inputs_sha256'].items():
        if sha(run/n)!=h:raise ValueError('Figure source differs: '+n)
    for n,item in manifest['figures'].items():
        if sha(figures/n)!=item['sha256']:raise ValueError('Figure image differs: '+n)
    pilot={(r['group'],r['workload']):r for r in rows(PILOT/'rounds.csv')}
    first=next(r for r in rows(FIRST/'rounds.csv') if r['group']=='AB' and r['workload']=='zip')
    low=min(float(r['wall_s']) for r in b.rounds);high=max(float(r['wall_s']) for r in b.rounds)
    gz=lambda g:{r['uri']:r['received_bytes'] for r in b.verify[g] if r['uri'].startswith('/docs/') and r['accept_encoding']=='gzip'}
    dyn,static=gz('baseline'),gz('A');delta=max(abs(dyn[k]-static[k]) for k in dyn)
    clock=b.env['cpu_clock_check'];fig_refs=[]
    def fig(name,alt,caption):
        assert name in manifest['figures'],name
        link=Path(os.path.relpath(figures/name,out.parent)).as_posix()
        fig_refs.append({'file':name,'link':link,'sha256':sha(figures/name),'alt':alt,'caption':caption})
        return f'![{alt}]({link})\n\n*{caption}*'
    zip_last=next(r for r in b.rounds if r['workload']=='zip' and r['group']=='B' and int(r['round'])==4)
    text=f'''# Nginx 静态文档服务的性能优化：网页预压缩与文件发送路径的实测比较

《软件系统优化》课程项目

## 摘要

本项目以 Nginx 静态文档服务为对象，研究发布时预压缩和文件发送路径优化对服务性能的影响。实验采用同一版本的 Python 官方文档，分别测量网页查阅与离线 ZIP 下载，设置两因素四组对照，每组重复四轮，并通过校准工作量保证测量窗口长度。预压缩使 HTML 吞吐达到基线的 **{b.ratio('html','baseline','A'):.1f} 倍**；启用 sendfile 后，ZIP 有效吞吐增加 **{b.pct('zip','baseline','B'):.1f}%**，单位数据 worker CPU 减少 **{-b.pct('zip','baseline','B','cpu_cost'):.1f}%**。两类负载的 CPU 节省分别以用户态与系统态为主，与两项优化的作用环节一致。组合配置能够覆盖两类请求，但逐轮结果未形成始终优于单项配置的排序。以上结论限定于本机回环网络、单 worker、固定并发和热文件条件。

## 1 背景与目标

### 1.1 应用场景

技术文档站有两类常见操作：在线查阅网页，以及下载完整离线资料。网页查阅关注一次请求能否迅速完成，离线下载关注完整文件的传输效率。两者共享内容来源，却可能受不同成本限制：固定网页可以提前生成压缩表示，现成下载文件则适合单独评价发送路径。

这类场景的优化价值在于识别每条请求路径中的重复工作。性能比较必须以响应内容正确为前提，并同时观察吞吐、延迟和资源消耗，才能判断收益来自哪里、适用于什么请求。

### 1.2 研究问题

第一个问题是：固定网页反复在线压缩的成本有多大，提前压缩是否值得？待检验的假设是，预压缩能减少单位请求的用户态 CPU，并改善吞吐与请求完成时间。

第二个问题是：提供已经准备好的 ZIP 时，改变发送路径能否提高吞吐或降低单位数据 CPU？对应假设是，sendfile 可以减少这条路径的系统态成本。两项假设分别由网页和下载负载检验，再观察组合效果。

## 2 研究方案

### 2.1 资料依据

Nginx 官方将 gzip 描述为响应压缩过滤器，将 gzip_static 描述为使用现成 `.gz` 文件的模块[2][3]。这为将固定网页的压缩计算提前到发布阶段提供了依据。`sendfile` 指令控制 `sendfile()` 的使用[4]；Darwin 接口用于把常规文件内容发送到流套接字[5]。这些资料说明了可选择的机制与适用条件，具体收益仍须实测。

### 2.2 优化设计

**A 是应用与发布阶段优化。** 网页发布时预先生成 gzip 副本，请求到来时直接提供。动态压缩与预压缩都使用 {b.meta['plan']['gzip_level']} 级，避免将压缩强度差异混入比较。

**B 是操作系统文件发送路径优化。** 通过 `sendfile off/on` 切换现成文件的发送方式。两项都通过 Nginx 配置启用，但改变的环节不同，如图 1 所示。

{fig('processing_paths.png','动态压缩、发布时预压缩与文件发送路径示意','图 1　两项优化作用的处理环节。发布时生成的压缩副本可被后续请求复用；路径切换的收益由实验检验。')}

### 2.3 对照设置

| 组别 | 网页压缩方式 | 文件发送方式 | 主要用途 |
| --- | --- | --- | --- |
| 基线 | 动态 gzip | sendfile off | 提供参考条件 |
| A | 发布时预压缩 | sendfile off | 与基线比较预压缩作用 |
| B | 动态 gzip | sendfile on | 与基线比较发送路径 |
| A+B | 发布时预压缩 | sendfile on | 检验组合及另一因素下的作用 |

四组构成两因素对照，用于分辨两项措施的独立作用及组合效果。除这两个变量外，Nginx 配置保持一致。

下载负载采用官方原始 ZIP，并在该路由关闭动态 gzip 和 gzip_static。ZIP 已是压缩文件，保持其内容和大小相同，可以避免把再次 HTTP 压缩的计算和传输量变化混入 sendfile 对照。预压缩开关对 ZIP 没有预期的直接作用，因此基线与 A 的下载结果也可以辅助观察额外运行波动。

## 3 实验方法

### 3.1 环境与负载

实验机器为 Apple M5（Mac17,2），24 GiB 内存，arm64 macOS 26.3。Nginx {b.meta['plan']['nginx']['version']} 使用一个 worker，通过本地回环网络提供服务。客户端采用四个 libcurl 线程，每线程顺序复用一条 HTTP/1.1 连接，明确发送 `Accept-Encoding: gzip`。使用项目独立的配置、日志和进程管理，保留原有服务。

资料来自 Python {prep['python_docs']['version']} 官方 HTML 文档包[1]。网页选择首页、流程控制教程、pathlib 参考和内置类型参考，覆盖不同体量。4:3:2:1 是人工设定的访问分布：增加小页面的重复访问，同时保留大页面请求，并非真实用户访问日志。图 2 同时展示访问比例与页面大小，说明两者并不是同一件事。

{fig('workload.png','四个文档页面的请求比例与原始大小','图 2　网页访问负载。圆环表示人工设定的请求次数占比，柱形表示原始页面大小；请求比例不等于传输字节占比。')}

网页测量只接收 HTML 正文，延迟从发起请求到正文接收完成，不包括浏览器解压、解析、其他资源和渲染。离线下载使用同一版本的原始 ZIP，大小为 **{prep['python_docs']['bytes']:,} B（{prep['python_docs']['bytes']/2**20:.2f} MiB）**，每次均完整接收并检查内容。

### 3.2 预实验与校准

最初预实验在接收 ZIP 时计算 SHA-256，A+B 的最忙客户端线程达到单核的 **{float(first['client_max_thread_pct']):.1f}%**。这提示接收端校验可能限制服务端性能的观察。随后将参考副本的 SHA-256 校验移到计时前，计时中逐字节核对每份 ZIP，另保留非计时完整下载的 SHA-256 检查。复测最忙线程降至 **{float(pilot['AB','zip']['client_max_thread_pct']):.1f}%**，为服务端对照留下余量。

CPU 时间也经同进程 `getrusage` 交叉核对，确认 `proc_pid_rusage` 原始值需要按 Mach 时间基准换算。修正后的预实验中，基线 HTML worker 约占单核 {float(pilot['baseline','html']['server_cpu_pct']):.1f}%，以用户态为主；基线 ZIP 约占 {float(pilot['baseline','zip']['server_cpu_pct']):.1f}%，以系统态为主。这些观察使两个研究问题有了资源使用方面的依据。

初轮固定相同请求数，优化后 A 的 HTML 每轮仅持续 {old.v('html','A','wall_s','minimum'):.3f}–{old.v('html','A','wall_s','maximum'):.3f} 秒。如此短的窗口能显示大幅差异，却不适合细论几个百分点。因此正式方案改为先校准工作量：每个条件至少观察 2 秒，按目标 15 秒推算请求数，再将数量锁定用于四轮；HTML 按完整十次访问循环取整，保持请求比例。正式窗口预设接受范围为 **10–25 秒**，32 个窗口实际为 **{low:.2f}–{high:.2f} 秒**。

{fig('measurement_windows.png','四轮八种条件的正式测量窗口','图 3　正式测量窗口。每个单元对应一轮中的一个负载与配置条件；全部窗口满足预先设定的 10–25 秒范围。')}

各组工作量可以不同，比较使用吞吐、延迟和单位工作量 CPU。连接请求上限统一提高到 10,000,000，并继续要求计时内新建连接数为零，以保持长连接条件。

### 3.3 测量与验证

每个窗口先预热 HTML 800 次或 ZIP 48 次。四轮按平衡顺序交错运行配置，使每组分别处于第一至第四位置；网页和下载的先后按轮交替。正式计时关闭访问日志与调试日志。

HTML 吞吐为每秒成功请求数；P95 从每轮原始延迟样本按最近秩求第 95 百分位，再报告四轮 P95 的中位数。ZIP 有效吞吐只统计完整且内容正确的文件字节，使用 MiB/s；单次完整下载耗时先取每轮中位数，再汇总四轮。CPU 只包括 Nginx worker 的用户态与系统态时间，按千请求或 GiB 归一化。

结果以四轮为重复实验单位。正文用各组中位数之比概括总体差异，用同轮配对变化检查方向是否一致；图中的最小至最大范围描述所见波动，不是置信区间。数百万个请求是轮内样本，不能视作数百万次独立重复实验。

`nginx -V` 确认编译时包含 gzip_static 模块。独立正确性检查共 **{b.audit['correctness']['checks']} 项**，全部通过：gzip 响应头正确，网页解压后与原文相同，预压缩响应与生成的副本相同，ZIP 完整下载的 SHA-256 与固定资料包一致。计时阶段，HTML 检查状态、编码及已核验的正文长度，ZIP 逐字节核对内容。独立调试请求结合固定版本的发送实现[6]确认了 sendfile 的实际路径；日志在计时外采集。

正式测量共完成 **{b.count('html'):,} 次 HTML 请求**与 **{b.count('zip'):,} 次 ZIP 下载**，错误和计时内新建连接均为零。最忙客户端线程最高分别为单核的 **{b.peak('html'):.1f}%** 和 **{b.peak('zip'):.1f}%**，低于预先设定的 85% 上限。请求、正文、连接条件、测量窗口或客户端余量不满足条件时，该轮会被标为无效并保留证据。

## 4 结果分析

### 4.1 网页查阅

预压缩使 HTML 成功吞吐从 **{b.f('html','baseline','throughput',0)}** 增至 **{b.f('html','A','throughput',0)} 请求/秒**，达到基线的 **{b.ratio('html','baseline','A'):.1f} 倍**；P95 从 **{b.f('html','baseline','p95_ms',3)} ms** 降至 **{b.f('html','A','p95_ms',3)} ms**。在 sendfile 开启的另一对照中，B 到 A+B 的吞吐为原来的 **{b.ratio('html','B','AB'):.1f} 倍**。图 4 将四组中位数与逐轮波动放在一起展示。

{fig('html_performance.png','四组网页吞吐与P95的柱形和逐轮观察点','图 4　网页性能。柱高概括四轮中位数，观察点与范围线呈现逐轮波动；吞吐越高越好，P95 越低越好。')}

吞吐与 P95 描述的是总体处理能力和较慢请求的完成时间。图 5 进一步展开基线与 A 的原始请求延迟分布，使读者可以观察差异是否只出现在一个分位数。由于两组每轮工作量不同，直方图先将每轮样本归一化为各箱占比，再对四轮等权平均；横轴采用对数刻度与统一分箱，保留全部成功请求。

{fig('html_latency_histogram.png','基线与预压缩网页请求的完整延迟分布直方图','图 5　HTML 请求完成时间的分布。每个柱的高度为该延迟箱内请求占比的四轮平均值；对数分箱覆盖完整范围，不能把这些请求当作独立实验轮次。')}

延迟分布的主体从毫秒级移向亚毫秒级，同时仍有少量较慢请求。完整分布补充了 P95 未覆盖的尾部信息。

基线与 A 的单位请求 CPU 从 **{b.f('html','baseline','cpu_cost',1)}** 降至 **{b.f('html','A','cpu_cost',1)} ms/千请求**。吞吐、延迟和 CPU 的变化共同支持预压缩适合本实验的固定网页负载。对动态 gzip 网页，单独开启 sendfile 的同轮吞吐变化为 **{b.span('html','baseline','B')}**，四轮均未改善。该开关的收益取决于响应如何生成，不能从 ZIP 的结果直接推及动态网页。

### 4.2 离线下载

基线到 B 的 ZIP 有效吞吐从 **{b.f('zip','baseline','throughput',0)}** 增至 **{b.f('zip','B','throughput',0)} MiB/s**，增加 **{b.pct('zip','baseline','B'):.1f}%**。单次完整下载耗时从 **{b.f('zip','baseline','median_ms',2)} ms** 降至 **{b.f('zip','B','median_ms',2)} ms**，单位数据 CPU 从 **{b.f('zip','baseline','cpu_cost',4)}** 降至 **{b.f('zip','B','cpu_cost',4)} s/GiB**，减少 **{-b.pct('zip','baseline','B','cpu_cost'):.1f}%**。

{fig('zip_performance.png','四组ZIP有效吞吐完整下载耗时和单位CPU','图 6　离线下载的三个指标。柱形、观察点与范围线分别呈现中位数、逐轮值和最小至最大范围；吞吐应结合完整下载耗时与单位数据 CPU 一起判断。')}

A 到 A+B 的吞吐也增加 **{b.pct('zip','A','AB'):.1f}%**，单位数据 CPU 减少 **{-b.pct('zip','A','AB','cpu_cost'):.1f}%**，与另一组发送路径对照方向一致。基线与 B 的 worker CPU 占单核分别为 {b.f('zip','baseline','server_cpu_pct')}% 和 {b.f('zip','B','server_cpu_pct')}%。占用率相近时，B 传输了更多有效数据，说明评价效率需要看完成同一 GiB 所消耗的 CPU 时间。

基线到 A 的 ZIP 吞吐中位数变化为 **{b.pct('zip','baseline','A'):+.1f}%**，同轮变化为 **{b.span('zip','baseline','A')}**。这一对照保持 ZIP 内容与 HTTP 压缩设置相同，小幅变化更适合用于观察运行波动，不能归因为 ZIP 的预压缩收益。

### 4.3 CPU分解

图 7 将用户态和系统态时间分别按单位工作量归一化。各分量独立取四轮中位数，面板使用独立刻度；两项分量中位数之和不一定等于总 CPU 中位数。

{fig('cpu_breakdown.png','网页与ZIP的用户态和系统态单位CPU分解','图 7　单位工作量 CPU 分解。分面呈现用户态与系统态成本，避免占比图掩盖总量变化；各面板独立刻度。')}

HTML 基线用户态成本为 **{b.component('html','baseline','user'):.2f} ms/千请求**，A 为 **{b.component('html','A','user'):.2f} ms/千请求**；系统态分别为 **{b.component('html','baseline','sys'):.2f}** 与 **{b.component('html','A','sys'):.2f} ms/千请求**。用户态成本显著降低，与减少重复在线压缩的解释一致。四个页面的动态 gzip 与预压缩正文长度最多只相差 **{delta} B**，解压内容相同，因此巨大的吞吐差异不能用正文显著缩小来解释。

ZIP 基线的用户态与系统态分别为 **{b.component('zip','baseline','user'):.5f}**、**{b.component('zip','baseline','sys'):.5f} s/GiB**，B 为 **{b.component('zip','B','user'):.5f}**、**{b.component('zip','B','sys'):.5f} s/GiB**。节省主要发生在系统态，与发送路径改变的解释一致。官方机制说明、实际路径检查和 CPU 分量变化相互补充，但尚不能据此测定内核拷贝次数。

### 4.4 波动与组合

中位数便于比较总体水平，逐轮变化则保留了运行状态的差异。图 8 展开四轮吞吐：网页动态压缩和预压缩因数量级不同而分面显示；下载负载在同一面板比较四组。折线仅连接相同配置的重复观察，四个点不足以建立随时间变化的趋势模型。

{fig('rounds.png','四轮HTML和ZIP吞吐折线图','图 8　逐轮吞吐。三个面板分别展示动态网页、预压缩网页与 ZIP 下载，各自使用清楚标注的刻度；同一轮内配置仍按交错顺序依次测量。')}

基线到 B 的 ZIP 同轮吞吐变化为 **{b.span('zip','baseline','B')}**，四轮方向一致。组合配置与单项配置之间则不同：A+B 相对 A 的 HTML 吞吐，组中位数之比变化为 **{b.pct('html','A','AB'):+.1f}%**，同轮变化中位数却为 **{float(b.pair('html','A','AB')['median_change_pct']):+.1f}%**。图 9 显示四轮有升有降，因而不能据此形成稳定的配置排序。

{fig('combination.png','A+B相对A和B的四轮吞吐变化发散柱形图','图 9　组合配置的同轮吞吐变化。零线以上表示 A+B 更高，以下表示更低；HTML 与 ZIP 分别以 A、B 为参照。')}

ZIP 中 A+B 相对 B 的同轮变化为 **{b.span('zip','B','AB')}**，也跨过零。B 第四轮吞吐为 **{float(zip_last['throughput']):,.0f} MiB/s**，窗口为 **{float(zip_last['wall_s']):.2f} 秒**，仍满足预定条件，完整保留。延长窗口旨在降低瞬时状态对短测量的影响，但不能消除所有运行波动。

两种统计口径描述的侧重点不同：组中位数之比概括各组总体水平，同轮变化中位数概括配对收益。它们的方向差异与逐轮升降共同说明，小幅差异应结合轮次波动判断。组合配置能够同时覆盖两类请求，却未被证明在每项指标上都优于单项。

## 5 讨论与反思

### 5.1 测量修正

预实验中的客户端哈希开销说明，评价服务端之前必须确认压测端有余量；CPU 单位核对使资源指标可解释。初轮优化组不足一秒的窗口又说明，相同请求数未必形成同样充分的观察。校准后锁定各条件工作量，既延长了观察，又避免在正式轮次中根据结果临时调整参数。

主要收益在较长窗口下仍然存在，组合效果却继续波动。因此，实验结论应说明各项措施适合哪类成本，并区分大幅收益与小幅差异。初轮和校准后的两批工作量与窗口不同，分别分析，不合并为八次同条件实验。

### 5.2 发布代价

本次为 **{prep['html_count']} 个 HTML** 生成预压缩副本耗时 **{prep['wall_seconds']:.3f} 秒**，新增逻辑文件大小 **{prep['gzip_added_bytes']/2**20:.2f} MiB**，文件系统分配量为 **{prep['gzip_allocated_bytes']/2**20:.2f} MiB**。预压缩以发布时间和存储空间换取较低的在线计算成本。页面更新时须同步生成压缩副本，否则接受 gzip 的客户端可能收到过期内容；发布流程能否可靠维护两种表示，也是方案代价的一部分。

### 5.3 适用范围

结果适用于实验的 Mac、单 worker、四条闭环 HTTP/1.1 长连接、热文件和本地回环。ZIP 的 MiB/s 不代表磁盘或外网速度；同机收发、异构核心调度、背景任务和接收端校验都可能影响结果。实验没有检验 TLS、冷缓存、其他并发数或独立客户端，worker CPU 也不能代表整机能耗。

机制证据支持解释，但不等于隔离了每个内部步骤。预压缩还会改变响应生成和传输方式，全部差值并非单独测得的 zlib 函数时间；sendfile 的路径检查也未直接追踪每次内核拷贝。相关公开资料与本机没有相同的基准条件，因此本报告比较其机制与适用条件，不直接对比外部性能数字。

## 6 结论

在本实验条件下，发布时预压缩使 HTML 吞吐达到基线的 **{b.ratio('html','baseline','A'):.1f} 倍**，单位请求 CPU 减少 **{-b.pct('html','baseline','A','cpu_cost'):.1f}%**；sendfile 使 ZIP 有效吞吐增加 **{b.pct('zip','baseline','B'):.1f}%**，单位数据 CPU 减少 **{-b.pct('zip','baseline','B','cpu_cost'):.1f}%**。内容与连接条件检查均通过，四轮观察支持两项措施各自作用于不同成本。

对固定文档服务，预压缩能够用发布代价换取较低的在线计算成本；现成下载文件则需要单独评价发送路径。组合配置可以覆盖两类请求，其价值应结合负载组成判断。对与轮次波动相当的小幅差异，本实验最多支持“尚未观察到稳定收益”，而不是给出普遍适用的配置排序。

## 参考资料

1. Python Software Foundation. [Python {prep['python_docs']['version']} 官方 HTML 文档包]({prep['python_docs']['url']})。
2. Nginx. [ngx_http_gzip_module](https://nginx.org/en/docs/http/ngx_http_gzip_module.html)。
3. Nginx. [ngx_http_gzip_static_module](https://nginx.org/en/docs/http/ngx_http_gzip_static_module.html)。
4. Nginx. [HTTP Core Module：sendfile](https://nginx.org/en/docs/http/ngx_http_core_module.html#sendfile)。
5. Apple Developer 文档归档. [Darwin sendfile(2)](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/sendfile.2.html)。
6. Nginx {b.meta['plan']['nginx']['version']}. [官方发布源码]({b.meta['plan']['nginx']['url']})，Darwin 文件发送实现用于核对调试日志的含义。

AI 协助范围：调研资料、源码查证、实现、构建、测试、数据整理和报告撰写。'''
    out.parent.mkdir(parents=True,exist_ok=True);out.write_text(text,encoding='utf-8')
    facts={'schema':3,'run':run.name,'report_sha256':sha(out),'requests':{l:b.count(l) for l in ('html','zip')},
        'window_s':[low,high],'verification_checks':b.audit['correctness']['checks'],
        'main_results':{'html_baseline_A_throughput_ratio':b.ratio('html','baseline','A'),
            'zip_baseline_B_throughput_change_pct':b.pct('zip','baseline','B'),
            'zip_baseline_B_cpu_change_pct':b.pct('zip','baseline','B','cpu_cost')},
        'figures':fig_refs,'figures_manifest_sha256':sha(figures/'manifest.json'),
        'sources_sha256':{n:sha(run/n) for n in SOURCES},
        'context_sources_sha256':{str(p.relative_to(PROJECT)):sha(p) for p in (old_run/'summary.csv',PILOT/'rounds.csv',FIRST/'rounds.csv')},
        'generator_sha256':sha(Path(__file__))}
    (figures/'report-facts.json').write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'report':str(out),'figures':len(fig_refs),'report_sha256':facts['report_sha256']},ensure_ascii=False))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',type=Path,default=DEFAULT_RUN)
    p.add_argument('--old-run',type=Path,default=OLD)
    p.add_argument('--figures',type=Path,default=PROJECT/'figure')
    p.add_argument('--out',type=Path,default=PROJECT/'系统优化项目报告.md')
    a=p.parse_args();build(a.run.resolve(),a.old_run.resolve(),a.figures.resolve(),a.out.resolve())
