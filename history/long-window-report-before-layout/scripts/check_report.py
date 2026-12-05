"""Compare the current report's numeric tables and embedded chart with saved results."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import zipfile

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--run',type=Path,required=True)
p.add_argument('--docx',type=Path,required=True)
p.add_argument('--out',type=Path,required=True)
a=p.parse_args()
read=lambda n:json.loads((a.run/n).read_text(encoding='utf-8'))
def rows(n):
    with (a.run/n).open(encoding='utf-8',newline='') as f:return list(csv.DictReader(f))
s={(r['workload'],r['group'],r['metric']):r for r in rows('summary.csv')}
pairs={(r['workload'],r['from'],r['to'],r['metric']):r for r in rows('paired.csv')}
meta=read('metadata.json');prep=read('preparation.json');audit=read('audit.json')
assert audit['status']=='valid'
w='{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
def contents(c):
    return ''.join(e.text or '' if e.tag==w+'t' else '\n' if e.tag==w+'br' else '' for e in c.iter())
with zipfile.ZipFile(a.docx) as z:
    doc=ET.fromstring(z.read('word/document.xml'))
    tables=[[[contents(c) for c in tr.findall(w+'tc')] for tr in tbl.findall(w+'tr')] for tbl in doc.iter(w+'tbl')]
    images=[n for n in z.namelist() if n.startswith('word/media/')]
    assert len(images)==1 and z.read(images[0])==(a.run/'cpu_breakdown.png').read_bytes()
assert len(tables)==7
labels={'baseline':'基线','A':'A','B':'B','AB':'A+B'}
checked=0
def rowcheck(table,index,expected):
    global checked
    assert tables[table][index]==list(expected),(table,index,tables[table][index],expected)
    checked+=len(expected)
def fmt(load,g,m,d,col='median'):
    return format(float(s[load,g,m][col]),f',.{d}f')
def span(load,g,m,d):
    return f"{fmt(load,g,m,d)}\n({fmt(load,g,m,d,'minimum')}–{fmt(load,g,m,d,'maximum')})"
for i,page in enumerate(prep['measured_pages'],1):
    rowcheck(0,i,(page['name'],page['uri'],f"{page['local_bytes']:,}",f"{page['weight']*10}%"))
for i,g in enumerate(labels,1):
    c=meta['calibrated_requests_per_thread'][g]
    rowcheck(3,i,(labels[g],f"{c['html']*meta['plan']['concurrency']:,}",f"{fmt('html',g,'wall_s',2,'minimum')}–{fmt('html',g,'wall_s',2,'maximum')}",f"{c['zip']*meta['plan']['concurrency']:,}",f"{fmt('zip',g,'wall_s',2,'minimum')}–{fmt('zip',g,'wall_s',2,'maximum')}"))
    rowcheck(4,i,(labels[g],span('html',g,'throughput',0),span('html',g,'p95_ms',3),span('html',g,'cpu_cost',1),'0'))
    rowcheck(5,i,(labels[g],span('zip',g,'throughput',0),span('zip',g,'median_ms',2),span('zip',g,'cpu_cost',4),'0'))
comparisons=[('html','baseline','A'),('html','B','AB'),('html','baseline','B'),('html','A','AB'),('zip','baseline','B'),('zip','A','AB'),('zip','baseline','A'),('zip','B','AB')]
for i,(load,old,new) in enumerate(comparisons,1):
    r=pairs[load,old,new,'throughput']
    rowcheck(6,i,(f'{load.upper()} {labels[old]}→{labels[new]}',f"{float(r['ratio_of_group_medians_pct']):+.1f}%",f"{float(r['median_change_pct']):+.1f}%",f"{float(r['min_change_pct']):+.1f}% 至 {float(r['max_change_pct']):+.1f}%"))
text=''.join(e.text or '' for e in doc.iter(w+'t'))
for load in ('html','zip'):assert f"{audit['totals'][load]['requests']:,}" in text
facts=read('report-facts.json')
assert facts['report_sha256']==hashlib.sha256(a.docx.read_bytes()).hexdigest()
for n,h in facts['sources_sha256'].items():assert hashlib.sha256((a.run/n).read_bytes()).hexdigest()==h
result={'status':'passed','report_sha256':facts['report_sha256'],'numeric_table_cells_checked':checked,'native_tables':7,'embedded_chart_matches_raw_result':True,'report_facts_and_source_hashes_match':True}
a.out.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
print(json.dumps(result,ensure_ascii=False))
