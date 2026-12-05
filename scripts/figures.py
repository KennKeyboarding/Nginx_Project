"""Create varied Markdown report figures from saved evidence, without running Nginx.

Requires Python >=3.10 and matplotlib==3.10.8. Input files remain unchanged.
Histograms give each of the four rounds equal weight and retain all observations.
"""
import argparse
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import median

import report_figures as base
import numpy as np
from matplotlib import pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter, MaxNLocator

GROUPS = base.GROUPS
LABELS = base.LABELS
COLORS = {'baseline':'#7B8790','A':'#377CA8','B':'#32978A','AB':'#C59A46'}
INK, GRAY, GRID = base.INK, base.GRAY, base.GRID


def save(fig, out, name, kind, data):
    result = base.save(fig, out/name, [])
    result.update(type=kind, data=data)
    result.pop('panels')
    return result


def clean(ax):
    ax.spines[['top','right']].set_visible(False)
    ax.grid(axis='y',color=GRID,linewidth=.8)
    ax.set_axisbelow(True)
    ax.tick_params(length=3)


def workload(out, prep):
    pages=prep['measured_pages']
    labels=[p['name'].replace(' 库','\n库') for p in pages]
    sizes=[p['local_bytes']/1024 for p in pages]
    weights=[p['weight'] for p in pages]
    fig, axes=plt.subplots(1,2,figsize=(11,4.5),gridspec_kw={'width_ratios':[1,1.25]})
    fig.subplots_adjust(left=.06,right=.98,top=.84,bottom=.25,wspace=.30)
    colors=[COLORS[g] for g in GROUPS]
    axes[0].pie(weights,colors=colors,startangle=90,counterclock=False,
                wedgeprops={'width':.42,'edgecolor':'white','linewidth':2},
                autopct='%1.0f%%',pctdistance=.79,textprops={'color':'white','fontsize':12,'weight':'bold'})
    axes[0].text(0,0,'人工设定\n访问比例',ha='center',va='center',fontsize=14,linespacing=1.6)
    axes[0].set_title('请求组合',loc='left',fontweight='bold',pad=22)
    axes[0].legend([p['name'] for p in pages],loc='upper center',bbox_to_anchor=(.5,-.08),ncol=2,frameon=False,fontsize=10)
    ax=axes[1]
    ax.bar(range(4),sizes,color=colors,width=.62)
    ax.set_xticks(range(4),labels,fontsize=11)
    ax.set_ylim(0,max(sizes)*1.20);ax.set_ylabel('原始文件大小（KiB）')
    ax.set_title('四篇 HTML 的体量',loc='left',fontweight='bold',pad=22)
    clean(ax)
    for i,s in enumerate(sizes):ax.text(i,s+max(sizes)*.025,f'{s:.1f}',ha='center',fontsize=11)
    return save(fig,out,'workload.png','donut_and_bar',{'pages':pages,'sizes_KiB':sizes,'weights':weights})


def bar_panel(ax,data,title,unit,digits):
    vals=[g['median'] for g in data['groups']]
    highs=[g['maximum'] for g in data['groups']]
    ax.bar(range(4),vals,width=.62,color=[COLORS[g] for g in GROUPS],alpha=.85)
    ax.set_xticks(range(4),[LABELS[g] for g in GROUPS])
    high=max(highs);ax.set_ylim(0,high*1.30)
    ax.set_ylabel(unit,fontsize=11)
    ax.set_title(title,loc='left',fontweight='bold',fontsize=13.5,pad=22)
    clean(ax)
    for i,g in enumerate(data['groups']):
        ax.vlines(i,g['minimum'],g['maximum'],color=INK,linewidth=1.2)
        ax.hlines([g['minimum'],g['maximum']],i-.08,i+.08,color=INK,linewidth=1.2)
        ax.scatter([i+x for x in (-.12,-.04,.04,.12)],g['values'],s=22,
                   facecolor='white',edgecolor=INK,linewidth=.8,zorder=4)
        ax.text(i,g['maximum']+high*.045,f'{g["median"]:,.{digits}f}',ha='center',fontsize=10.5)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v,_:f'{v:,.0f}' if high>20 else f'{v:g}'))


