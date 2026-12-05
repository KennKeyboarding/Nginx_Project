"""Audit Markdown, plot data and saved measurements without running experiments.

Standard library only. Round summaries and paired effects are independently
recalculated; the latency histogram is reconstructed from raw request samples.
"""
import argparse
from bisect import bisect_right
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

PROJECT = Path(__file__).resolve().parent.parent
LABELS = {'baseline':'基线','A':'A','B':'B','AB':'A+B'}
SOURCES = ('metadata.json','environment.json','preparation.json','summary.csv','rounds.csv',
           'paired.csv','audit.json','calibration.json','verification.json')
CONTEXT = ('runs/20261119-015858-formal-1nchmx32/summary.csv',
           'runs/20261119-015658-pilot-3w3x0aa_/rounds.csv',
           'runs/diagnostics/20261119-015030-pilot-jc1dvrmf/rounds.csv')
IMAGE = re.compile(r'!\[([^\]\n]*)\]\(([^)\n]+)\)')


def require(condition, reason):
    if not condition: raise ValueError(reason)


def digest(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def read(path): return json.loads(Path(path).read_text(encoding='utf-8'))
def rows(path):
    with Path(path).open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))
def close(actual, expected, label):
    require(math.isclose(float(actual),float(expected),rel_tol=1e-10,abs_tol=1e-10),
            f'{label}: {actual!r} != {expected!r}')


class SavedEvidence:
    def __init__(self, run):
        self.root=Path(run)
        self.meta=read(self.root/'metadata.json'); self.prep=read(self.root/'preparation.json')
        self.audit=read(self.root/'audit.json'); self.env=read(self.root/'environment.json')
        self.verification=read(self.root/'verification.json')
        self.rounds=rows(self.root/'rounds.csv'); self.grouped={}
        require(self.meta['mode']=='formal' and self.audit['status']=='valid','valid formal batch required')
        require(self.meta['calibrated_requests_per_thread']==read(self.root/'calibration.json')['counts'],'calibration counts disagree')
        for r in self.rounds:
            key=r['workload'],r['group']; self.grouped.setdefault(key,[]).append(r)
            require(r['status']=='valid','invalid measurement')
            for name in ('errors','warmup_errors','new_connections'):
                require(int(r[name])==0,f'{key} {name} must be zero')
            n,size,wall=int(r['ok']),int(r['body_bytes_ok']),float(r['wall_s'])
            require(self.meta['acceptance']['min_wall_s']<=wall<=self.meta['acceptance']['max_wall_s'],'measurement window outside acceptance range')
            require(float(r['client_max_thread_pct'])<=self.meta['acceptance']['max_client_thread_pct'],'client CPU exceeds acceptance limit')
            require(n==int(r['requests']),'all timed requests must succeed')
            require(n==self.meta['plan']['concurrency']*self.meta['calibrated_requests_per_thread'][r['group']][r['workload']],'fixed request counts disagree')
            close(r['throughput'],n/wall if r['workload']=='html' else size/2**20/wall,'round throughput')
            scale=1e6/n if r['workload']=='html' else 2**30/size
            u,s=float(r['server_user_s']),float(r['server_sys_s'])
            for metric,expected in [('cpu_cost',(u+s)*scale),('cpu_user_cost',u*scale),('cpu_sys_cost',s*scale)]:
                close(r[metric],expected,'round '+metric)
        for load in ('html','zip'):
            require(self.total(load)==self.audit['totals'][load]['requests'],'audit count differs')
            require(self.audit['totals'][load]['errors']==self.audit['totals'][load]['new_connections']==0,'audit errors/reconnections')
            for group in LABELS:
                require(sorted(int(r['round']) for r in self.grouped[load,group])==[1,2,3,4],f'four unique rounds required: {load} {group}')
        self.summary_checks=0
        for r in rows(self.root/'summary.csv'):
            if r['metric']=='total_errors': close(r['median'],0,'summary errors')
            elif r['metric'] in self.rounds[0]:
                for stat in ('median','minimum','maximum'):
                    close(r[stat],self.value(r['workload'],r['group'],r['metric'],stat),'summary '+r['metric'])
                    self.summary_checks+=1
        self.pair_checks=0
        for r in rows(self.root/'paired.csv'):
            expected=self.pair(r['workload'],r['from'],r['to'],r['metric'])
            actual=json.loads(r['by_round_pct']); require(len(actual)==len(expected),'paired length')
            for a,b in zip(actual,expected): close(a,b,'paired round')
            for name,v in [('ratio_of_group_medians_pct',self.change(r['workload'],r['from'],r['to'],r['metric'])),
                           ('median_change_pct',median(expected)),('min_change_pct',min(expected)),('max_change_pct',max(expected))]:
                close(r[name],v,'paired '+name)
            self.pair_checks+=1
    def total(self,load): return sum(int(r['ok']) for r in self.rounds if r['workload']==load)
    def values(self,load,group,metric):
        return [float(r[metric]) for r in sorted(self.grouped[load,group],key=lambda r:int(r['round']))]
    def value(self,load,group,metric,stat='median'):
        return {'median':median,'minimum':min,'maximum':max}[stat](self.values(load,group,metric))
    def change(self,load,before,after,metric='throughput'):
        return 100*(self.value(load,after,metric)/self.value(load,before,metric)-1)
    def pair(self,load,before,after,metric='throughput'):
        return [100*(b/a-1) for a,b in zip(self.values(load,before,metric),self.values(load,after,metric))]
    def window(self): return [min(float(r['wall_s']) for r in self.rounds),max(float(r['wall_s']) for r in self.rounds)]


