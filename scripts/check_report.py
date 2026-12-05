"""Check semantic report tables, prose claims and figures against saved evidence.

Uses the standard library. This checks the report against saved round summaries;
independent_audit.py separately reconstructs those summaries from raw samples.
"""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import posixpath
from statistics import median
import sys
import xml.etree.ElementTree as ET
import zipfile

PROJECT = Path(__file__).resolve().parent.parent
NS = {'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main',
      'wp':'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing',
      'a':'http://schemas.openxmlformats.org/drawingml/2006/main',
      'r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
W = '{'+NS['w']+'}'
LABELS = {'baseline':'基线','A':'A','B':'B','AB':'A+B'}
FIGURES = ('processing_paths.png','html_performance.png','zip_performance.png','cpu_breakdown.png','combination.png')
SOURCES = ('metadata.json','environment.json','preparation.json','summary.csv','rounds.csv','paired.csv','audit.json','calibration.json','verification.json')
HEADINGS = ('1 背景与目标','1.1 应用场景','1.2 研究问题','2 研究方案','2.1 资料依据','2.2 优化设计','2.3 对照设置',
            '3 实验方法','3.1 环境与负载','3.2 预实验与校准','3.3 测量与验证','4 结果分析','4.1 网页查阅',
            '4.2 离线下载','4.3 CPU分解','4.4 组合效果','5 讨论与反思','5.1 测量修正','5.2 发布代价',
            '5.3 适用范围','6 结论','附录 A 完整参数与结果','附录 B 统计口径与证据','参考资料')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def rows(path):
    with Path(path).open(encoding='utf-8',newline='') as stream:
        return list(csv.DictReader(stream))


def contents(element):
    return ''.join(node.text or '' if node.tag==W+'t' else '\n' if node.tag==W+'br' else '' for node in element.iter())


def close(actual, expected, name):
    require(math.isclose(float(actual),float(expected),rel_tol=1e-10,abs_tol=1e-10),f'{name}: {actual!r} != {expected!r}')


class DocumentEvidence:
    def __init__(self,path):
        with zipfile.ZipFile(path) as archive:
            self.xml=ET.fromstring(archive.read('word/document.xml'))
            targets={r.attrib['Id']:r.attrib['Target'] for r in ET.fromstring(archive.read('word/_rels/document.xml.rels'))}
            self.tables={}
            self.table_count=0
            for table in self.xml.findall('.//w:tbl',NS):
                self.table_count+=1
                identity=table.find('w:tblPr/w:tblCaption',NS)
                if identity is None:
                    continue
                key=identity.get(W+'val')
                require(key not in self.tables,f'duplicate table identity: {key}')
                self.tables[key]=[[contents(c) for c in tr.findall('w:tc',NS)] for tr in table.findall('w:tr',NS)]
            self.headings=[]
            self.paragraphs=[]
            for paragraph in self.xml.findall('w:body/w:p',NS):
                text=contents(paragraph)
                self.paragraphs.append(text)
                style=paragraph.find('w:pPr/w:pStyle',NS)
                if style is not None and style.get(W+'val','').startswith('Heading'):
                    self.headings.append(text)
            self.text='\n'.join(self.paragraphs)
            self.images=[]
            for drawing in self.xml.findall('.//w:drawing',NS):
                metadata=drawing.find('.//wp:docPr',NS)
                blip=drawing.find('.//a:blip',NS)
                require(metadata is not None and blip is not None,'unrecognized embedded drawing')
                relation=blip.get('{'+NS['r']+'}embed')
                require(relation in targets,'embedded image has no relationship')
                target=posixpath.normpath(posixpath.join('word',targets[relation]))
                require(target.startswith('word/'),'image relationship outside Word package')
                self.images.append({'caption':metadata.get('descr',''),'sha256':hashlib.sha256(archive.read(target)).hexdigest()})

    def check_table(self,key,headings,records):
        require(key in self.tables,f'missing semantic table: {key}')
        expected=[list(headings),*[list(r) for r in records]]
        require(self.tables[key]==expected,f'table {key} disagrees with saved data: {self.tables[key]!r} != {expected!r}')
        return sum(len(r) for r in records)


def validate_report(run,docx,assets):
    run,docx,assets=Path(run),Path(docx),Path(assets)
    evidence=DocumentEvidence(docx)
    facts=read(assets/'report-facts.json')
    require(facts.get('schema')==2,'report facts must use schema 2')
    require(facts['report_sha256']==digest(docx),'report hash disagrees with facts')
    require(set(SOURCES).issubset(facts['sources_sha256']),'missing report source hashes')
    for name,expected in facts['sources_sha256'].items():
        require(digest(run/name)==expected,f'report source hash differs: {name}')
    for name,expected in facts.get('context_sources_sha256',{}).items():
        require(digest(run.parent.parent/name)==expected,f'historical source hash differs: {name}')
    require(digest(assets/'manifest.json')==facts['figure_manifest_sha256'],'figure manifest hash differs')
    manifest=read(assets/'manifest.json')
    for name,expected in manifest['inputs_sha256'].items():
        require(digest(run/name)==expected,f'figure input hash differs: {name}')
    require({'rounds.csv','summary.csv','paired.csv'}.issubset(manifest['inputs_sha256']),'missing figure input hashes')
    meta,prep,audit=(read(run/name) for name in ('metadata.json','preparation.json','audit.json'))
    calibration,verification=read(run/'calibration.json'),read(run/'verification.json')
    rounds=rows(run/'rounds.csv')
    require(audit['status']=='valid' and meta['mode']=='formal','report requires a valid formal batch')
    require(meta['calibrated_requests_per_thread']==calibration['counts'],'fixed counts differ from calibration')
    grouped={}
    for row in rounds:
        key=row['workload'],row['group']
        grouped.setdefault(key,[]).append(row)
        for field in ('errors','warmup_errors','new_connections'):
            require(int(row[field])==0,f'{key} round {row["round"]}: {field} != 0')
        require(row['status']=='valid','invalid measurement in report data')
        count,size,wall=int(row['ok']),int(row['body_bytes_ok']),float(row['wall_s'])
        factor=1e6/count if row['workload']=='html' else 2**30/size
        close(row['throughput'],count/wall if row['workload']=='html' else size/2**20/wall,'round throughput')
        user,system=float(row['server_user_s']),float(row['server_sys_s'])
        for metric,expected in [('cpu_cost',(user+system)*factor),('cpu_user_cost',user*factor),('cpu_sys_cost',system*factor)]:
            close(row[metric],expected,'round '+metric)
    for load in ('html','zip'):
        total=sum(int(r['ok']) for r in rounds if r['workload']==load)
        require(total==audit['totals'][load]['requests']==facts['requests'][load],f'{load} totals disagree')
        require(audit['totals'][load]['errors']==audit['totals'][load]['new_connections']==0,f'{load} audit errors or reconnections')
        for group in LABELS:
            require(sorted(int(r['round']) for r in grouped[load,group])==[1,2,3,4],f'{load} {group}: four unique rounds required')

    def values(load,group,metric):
        return [float(r[metric]) for r in sorted(grouped[load,group],key=lambda r:int(r['round']))]

    def value(load,group,metric,statistic='median'):
        return {'median':median,'minimum':min,'maximum':max}[statistic](values(load,group,metric))

    def fmt(load,group,metric,digits,statistic='median'):
        return f'{value(load,group,metric,statistic):,.{digits}f}'

    def span(load,group,metric,digits):
        return f'{fmt(load,group,metric,digits)}\n({fmt(load,group,metric,digits,"minimum")}–{fmt(load,group,metric,digits,"maximum")})'

    def change(load,before,after,metric='throughput'):
        return 100*(value(load,after,metric)/value(load,before,metric)-1)

    def pair_values(load,before,after):
        return [100*(b/a-1) for a,b in zip(values(load,before,'throughput'),values(load,after,'throughput'))]

    summary_checks=0
    for row in rows(run/'summary.csv'):
        if row['metric'] in rounds[0]:
            for stat in ('median','minimum','maximum'):
                close(row[stat],value(row['workload'],row['group'],row['metric'],stat),'saved summary '+str((row['workload'],row['group'],row['metric'],stat)))
                summary_checks+=1
    pair_rows={(r['workload'],r['from'],r['to']):r for r in rows(run/'paired.csv') if r['metric']=='throughput'}
    for (load,before,after),row in pair_rows.items():
        actual=json.loads(row['by_round_pct']); expected=pair_values(load,before,after)
        require(len(actual)==len(expected),'paired sample length')
        for a,b in zip(actual,expected): close(a,b,'paired round')
        for key,v in [('ratio_of_group_medians_pct',change(load,before,after)),('median_change_pct',median(expected)),('min_change_pct',min(expected)),('max_change_pct',max(expected))]:
            close(row[key],v,'paired '+key)

    cells=evidence.check_table('design',('组别','网页压缩','文件发送','主要用途'),[
        ('基线','动态 gzip','sendfile off','提供参考条件'),('A','发布时预压缩','sendfile off','与基线比较预压缩作用'),
        ('B','动态 gzip','sendfile on','与基线比较发送路径'),('A+B','发布时预压缩','sendfile on','检验组合及另一因素下的作用')])
    cells+=evidence.check_table('workload',('页面','请求路径','原始字节','比例'),[
        (r['name'],r['uri'],f"{r['local_bytes']:,}",f"{100*r['weight']/sum(x['weight'] for x in prep['measured_pages']):.0f}%") for r in prep['measured_pages']])
    for load,label,latency,digits in [('html','P95 ms','p95_ms',3),('zip','单次耗时 ms','median_ms',2)]:
        unit,cpu=('req/s','ms/千请求') if load=='html' else ('MiB/s','s/GiB')
        cpu_digits=1 if load=='html' else 4
        cells+=evidence.check_table(load+'_main',('组别','吞吐 '+unit,label,'CPU '+cpu),[
            (LABELS[g],fmt(load,g,'throughput',0),fmt(load,g,latency,digits),fmt(load,g,'cpu_cost',cpu_digits)) for g in LABELS])
        full_head=('组别','成功吞吐 req/s','HTTP P95 ms','CPU ms/千请求') if load=='html' else ('组别','有效吞吐 MiB/s','单次中位耗时 ms','CPU s/GiB')
        cells+=evidence.check_table(load+'_full',full_head,[
            (LABELS[g],span(load,g,'throughput',0),span(load,g,latency,digits),span(load,g,'cpu_cost',cpu_digits)) for g in LABELS])
    counts=meta['calibrated_requests_per_thread']; concurrency=meta['plan']['concurrency']
    cells+=evidence.check_table('calibration',('组别','HTML 次数','HTML 秒','ZIP 次数','ZIP 秒'),[
        (LABELS[g],f"{counts[g]['html']*concurrency:,}",f"{fmt('html',g,'wall_s',2,'minimum')}–{fmt('html',g,'wall_s',2,'maximum')}",
         f"{counts[g]['zip']*concurrency:,}",f"{fmt('zip',g,'wall_s',2,'minimum')}–{fmt('zip',g,'wall_s',2,'maximum')}") for g in LABELS])
    comparisons=[('html','baseline','A'),('html','B','AB'),('html','baseline','B'),('html','A','AB'),('zip','baseline','B'),('zip','A','AB'),('zip','baseline','A'),('zip','B','AB')]
    cells+=evidence.check_table('paired',('负载与对照','组中位数之比\n变化','同轮变化\n中位数','同轮变化范围'),[
        (f'{load.upper()} {LABELS[a]}→{LABELS[b]}',f'{change(load,a,b):+.1f}%',f'{median(pair_values(load,a,b)):+.1f}%',
         f'{min(pair_values(load,a,b)):+.1f}% 至 {max(pair_values(load,a,b)):+.1f}%') for load,a,b in comparisons])
    require([h for h in evidence.headings if h in HEADINGS]==list(HEADINGS),'required styled headings absent, duplicated or out of order')
    require('2026 年 12 月 4 日复核版' not in evidence.text and '长窗口复核版' not in evidence.text,'obsolete version label remains')
    window=[min(float(r['wall_s']) for r in rounds),max(float(r['wall_s']) for r in rounds)]
    require(window==facts['window_s'],'report window facts disagree')
    html_ratio=value('html','A','throughput')/value('html','baseline','throughput')
    close(facts['html_baseline_A_throughput_ratio'],html_ratio,'HTML headline facts')
    close(facts['zip_baseline_B_throughput_change_pct'],change('zip','baseline','B'),'ZIP headline facts')
    close(facts['zip_baseline_B_cpu_change_pct'],change('zip','baseline','B','cpu_cost'),'ZIP CPU facts')
    require(facts['verification_checks']==audit['correctness']['checks'],'correctness check count')
    gz=lambda group:{r['uri']:r['received_bytes'] for r in verification[group] if r['uri'].startswith('/docs/') and r['accept_encoding']=='gzip'}
    dynamic,static=gz('baseline'),gz('A')
    body_delta=max(abs(dynamic[k]-static[k]) for k in dynamic)
    require(facts['maximum_gzip_body_difference_bytes']==body_delta,'gzip body difference')
    claims={
        'window':f'{window[0]:.2f}–{window[1]:.2f} 秒',
        'html_ratio':f'基线的 {html_ratio:.1f} 倍',
        'zip_gain':f"有效吞吐增加 {change('zip','baseline','B'):.1f}%",
        'zip_cpu':f"单位数据 worker CPU 减少 {abs(change('zip','baseline','B','cpu_cost')):.1f}%",
        'html_count':f"HTML {facts['requests']['html']:,} 次",'zip_count':f"ZIP {facts['requests']['zip']:,} 次",
        'correctness':f"检查共 {audit['correctness']['checks']} 项",
        'html_B_AB':f"B 到 A+B 的吞吐为原来的 {value('html','AB','throughput')/value('html','B','throughput'):.1f} 倍",
        'html_p95':f"P95 从 {fmt('html','baseline','p95_ms',3)} 降至 {fmt('html','A','p95_ms',3)} ms",
        'html_cpu_user':f"HTML 基线用户态为 {value('html','baseline','cpu_user_cost'):.2f} ms/千请求，A 为 {value('html','A','cpu_user_cost'):.2f}",
        'html_cpu_system':f"系统态分别为 {value('html','baseline','cpu_sys_cost'):.2f} 和 {value('html','A','cpu_sys_cost'):.2f}",
        'zip_cpu_baseline':f"ZIP 基线的用户态和系统态分别为 {value('zip','baseline','cpu_user_cost'):.5f}、{value('zip','baseline','cpu_sys_cost'):.5f} s/GiB",
        'zip_cpu_B':f"B 为 {value('zip','B','cpu_user_cost'):.5f}、{value('zip','B','cpu_sys_cost'):.5f} s/GiB",
        'body_difference':f'正文长度最多相差 {body_delta} B',
        'html_AB_medians':f"组中位数之比为 {change('html','A','AB'):+.1f}%",
        'html_AB_paired':f"同轮变化中位数为 {median(pair_values('html','A','AB')):+.1f}%",
        'publish_time':f"为 {prep['html_count']} 个 HTML 生成预压缩副本耗时 {prep['wall_seconds']:.3f} 秒",
        'publish_storage':f"逻辑文件大小 {prep['gzip_added_bytes']/2**20:.2f} MiB",
        'publish_allocated':f"文件系统分配量为 {prep['gzip_allocated_bytes']/2**20:.2f} MiB",
        'zip_sha256':prep['python_docs']['sha256'],
    }
    # Historical observations are checked from preserved source batches, too.
    context=facts.get('context_sources_sha256',{})
    old_summary=f'runs/{Path(facts["old_run"]).name}/summary.csv'
    pilot_source='runs/20261119-015658-pilot-3w3x0aa_/rounds.csv'
    first_source='runs/diagnostics/20261119-015030-pilot-jc1dvrmf/rounds.csv'
    require({old_summary,pilot_source,first_source}.issubset(context),'missing historical evidence hashes')
    project=run.parent.parent
    initial=next(r for r in rows(project/first_source) if r['group']=='AB' and r['workload']=='zip')
    pilot={(r['group'],r['workload']):r for r in rows(project/pilot_source)}
    old_window=next(r for r in rows(project/old_summary) if r['workload']=='html' and r['group']=='A' and r['metric']=='wall_s')
    clock=read(run/'environment.json')['cpu_clock_check']
    zip_b_last=next(r for r in grouped['zip','B'] if int(r['round'])==4)
    claims.update({
        'initial_client_hash_cpu':f"最忙客户端线程达到单核 {float(initial['client_max_thread_pct']):.1f}%",
        'corrected_client_cpu':f"复测最忙线程降至 {float(pilot['AB','zip']['client_max_thread_pct']):.1f}%",
        'pilot_html_cpu':f"基线 HTML worker 约占单核 {float(pilot['baseline','html']['server_cpu_pct']):.1f}%",
        'pilot_zip_cpu':f"基线 ZIP 约占 {float(pilot['baseline','zip']['server_cpu_pct']):.1f}%",
        'initial_short_window':f"初轮 A 的 HTML 窗口只有 {float(old_window['minimum']):.3f}–{float(old_window['maximum']):.3f} 秒",
        'client_maxima':f"最忙客户端线程最高分别为单核 {max(float(r['client_max_thread_pct']) for r in rounds if r['workload']=='html'):.1f}% 和 {max(float(r['client_max_thread_pct']) for r in rounds if r['workload']=='zip'):.1f}%",
        'cpu_timebase':f"CPU 时间换算系数为 {clock['timebase_numerator']}/{clock['timebase_denominator']} 纳秒/刻度",
        'cpu_clock_check':f"交叉检查相差约 {abs(clock['converted_s']-clock['getrusage_s'])*1e6:.0f} 微秒",
        'zip_B_last_round':f"B 第四轮为 {float(zip_b_last['throughput']):,.0f} MiB/s，计时 {float(zip_b_last['wall_s']):.2f} 秒",
    })
    for name,expected in claims.items():
        require(expected in evidence.text,f'prose claim {name} absent or incorrect: {expected}')
    records=facts['figures']; by_name={r['file']:r for r in records}
    require(len(by_name)==len(records),'duplicate figure fact names')
    require(set(FIGURES).issubset(by_name),'required figures missing')
    positions=[]; plotted_values=0
    for name in FIGURES:
        record=by_name[name]; chart=manifest['figures'][name]
        require(digest(assets/name)==record['sha256']==chart['sha256'],f'figure asset hash differs: {name}')
        matches=[i for i,r in enumerate(evidence.images) if r['caption']==record['caption']]
        require(len(matches)==1,f'figure caption missing or duplicated: {name}')
        i=matches[0]; positions.append(i)
        require(evidence.images[i]['sha256']==record['sha256'],f'embedded figure differs: {name}')
        require(record['caption'] in evidence.paragraphs,f'visible figure caption missing: {name}')
        for panel in chart['panels']:
            load,metric=panel['workload'],panel['metric']
            if metric=='throughput_change_pct':
                expected=pair_values(load,panel['from'],panel['to'])
                require(panel['rounds']==[1,2,3,4],'plot repetition indices')
                close(panel['ratio_of_group_medians_pct'],change(load,panel['from'],panel['to']),'plot median ratio')
                close(panel['median'],median(expected),'plot paired median')
                require(len(panel['values'])==len(expected),'plot paired values length')
                for a,b in zip(panel['values'],expected): close(a,b,'plot paired value'); plotted_values+=1
            else:
                require({g['group'] for g in panel['groups']}==set(LABELS),'plot groups')
                for group in panel['groups']:
                    expected=values(load,group['group'],metric)
                    require(len(group['values'])==len(expected),'plot values length')
                    for a,b in zip(group['values'],expected): close(a,b,'plot round value'); plotted_values+=1
                    for stat in ('median','minimum','maximum'):
                        close(group[stat],value(load,group['group'],metric,stat),'plot '+stat)
    require(positions==sorted(positions),'required figures out of order')
    return {'status':'passed','report_sha256':digest(docx),'measurement_run':run.name,
            'table_cells_checked':cells,'semantic_tables_checked':['design','workload','html_main','zip_main','calibration','html_full','zip_full','paired'],
            'native_tables_found':evidence.table_count,'required_headings_checked':len(HEADINGS),'prose_claims_checked':list(claims),
            'summary_cells_recalculated':summary_checks,'paired_throughput_comparisons_recalculated':len(pair_rows),
            'figures_checked':list(FIGURES),'plot_values_recalculated':plotted_values,'embedded_figures_found':len(evidence.images),
            'report_facts_and_source_hashes_match':True,
            'scope':'Report compared with saved round summaries; independent_audit.py reconstructs those summaries from raw samples.'}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--docx',type=Path,required=True)
    parser.add_argument('--assets',type=Path,default=PROJECT/'report_assets')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        result=validate_report(args.run,args.docx,args.assets)
    except (ValueError,KeyError,OSError,ET.ParseError,zipfile.BadZipFile) as error:
        result={'status':'failed','reason':str(error)}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False))
    return 0 if result['status']=='passed' else 1


if __name__=='__main__':
    sys.exit(main())