def performance(out,load,panels):
    cols=2 if load=='html' else 3
    fig,axes=plt.subplots(1,cols,figsize=(11,4.5))
    fig.subplots_adjust(left=.11,right=.985,top=.80,bottom=.25,wspace=.37 if cols==2 else .47)
    titles=['HTML 成功吞吐 ↑','HTTP P95 响应时间 ↓'] if load=='html' else ['ZIP 有效吞吐 ↑','单次完整下载耗时 ↓','单位 worker CPU ↓']
    units=['请求/秒','毫秒'] if load=='html' else ['MiB/s','毫秒','CPU 秒/GiB']
    digits=[0,3] if load=='html' else [0,2,4]
    for ax,data,title,unit,dig in zip(axes,panels,titles,units,digits):bar_panel(ax,data,title,unit,dig)
    fig.text(.5,.07,'柱高与数字：四轮中位数    空心点：每轮观察    竖线：最小至最大值',ha='center',fontsize=11,color=GRAY)
    return save(fig,out,load+'_performance.png','bar_with_rounds',{'panels':panels})


def latencies(run,rows,inputs):
    result={}
    for g in ('baseline','A'):
        result[g]=[]
        for row in sorted((r for r in rows if r['workload']=='html' and r['group']==g),key=lambda r:int(r['round'])):
            name=row['directory']+'/html.samples.csv.gz'
            inputs[name]=base.sha(run/name)
            with gzip.open(run/name,'rt',newline='') as f:
                reader=csv.DictReader(f)
                def values():
                    for r in reader:
                        assert r['ok']=='1' and r['http_status']=='200' and r['curl_code']=='0'
                        yield int(r['elapsed_ns'])
                ns=np.fromiter(values(),dtype=np.int64)
            assert len(ns)==int(row['ok']) and np.min(ns)>0
            ordered=np.sort(ns)
            p95=float(ordered[math.ceil(.95*len(ns))-1])/1e6
            assert math.isclose(p95,float(row['p95_ms']),rel_tol=1e-12,abs_tol=1e-12)
            result[g].append((int(row['round']),ns/1e6,p95))
    return result


def histogram(out,raw):
    low=min(float(np.min(x)) for rs in raw.values() for _,x,_ in rs)
    high=max(float(np.max(x)) for rs in raw.values() for _,x,_ in rs)
    # All positive samples, including tail outliers, fit within common log-width bins.
    edges=np.geomspace(10**math.floor(math.log10(low)),10**math.ceil(math.log10(high)),51)
    fig,ax=plt.subplots(figsize=(11,4.8))
    fig.subplots_adjust(left=.08,right=.98,top=.82,bottom=.26)
    ax.set_xscale('log');ax.set_xlim(edges[0],edges[-1])
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v,_:f'{v:g}'))
    ax.set_xlabel('一次 HTTP 请求完成时间（毫秒，对数刻度）',labelpad=12)
    ax.set_ylabel('每个区间的请求比例（%）')
    ax.set_title('网页请求延迟分布',loc='left',fontweight='bold',pad=20)
    clean(ax)
    output={'bin_edges_ms':edges.tolist(),'binning':'50 common logarithmic-width bins; full positive observed range retained',
            'aggregation':'normalize counts within each round, then arithmetic mean of four round proportions',
            'observed_minimum_ms':low,'observed_maximum_ms':high,'groups':[]}
    for g in ('baseline','A'):
        proportions=[];rounds=[]
        for rd,arr,p95 in raw[g]:
            counts=np.histogram(arr,bins=edges)[0]
            assert int(counts.sum())==len(arr)
            pct=counts/len(arr)*100
            proportions.append(pct)
            rounds.append({'round':rd,'n':len(arr),'counts':counts.tolist(),'percent':pct.tolist(),
                           'minimum_ms':float(np.min(arr)),'maximum_ms':float(np.max(arr)),'p95_ms':p95})
        avg=np.mean(proportions,axis=0)
        ax.stairs(avg,edges,fill=True,color=COLORS[g],alpha=.45,label=LABELS[g],linewidth=1.3)
        ax.stairs(avg,edges,color=COLORS[g],linewidth=1.5)
        output['groups'].append({'group':g,'rounds':rounds,'mean_percent':avg.tolist(),'total_requests':sum(r['n'] for r in rounds)})
    ax.legend(frameon=False,loc='upper right',ncol=2)
    ax.set_ylim(0,ax.get_ylim()[1]*1.1)
    fig.text(.5,.07,'各轮先按自身请求数归一化，再对四轮等权平均；保留全部延迟样本',ha='center',fontsize=11,color=GRAY)
    return save(fig,out,'html_latency_histogram.png','latency_histogram',output)


