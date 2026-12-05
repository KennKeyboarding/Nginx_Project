"""Audit saved raw data independently; check supplied build artifacts separately.

The historical binary paths in preparation.json are provenance only. This tool
never opens them implicitly. Optional binary arguments compare an explicitly
supplied file with the recorded SHA-256; they do not execute the file.
"""
import argparse, csv, gzip, hashlib, json, math
from collections import Counter
from pathlib import Path
from statistics import median


def load(path):return json.loads(path.read_text(encoding='utf-8'))
def assert_ok(condition, why):
    if not condition:raise AssertionError(why)
def close(a,b,why):
    assert_ok(math.isclose(float(a),float(b),rel_tol=1e-10,abs_tol=1e-10),f'{why}: {a} != {b}')
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def check_binaries(executed_binaries, supplied_paths):
    """Missing files are explicitly unchecked; a supplied hash mismatch fails."""
    checks = {}
    for name, recorded in executed_binaries.items():
        supplied = supplied_paths.get(name)
        item = {'expected_sha256': recorded['sha256'],
                'recorded_path': recorded['path'],
                'supplied_path': str(supplied) if supplied is not None else None}
        if supplied is None:
            item.update(status='not_checked', reason='no_path_supplied')
        elif not Path(supplied).is_file():
            item.update(status='not_checked', reason='supplied_file_missing')
        else:
            try:
                actual = digest(Path(supplied))
            except OSError as error:
                item.update(status='not_checked', reason='supplied_file_unreadable', error=str(error))
            else:
                item['actual_sha256'] = actual
                item['status'] = 'passed' if actual == recorded['sha256'] else 'failed'
                if item['status'] == 'failed':
                    item['reason'] = 'sha256_mismatch'
        checks[name] = item
    statuses = {item['status'] for item in checks.values()}
    status = ('failed' if 'failed' in statuses else
              'passed' if statuses == {'passed'} else
              'partial' if 'passed' in statuses else 'not_checked')
    return {'status': status, 'files': checks,
            'scope': 'Explicit files only; recorded absolute paths are not accessed; no binary is executed.'}