def markdown_images(text,report,figures):
    report,figures=Path(report).resolve(),Path(figures).resolve(); result=[]
    for match in IMAGE.finditer(text):
        alt,link=match.groups()
        require(bool(alt.strip()),'figure alt text must not be empty')
        require(link.startswith('figure/') and not any(c in link for c in ('\\','?','#')),
                'image link must be a plain relative figure/ path')
        relative=Path(link)
        require('..' not in relative.parts and not relative.is_absolute(),'image path traversal')
        path=(report.parent/relative).resolve()
        require(path.parent==figures,'image link resolves outside figure directory')
        require(path.is_file(),'missing figure: '+link)
        following=text[match.end():].lstrip('\r\n')
        caption=following.splitlines()[0].strip().strip('*') if following else ''
        require(re.match(r'^图\s*\d+\s*',caption),'image requires a visible numbered Chinese caption')
        result.append({'file':path.name,'alt':alt,'caption':caption,'sha256':digest(path)})
    require(result,'no Markdown figures found')
    names=[r['file'] for r in result]
    require(len(names)==len(set(names)),'duplicate figure link')
    labels=[re.match(r'^图\s*(\d+)',r['caption']).group(1) for r in result]
    require(len(labels)==len(set(labels)),'duplicate figure number')
    return result


def validate_narrative(text):
    headings=re.findall(r'^##\s+([1-6])\s+([^\n]+)$',text,re.M)
    require([n for n,_ in headings]==list('123456'),'main headings must be numbered 1 through 6 in order')
    require(all(len(title.strip())<=12 for _,title in headings),'main headings should remain short')
    prose=IMAGE.sub('',text)
    prose=re.sub(r'\]\(https?://[^)]+\)',']',prose)
    require(not re.search(r'/Users/|runs/|raw/|reproduction/|report_assets/|\.csv(?:\b|[，。])|\.json(?:\b|[，。])|README',prose),
            'local source/path instructions remain in report narrative')
    require('复核版' not in text and '2026 年 12 月 4 日' not in text,'obsolete version date')
    return len(headings)


def check_panel(panel,saved):
    load=panel['workload']; checked=0
    if 'from' in panel:
        expected=saved.pair(load,panel['from'],panel['to'])
        require(panel['rounds']==[1,2,3,4],'plotted round labels')
        require(len(panel['values'])==4,'paired plot length')
        for a,b in zip(panel['values'],expected): close(a,b,'paired plot'); checked+=1
        for key,value in [('median_change_pct',median(expected)),('ratio_of_group_medians_pct',saved.change(load,panel['from'],panel['to']))]:
            if key in panel: close(panel[key],value,'paired plot '+key)
    else:
        # The line chart splits HTML into dynamic/static panels with separate axes.
        metric=panel.get('metric','throughput')
        groups=[r['group'] for r in panel['groups']]
        require(groups and len(groups)==len(set(groups)) and set(groups)<=set(LABELS),'invalid or repeated plot groups')
        for g in panel['groups']:
            expected=saved.values(load,g['group'],metric)
            require(len(g['values'])==4,'plot round count')
            for a,b in zip(g['values'],expected): close(a,b,'plot round'); checked+=1
            for stat in ('median','minimum','maximum'):
                if stat in g: close(g[stat],saved.value(load,g['group'],metric,stat),'plot '+stat)
    return checked