def round_lines(out,rows):
    fig,axes=plt.subplots(1,3,figsize=(11,4.5))
    fig.subplots_adjust(left=.075,right=.985,top=.78,bottom=.22,wspace=.45)
    panels=[]
    for ax,load,groups,title,unit in zip(axes,['html','html','zip'],[('baseline','B'),('A','AB'),GROUPS],
        ['HTML 动态压缩','HTML 预压缩','ZIP 完整下载'],['请求/秒','请求/秒','MiB/s']):
        panel={'workload':load,'groups':[]}
        for g in groups:
            rs=sorted((r for r in rows if r['workload']==load and r['group']==g),key=lambda r:int(r['round']))
            vals=[float(r['throughput']) for r in rs]
            panel['groups'].append({'group':g,'rounds':[1,2,3,4],'values':vals})
            ax.plot([1,2,3,4],vals,'o-',color=COLORS[g],label=LABELS[g],linewidth=1.7,markersize=5)
        clean(ax)
        ax.set_xticks([1,2,3,4]);ax.set_xlabel('轮次');ax.set_ylabel(unit,fontsize=11)
        ax.set_title(title,loc='left',fontweight='bold',fontsize=13,pad=17)
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4));ax.tick_params(labelsize=10)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v,_:f'{v:,.0f}'))
        panels.append(panel)
    fig.legend(handles=[Line2D([],[],color=COLORS[g],marker='o',label=LABELS[g]) for g in GROUPS],loc='upper center',bbox_to_anchor=(.53,1),ncol=4,frameon=False,fontsize=11)
    fig.text(.5,.055,'各面板使用独立纵轴；连线仅辅助观察四个重复轮次的变化',ha='center',fontsize=11,color=GRAY)
    return save(fig,out,'rounds.png','round_line_charts',{'panels':panels})


def combinations(out,rows,pairs):
    fig,axes=plt.subplots(1,2,figsize=(11,4.3))
    fig.subplots_adjust(left=.10,right=.98,top=.80,bottom=.23,wspace=.30)
    panels=[]
    for ax,load,reference,title in zip(axes,['html','zip'],['A','B'],['HTML：A+B 相对 A','ZIP：A+B 相对 B']):
        index={(int(r['round']),r['group']):float(r['throughput']) for r in rows if r['workload']==load}
        values=[100*(index[i,'AB']/index[i,reference]-1) for i in range(1,5)]
        saved=pairs[load,reference,'AB','throughput']
        assert np.allclose(values,json.loads(saved['by_round_pct']),rtol=1e-12,atol=1e-12)
        panel={'workload':load,'from':reference,'to':'AB','rounds':[1,2,3,4],'values':values,
               'median_change_pct':median(values),'ratio_of_group_medians_pct':float(saved['ratio_of_group_medians_pct'])}
        panels.append(panel)
        clean(ax);ax.axhline(0,color=GRAY,linestyle='--',linewidth=1)
        ax.bar([1,2,3,4],values,color=[COLORS['B'] if v>=0 else COLORS['baseline'] for v in values],width=.60)
        ax.set_xticks([1,2,3,4],['第1轮','第2轮','第3轮','第4轮'])
        ax.set_ylim(-23,45);ax.set_yticks([-20,0,20,40],['-20%','0','+20%','+40%'])
        ax.set_title(title,loc='left',fontweight='bold',pad=20)
        for i,v in enumerate(values,1):ax.text(i,v+(1.6 if v>=0 else -1.8),f'{v:+.1f}%',ha='center',va='bottom' if v>=0 else 'top',fontsize=11)
    axes[0].set_ylabel('同轮吞吐变化')
    fig.text(.5,.055,'正值：组合配置吞吐更高    负值：单项配置吞吐更高',ha='center',fontsize=11,color=GRAY)
    return save(fig,out,'combination.png','diverging_bars',{'panels':panels})