def audit_saved_data(root):
    """Recompute saved samples/statistics without relying on installed binaries."""
    checks = []
    assert_ok(load(root/'status.json')['status']=='valid','Only audit completed successful runs')
    meta=load(root/'metadata.json');prep=load(root/'preparation.json');env=load(root/'environment.json')
    base=env['cpu_clock_check'];plan=meta['plan'];nthreads=plan['concurrency'];zb=prep['python_docs']['bytes']
    playlist=[p['uri'] for p in plan['pages'] for _ in range(p['weight'])]
    round_rows={}
    for entry in meta['measurements']:
        directory=root/entry['directory'];loadname=entry['workload'];count=entry['requests_per_thread']
        timings=load(directory/f'{loadname}.stdout.json')
        latencies=[];body=0;total=0;errors=0;conns=0;perthread=Counter();uris=Counter()
        checkrecords=load(root/'verify'/entry['group']/'checks.json')
        lengths={x['uri']:x['received_bytes'] for x in checkrecords if x['accept_encoding']=='gzip'}
        with gzip.open(directory/f'{loadname}.samples.csv.gz','rt',newline='') as f:
            for r in csv.DictReader(f):
                total+=1;t=int(r['thread']);seq=int(r['sequence']);perthread[t]+=1
                assert_ok(seq==perthread[t],f'{directory} duplicated or missing sequence')
                assert_ok(r['http_status']=='200' and r['curl_code']=='0' and r['ok']=='1',f'{directory} success status')
                if loadname=='html':
                    assert_ok(r['encoding']=='gzip',f'{directory} html coding')
                    assert_ok(r['uri']==playlist[((t-1)*3+seq-1)%len(playlist)],f'{directory} playlist')
                else:
                    assert_ok(r['encoding']=='identity' and r['payload_matches_reference']=='1',f'{directory} zip body')
                    assert_ok(int(r['body_bytes'])==zb,f'{directory} zip size')
                assert_ok(int(r['body_bytes'])==lengths[r['uri']],f'{directory} exact body size')
                body+=int(r['body_bytes']);conns+=int(r['new_connections']);uris[r['uri']]+=1
                latencies.append(int(r['elapsed_ns']))
        assert_ok(total==nthreads*count and perthread=={t:count for t in range(1,nthreads+1)},f'{directory} count')
        assert_ok(conns==0,f'{directory} reconnect')
        if loadname=='html':
            assert_ok(uris=={p['uri']:total*p['weight']//10 for p in plan['pages']},f'{directory} weights')
        assert_ok(all(t['warmup_errors']==0 for t in timings['threads']),f'{directory} warmup')
        for field in ['user','sys']:
            raw=timings[f'server_{field}_mach_ticks']
            assert_ok(abs(timings[f'server_{field}_ns']-int(raw*base['timebase_numerator']/base['timebase_denominator']))<=1,
                      f'{directory} mach ticks')
        latencies.sort();middle=total//2
        med=latencies[middle] if total%2 else (latencies[middle-1]+latencies[middle])/2
        p95=latencies[math.ceil(total*.95)-1]/1e6
        wall=timings['wall_ns']/1e9;user=timings['server_user_ns']/1e9;system=timings['server_sys_ns']/1e9
        maxthread=max(t['cpu_ns']/t['wall_ns']*100 for t in timings['threads'])
        scale=1e6/total if loadname=='html' else 1024**3/body
        metrics=dict(requests_per_thread=count, requests=total,ok=total,errors=errors,warmup_errors=0,new_connections=conns,
                     wall_s=wall,body_bytes_ok=body,throughput=(total if loadname=='html' else body/1024**2)/wall,
                     median_ms=med/1e6,p95_ms=p95,server_user_s=user,server_sys_s=system,
                     server_cpu_pct=100*(user+system)/wall,cpu_cost=(user+system)*scale,
                     cpu_user_cost=user*scale,cpu_sys_cost=system*scale,
                     client_cpu_pct=(timings['client_user_s']+timings['client_sys_s'])/wall*100,
                     client_max_thread_pct=maxthread)
        assert_ok(10<=wall<=25 and maxthread<85,'Acceptance window/client cpu')
        round_rows[(loadname,entry['group'],entry['round'])]=metrics
        checks.append(dict(round=entry['round'],group=entry['group'],workload=loadname,**metrics))
        print(f"checked {entry['round']} {entry['group']} {loadname}: {total}",flush=True)
    rounds=list(csv.DictReader((root/'rounds.csv').open()))
    assert_ok(len(rounds)==len(round_rows)==32,'32 measurements')
    for row in rounds:
        key=(row['workload'],row['group'],int(row['round']))
        for field,value in round_rows[key].items():close(row[field],value,f'rounds {key} {field}')
    summary=list(csv.DictReader((root/'summary.csv').open()))
    for row in summary:
        items=[v for k,v in round_rows.items() if k[:2]==(row['workload'],row['group'])]
        key=row['metric']; assert_ok(len(items)==int(row['rounds'])==4,'four independent rounds')
        if key=='total_errors':close(row['median'],sum(r['errors'] for r in items),'total errors');continue
        vals=[item[key] for item in items]
        for f,v in [('median',median(vals)),('minimum',min(vals)),('maximum',max(vals))]:close(row[f],v,f'summary {key} {f}')
    paired=list(csv.DictReader((root/'paired.csv').open()))
    for r in paired:
        old=[round_rows[(r['workload'],r['from'],c)][r['metric']] for c in range(1,5)]
        new=[round_rows[(r['workload'],r['to'],c)][r['metric']] for c in range(1,5)]
        change=[(b/a-1)*100 for a,b in zip(old,new)]
        for f,v in [('ratio_of_group_medians_pct',(median(new)/median(old)-1)*100),('median_change_pct',median(change)),
                    ('min_change_pct',min(change)),('max_change_pct',max(change))]:close(r[f],v,'paired '+f)
        for a,b in zip(json.loads(r['by_round_pct']),change):close(a,b,'paired each round')
    verification=load(root/'verification.json');vcount=0
    for group in ('baseline','A','B','AB'):
        items=load(root/'verify'/group/'checks.json');assert_ok(verification[group]==items,'aggregate verification matches')
        assert_ok(len(items)==11,'11 verification requests per group')
        for r in items:
            assert_ok(r['ok'] and r['http_status']==200,'verification successful')
            if 'decoded_sha256' in r:assert_ok(r['decoded_sha256']==r['expected_sha256'],'html checksum')
            if 'received_sha256' in r:assert_ok(r['received_sha256']==r['expected_sha256']==plan['python_docs']['sha256'],'zip checksum')
            if r['uri'].endswith('.html') and r['accept_encoding']=='gzip':
                assert_ok(r['headers']['content-encoding']=='gzip','gzip header')
                assert_ok((r['sendfile_log_lines']>0)==(group=='AB'),'HTML sendfile trace')
            if r['uri'].endswith('.zip'):assert_ok((r['sendfile_log_lines']>0)==(group in ['B','AB']),'zip sendfile trace')
            vcount+=1
    provenance=prep['build_provenance'];source_checked={}
    for rel,h in provenance['input_files_sha256'].items():
        assert_ok(digest(root/'source'/rel)==h,'source snapshot '+rel);source_checked[rel]=h
    assert_ok(load(root/'source/plan.json')==plan,'plan exact match to snapshot')
    assert_ok(provenance['requested_rebuild'] and provenance['nginx_rebuilt'] and provenance['client_rebuilt'],'clean rebuild recorded')
    for item in [prep['python_docs'],prep['nginx_source']]:
        assert_ok(digest(root.parents[1]/'data'/item['file'])==item['sha256'],'archive sha256')
    report={'status':'passed','scope':'Independent formulas and raw sample parsing, no project statistics imports',
            'run':str(root),'saved_data_status':'passed','totals':{load:{'requests':sum(v['requests'] for k,v in round_rows.items() if k[0]==load),
            'errors':0,'new_connections':0} for load in ['html','zip']},'correctness_checks':vcount,
            'source_snapshots_verified':len(source_checked),'source_sha256':source_checked,
            'metrics_checked':{'round_rows':len(rounds),'summary_rows':len(summary),'paired_rows':len(paired)},
            'measurements':checks,'summary':summary,'paired':paired}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path, help='保存的正式批次目录')
    parser.add_argument('--out', type=Path, required=True, help='写入审计结果 JSON')
    parser.add_argument('--nginx-binary', type=Path, help='可选：核对指定 Nginx 文件的 SHA-256')
    parser.add_argument('--client-binary', type=Path, help='可选：核对指定客户端文件的 SHA-256')
    args = parser.parse_args(argv)
    root = args.run.resolve()
    report = audit_saved_data(root)
    provenance = load(root / 'preparation.json')['build_provenance']
    report['binary_checks'] = check_binaries(provenance['executed_binaries'],
        {'nginx': args.nginx_binary, 'client': args.client_binary})
    # The data audit remains separately visible even if a selected artifact fails.
    if report['binary_checks']['status'] == 'failed':
        report['status'] = 'failed'
    report['status_scope'] = ('Saved-data audit, plus hash checks of any explicitly supplied artifacts. '
        'not_checked means artifact identity was not verified, not a data-audit failure.')
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items()
                     if k not in ['measurements', 'summary', 'paired', 'source_sha256']},
                     ensure_ascii=False, indent=2))
    return 1 if report['status'] == 'failed' else 0


if __name__ == '__main__':
    raise SystemExit(main())