def histogram_from_samples(path,edges):
    require(len(edges)>1 and all(a<b for a,b in zip(edges,edges[1:])),'histogram edges strictly increasing')
    counts=[0]*(len(edges)-1); times=[]
    with gzip.open(path,'rt',encoding='utf-8',newline='') as stream:
        for row in csv.DictReader(stream):
            require(row['ok']=='1' and row['http_status']=='200' and row['curl_code']=='0','histogram contains unsuccessful request')
            ns=int(row['elapsed_ns']); ms=ns/1e6; times.append(ns)
            index=bisect_right(edges,ms)-1
            if ms==edges[-1]: index=len(counts)-1
            require(0<=index<len(counts),'histogram truncates observations')
            counts[index]+=1
    require(times,'histogram requires observations')
    times.sort(); n=len(times)
    return {'n':n,'counts':counts,'percent':[c/n*100 for c in counts],
            'minimum_ms':times[0]/1e6,'maximum_ms':times[-1]/1e6,
            'p95_ms':times[math.ceil(.95*n)-1]/1e6}


def check_figures(manifest,saved):
    checked=0; hist_count=0
    for name,figure in manifest['figures'].items():
        data=figure['data']
        coverage={}
        for panel in data.get('panels',[]):
            checked+=check_panel(panel,saved)
            if 'groups' in panel:
                key=panel['workload'],panel.get('metric','throughput')
                coverage.setdefault(key,set()).update(g['group'] for g in panel['groups'])
        require(all(groups==set(LABELS) for groups in coverage.values()),'plot panels omit a comparison group')
        if 'bin_edges_ms' in data:
            edges=data['bin_edges_ms']; minima=[]; maxima=[]
            require({g['group'] for g in data['groups']}=={'baseline','A'},'histogram comparison groups')
            for group in data['groups']:
                require([r['round'] for r in group['rounds']]==[1,2,3,4],'histogram must include four rounds')
                actual_rounds=[]
                for record in group['rounds']:
                    entry=next(r for r in saved.rounds if r['workload']=='html' and r['group']==group['group'] and int(r['round'])==record['round'])
                    rel=entry['directory']+'/html.samples.csv.gz'
                    require(rel in manifest['inputs_sha256'],'raw histogram source hash absent')
                    actual=histogram_from_samples(saved.root/rel,edges)
                    for field in ('n','counts'): require(record[field]==actual[field],'histogram '+field)
                    require(actual['n']==int(entry['requests']),'histogram sample count differs from round')
                    require(len(record['percent'])==len(actual['percent']),'histogram percentage bin count')
                    for a,b in zip(record['percent'],actual['percent']): close(a,b,'histogram round percentage')
                    for field in ('minimum_ms','maximum_ms','p95_ms'): close(record[field],actual[field],'histogram '+field)
                    close(actual['p95_ms'],entry['p95_ms'],'histogram versus saved round P95')
                    actual_rounds.append(actual); hist_count+=actual['n']
                    minima.append(actual['minimum_ms']); maxima.append(actual['maximum_ms'])
                expected=[sum(r['percent'][i] for r in actual_rounds)/4 for i in range(len(edges)-1)]
                require(len(group['mean_percent'])==len(expected),'histogram mean bin count')
                for a,b in zip(group['mean_percent'],expected): close(a,b,'equal-round histogram percentage')
                require(group['total_requests']==sum(r['n'] for r in actual_rounds),'histogram group total')
            close(data['observed_minimum_ms'],min(minima),'histogram full minimum')
            close(data['observed_maximum_ms'],max(maxima),'histogram full maximum')
        elif 'wall_seconds' in data:
            require(data['groups']==list(LABELS),'window plot group order')
            require(len(data['wall_seconds'])==4,'window plot group count')
            require(data['columns']==[[load,round_] for load in ('html','zip') for round_ in range(1,5)],'window plot must cover all eight conditions')
            for group,row in zip(data['groups'],data['wall_seconds']):
                require(len(row)==len(data['columns']),'window plot columns')
                for value,(load,round_) in zip(row,data['columns']):
                    expected=saved.values(load,group,'wall_s')[int(round_)-1]
                    close(value,expected,'window plot'); checked+=1
            require(data['acceptance_seconds']==[saved.meta['acceptance']['min_wall_s'],saved.meta['acceptance']['max_wall_s']],'window acceptance range')
        elif 'sizes_KiB' in data:
            pages=saved.prep['measured_pages']
            require(data['pages']==pages,'workload page identities')
            require(len(data['sizes_KiB'])==len(pages),'workload page count')
            require(data['weights']==[p['weight'] for p in pages],'workload proportions')
            for a,p in zip(data['sizes_KiB'],pages): close(a,p['local_bytes']/1024,'workload size'); checked+=1
    return checked,hist_count