def windows(out,rows,meta):
    matrix=[]
    for g in GROUPS:
        matrix.append([float(next(r for r in rows if r['group']==g and r['workload']==load and int(r['round'])==rd)['wall_s'])
                       for load in ('html','zip') for rd in range(1,5)])
    lo,hi=meta['acceptance']['min_wall_s'],meta['acceptance']['max_wall_s']
    fig,ax=plt.subplots(figsize=(11,3.6))
    fig.subplots_adjust(left=.08,right=.94,top=.76,bottom=.24)
    im=ax.imshow(matrix,cmap='YlGnBu',vmin=lo,vmax=hi,aspect='auto')
    ax.set_yticks(range(4),[LABELS[g] for g in GROUPS]);ax.tick_params(length=0,pad=8)
    ax.set_xticks(range(8),['第1轮','第2轮','第3轮','第4轮']*2,fontsize=11)
    ax.text(1.5,-.9,'HTML 查阅',ha='center',fontsize=13,fontweight='bold')
    ax.text(5.5,-.9,'ZIP 下载',ha='center',fontsize=13,fontweight='bold')
    ax.axvline(3.5,color='white',linewidth=4)
    for i,line in enumerate(matrix):
        for j,val in enumerate(line):ax.text(j,i,f'{val:.2f}',ha='center',va='center',color='white' if val>19 else INK,fontsize=11)
    for sp in ax.spines.values():sp.set_visible(False)
    colorbar=fig.colorbar(im,ax=ax,pad=.035,fraction=.035,ticks=[lo,15,20,hi]);colorbar.set_label('秒',rotation=0,labelpad=15)
    fig.text(.5,.055,f'32 个正式测量窗口；预定有效范围 {lo:g}–{hi:g} 秒',ha='center',fontsize=11,color=GRAY)
    return save(fig,out,'measurement_windows.png','duration_heatmap',{'groups':list(GROUPS),'columns':[[l,r] for l in ('html','zip') for r in range(1,5)],'wall_seconds':matrix,'acceptance_seconds':[lo,hi]})


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--font',default='Hiragino Sans GB')
    args=parser.parse_args();run=args.run.resolve();out=args.out.resolve()
    if out==run or run in out.parents:parser.error('Output must be outside the preserved run directory')
    out.mkdir(parents=True,exist_ok=True);base.configure_font(args.font)
    rows=base.csv_rows(run/'rounds.csv')
    assert len(rows)==32 and all(r['status']=='valid' and r['errors']=='0' and r['new_connections']=='0' for r in rows)
    summary={(r['workload'],r['group'],r['metric']):r for r in base.csv_rows(run/'summary.csv')}
    pairs={(r['workload'],r['from'],r['to'],r['metric']):r for r in base.csv_rows(run/'paired.csv')}
    prep=json.loads((run/'preparation.json').read_text());meta=json.loads((run/'metadata.json').read_text())
    inputs={name:base.sha(run/name) for name in ('rounds.csv','summary.csv','paired.csv','metadata.json','preparation.json')}
    data=lambda l,m,u:base.panel_data(rows,summary,l,m,u)
    figures={}
    diagram=base.processing_paths(out)
    diagram.update(type='mechanism_diagram',data={'quantitative':False});diagram.pop('panels')
    figures['processing_paths.png']=diagram
    figures['workload.png']=workload(out,prep)
    figures['measurement_windows.png']=windows(out,rows,meta)
    figures['html_performance.png']=performance(out,'html',[data('html','throughput','req/s'),data('html','p95_ms','ms')])
    figures['zip_performance.png']=performance(out,'zip',[data('zip','throughput','MiB/s'),data('zip','median_ms','ms'),data('zip','cpu_cost','s/GiB')])
    cpu=base.cpu_breakdown(out,[data(l,m,u) for l,m,u in [('html','cpu_user_cost','ms/1000 requests'),('html','cpu_sys_cost','ms/1000 requests'),('zip','cpu_user_cost','s/GiB'),('zip','cpu_sys_cost','s/GiB')]])
    cpu.update(type='cpu_component_intervals',data={'panels':cpu.pop('panels')})
    figures['cpu_breakdown.png']=cpu
    figures['rounds.png']=round_lines(out,rows)
    figures['combination.png']=combinations(out,rows,pairs)
    print('Reading 8 saved latency files for the HTML histogram...',flush=True)
    figures['html_latency_histogram.png']=histogram(out,latencies(run,rows,inputs))
    manifest={'schema_version':2,'run_name':run.name,'generator':'scripts/figures.py',
              'generator_sha256':base.sha(Path(__file__)),'helper_sha256':base.sha(Path(base.__file__)),
              'matplotlib_version':base.matplotlib.__version__,'font':args.font,
              'inputs_sha256':inputs,'figures':figures}
    (out/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'figures':list(figures),'output':str(out),'inputs_verified':len(inputs)},ensure_ascii=False))


if __name__=='__main__':main()