# Report prose checks are kept independent of the report generator.
def check_claims(text,saved,facts):
    text=text.replace('**','')
    value,change,pair=saved.value,saved.change,saved.pair
    prep,meta,audit=saved.prep,saved.meta,saved.audit
    fmt=lambda load,group,metric,digits:f'{value(load,group,metric):,.{digits}f}'
    span=lambda load,before,after:f'{min(pair(load,before,after)):+.1f}% 至 {max(pair(load,before,after)):+.1f}%'
    html_ratio=value('html','A','throughput')/value('html','baseline','throughput')
    expected_results={
        'html_baseline_A_throughput_ratio':html_ratio,
        'zip_baseline_B_throughput_change_pct':change('zip','baseline','B'),
        'zip_baseline_B_cpu_change_pct':change('zip','baseline','B','cpu_cost'),
    }
    require(facts['run']==saved.root.name,'report facts refer to another run')
    require(facts['requests']=={load:saved.total(load) for load in ('html','zip')},'report request totals')
    require(facts['window_s']==saved.window(),'report window facts')
    for key,expected in expected_results.items(): close(facts['main_results'][key],expected,'report main result '+key)
    checks=[record for group in saved.verification.values() for record in group]
    require(all(record['ok'] for record in checks),'failed correctness check')
    require(len(checks)==audit['correctness']['checks']==audit['correctness']['passed']==facts['verification_checks'],'correctness check count')
    compressed=lambda group:{r['uri']:r['received_bytes'] for r in saved.verification[group] if r['uri'].startswith('/docs/') and r['accept_encoding']=='gzip'}
    dynamic,static=compressed('baseline'),compressed('A')
    require(set(dynamic)==set(static)=={p['uri'] for p in prep['measured_pages']},'gzip content comparison page set')
    body_delta=max(abs(dynamic[k]-static[k]) for k in dynamic)
    window=saved.window(); acceptance=meta['acceptance']; plan=meta['plan']
    hardware=saved.env['hardware']; osversion=re.search(r'ProductVersion:\s*([^\n]+)',saved.env['os']).group(1)
    claims={
        'machine':f"实验机器为 {hardware['machdep.cpu.brand_string']}（{hardware['hw.model']}），{int(hardware['hw.memsize'])/2**30:.0f} GiB 内存，{saved.env['arch']} macOS {osversion}",
        'nginx_version':f"Nginx {plan['nginx']['version']}",
        'docs_version':f"Python {prep['python_docs']['version']} 官方 HTML 文档包",
        'gzip_level':f"动态压缩与预压缩都使用 {plan['gzip_level']} 级",
        'zip_size':f"{prep['python_docs']['bytes']:,} B（{prep['python_docs']['bytes']/2**20:.2f} MiB）",
        'window':f"{len(saved.rounds)} 个窗口实际为 {window[0]:.2f}–{window[1]:.2f} 秒",
        'acceptance_window':f"正式窗口预设接受范围为 {acceptance['min_wall_s']:g}–{acceptance['max_wall_s']:g} 秒",
        'calibration_min':f"每个条件至少观察 {plan['measurement']['calibration_min_seconds']:g} 秒",
        'calibration_target':f"按目标 {plan['measurement']['target_seconds']:g} 秒推算请求数",
        'warmup':f"每个窗口先预热 HTML {plan['workloads']['html']['warmup_per_thread']*plan['concurrency']} 次或 ZIP {plan['workloads']['zip']['warmup_per_thread']*plan['concurrency']} 次",
        'client_acceptance':f"低于预先设定的 {acceptance['max_client_thread_pct']:g}% 上限",
        'correctness':f"独立正确性检查共 {len(checks)} 项，全部通过",
        'html_count':f"{saved.total('html'):,} 次 HTML 请求",
        'zip_count':f"{saved.total('zip'):,} 次 ZIP 下载",
        'error_conditions':'错误和计时内新建连接均为零',
        'html_ratio':f"基线的 {html_ratio:.1f} 倍",
        'html_throughput':f"HTML 成功吞吐从 {fmt('html','baseline','throughput',0)} 增至 {fmt('html','A','throughput',0)} 请求/秒",
        'html_p95':f"P95 从 {fmt('html','baseline','p95_ms',3)} ms 降至 {fmt('html','A','p95_ms',3)} ms",
        'html_B_AB':f"B 到 A+B 的吞吐为原来的 {value('html','AB','throughput')/value('html','B','throughput'):.1f} 倍",
        'html_cpu':f"基线与 A 的单位请求 CPU 从 {fmt('html','baseline','cpu_cost',1)} 降至 {fmt('html','A','cpu_cost',1)} ms/千请求",
        'html_cpu_reduction':f"单位请求 CPU 减少 {abs(change('html','baseline','A','cpu_cost')):.1f}%",
        'html_dynamic_sendfile':f"单独开启 sendfile 的同轮吞吐变化为 {span('html','baseline','B')}",
        'zip_gain':f"有效吞吐增加 {change('zip','baseline','B'):.1f}%",
        'zip_cpu_reduction':f"单位数据 worker CPU 减少 {abs(change('zip','baseline','B','cpu_cost')):.1f}%",
        'zip_throughput':f"ZIP 有效吞吐从 {fmt('zip','baseline','throughput',0)} 增至 {fmt('zip','B','throughput',0)} MiB/s",
        'zip_latency':f"单次完整下载耗时从 {fmt('zip','baseline','median_ms',2)} ms 降至 {fmt('zip','B','median_ms',2)} ms",
        'zip_cpu':f"单位数据 CPU 从 {fmt('zip','baseline','cpu_cost',4)} 降至 {fmt('zip','B','cpu_cost',4)} s/GiB",
        'zip_A_AB':f"A 到 A+B 的吞吐也增加 {change('zip','A','AB'):.1f}%，单位数据 CPU 减少 {abs(change('zip','A','AB','cpu_cost')):.1f}%",
        'zip_worker':f"基线与 B 的 worker CPU 占单核分别为 {fmt('zip','baseline','server_cpu_pct',1)}% 和 {fmt('zip','B','server_cpu_pct',1)}%",
        'zip_A_control':f"基线到 A 的 ZIP 吞吐中位数变化为 {change('zip','baseline','A'):+.1f}%，同轮变化为 {span('zip','baseline','A')}",
        'html_cpu_user':f"HTML 基线用户态成本为 {value('html','baseline','cpu_user_cost'):.2f} ms/千请求，A 为 {value('html','A','cpu_user_cost'):.2f} ms/千请求",
        'html_cpu_system':f"系统态分别为 {value('html','baseline','cpu_sys_cost'):.2f} 与 {value('html','A','cpu_sys_cost'):.2f} ms/千请求",
        'zip_cpu_baseline':f"ZIP 基线的用户态与系统态分别为 {value('zip','baseline','cpu_user_cost'):.5f}、{value('zip','baseline','cpu_sys_cost'):.5f} s/GiB",
        'zip_cpu_B':f"B 为 {value('zip','B','cpu_user_cost'):.5f}、{value('zip','B','cpu_sys_cost'):.5f} s/GiB",
        'body_difference':f"正文长度最多只相差 {body_delta} B",
        'zip_B_paired':f"基线到 B 的 ZIP 同轮吞吐变化为 {span('zip','baseline','B')}",
        'html_AB_medians':f"组中位数之比变化为 {change('html','A','AB'):+.1f}%",
        'html_AB_paired':f"同轮变化中位数却为 {median(pair('html','A','AB')):+.1f}%",
        'zip_AB_paired':f"ZIP 中 A+B 相对 B 的同轮变化为 {span('zip','B','AB')}",
        'publish_time':f"为 {prep['html_count']} 个 HTML 生成预压缩副本耗时 {prep['wall_seconds']:.3f} 秒",
        'publish_storage':f"逻辑文件大小 {prep['gzip_added_bytes']/2**20:.2f} MiB",
        'publish_allocated':f"文件系统分配量为 {prep['gzip_allocated_bytes']/2**20:.2f} MiB",
    }
    require(set(CONTEXT)<=set(facts['context_sources_sha256']),'missing historical evidence hashes')
    project=saved.root.parent.parent
    old_window=next(r for r in rows(project/CONTEXT[0]) if r['workload']=='html' and r['group']=='A' and r['metric']=='wall_s')
    pilot={(r['group'],r['workload']):r for r in rows(project/CONTEXT[1])}
    initial=next(r for r in rows(project/CONTEXT[2]) if r['group']=='AB' and r['workload']=='zip')
    last=next(r for r in saved.grouped['zip','B'] if int(r['round'])==4)
    claims.update({
        'initial_client_hash_cpu':f"最忙客户端线程达到单核的 {float(initial['client_max_thread_pct']):.1f}%",
        'corrected_client_cpu':f"复测最忙线程降至 {float(pilot['AB','zip']['client_max_thread_pct']):.1f}%",
        'pilot_html_cpu':f"基线 HTML worker 约占单核 {float(pilot['baseline','html']['server_cpu_pct']):.1f}%",
        'pilot_zip_cpu':f"基线 ZIP 约占 {float(pilot['baseline','zip']['server_cpu_pct']):.1f}%",
        'initial_short_window':f"A 的 HTML 每轮仅持续 {float(old_window['minimum']):.3f}–{float(old_window['maximum']):.3f} 秒",
        'client_maxima':f"最忙客户端线程最高分别为单核的 {max(float(r['client_max_thread_pct']) for r in saved.rounds if r['workload']=='html'):.1f}% 和 {max(float(r['client_max_thread_pct']) for r in saved.rounds if r['workload']=='zip'):.1f}%",
        'zip_B_last_round':f"B 第四轮吞吐为 {float(last['throughput']):,.0f} MiB/s，窗口为 {float(last['wall_s']):.2f} 秒",
    })
    for name,expected in claims.items(): require(expected in text,f'prose claim {name} absent or incorrect: {expected}')
    return list(claims)


def validate_report(run,report,figures):
    run,report,figures=Path(run),Path(report),Path(figures)
    text=report.read_text(encoding='utf-8'); facts=read(figures/'report-facts.json')
    require(facts.get('schema')==3,'Markdown report facts schema 3 required')
    require(facts['report_sha256']==digest(report),'report hash differs from facts')
    require(set(SOURCES).issubset(facts['sources_sha256']),'required source hashes absent')
    for name,sha in facts['sources_sha256'].items(): require(digest(run/name)==sha,'report source hash '+name)
    for name,sha in facts.get('context_sources_sha256',{}).items(): require(digest(run.parent.parent/name)==sha,'historical source hash '+name)
    manifest=read(figures/'manifest.json')
    require(manifest.get('schema_version')==2,'figure manifest schema 2 required')
    require(facts['figures_manifest_sha256']==digest(figures/'manifest.json'),'figure manifest hash differs')
    for name,sha in manifest['inputs_sha256'].items(): require(digest(run/name)==sha,'figure input hash '+name)
    saved=SavedEvidence(run); images=markdown_images(text,report,figures); heading_count=validate_narrative(text)
    require(facts['generator_sha256']==digest(PROJECT/'scripts/report_md.py'),'report generator hash mismatch')
    records=facts['figures']
    require(len(records)==len(images) and len({r['file'] for r in records})==len(records),'figure facts count or duplicate')
    require([r['file'] for r in records]==[r['file'] for r in images],'figure facts order differs')
    for record,image in zip(records,images):
        for key in ('file','alt','caption','sha256'): require(record[key]==image[key],'figure fact differs: '+key)
        require(record['link']=='figure/'+image['file'],'figure fact link differs')
    for image in images:
        require(image['file'] in manifest['figures'],'figure missing from manifest')
        require(manifest['figures'][image['file']]['sha256']==image['sha256'],'linked figure hash mismatch')
    require(set(manifest['figures']).issubset({r['file'] for r in images}),'generated figure not used in report')
    claims=check_claims(text,saved,facts)
    plot_count,hist_count=check_figures(manifest,saved)
    return {'status':'passed','report_sha256':digest(report),'measurement_run':run.name,
            'main_headings_checked':heading_count,'prose_claims_checked':claims,
            'figures_checked':[r['file'] for r in images],'plot_values_recalculated':plot_count,
            'histogram_samples_checked':hist_count,'summary_cells_recalculated':saved.summary_checks,
            'paired_comparisons_recalculated':saved.pair_checks,'report_facts_and_source_hashes_match':True,
            'scope':'Saved metrics recalculated; histogram rebuilt from raw samples. No performance experiment started.'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--figures',type=Path,default=PROJECT/'figure')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args(argv)
    try: result=validate_report(args.run,args.report,args.figures)
    except (ValueError,KeyError,OSError,TypeError) as error: result={'status':'failed','reason':str(error)}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result['status']=='passed' else 1


if __name__=='__main__': sys.exit(main())
