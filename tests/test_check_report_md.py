"""Check that report audit rejects missing evidence and misleading chart data."""
import copy
import csv
import gzip
import importlib.util
from pathlib import Path
from statistics import median
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_report_md', ROOT/'scripts/check_report_md.py')
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class MarkdownEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.figures = self.root/'figure'
        self.figures.mkdir()
        for name in ('one.png','two.png'):
            (self.figures/name).write_bytes(name.encode())

    def images(self, text):
        return checker.markdown_images(text,self.root/'报告.md',self.figures)

    def test_multiple_figures_with_numbered_captions_are_accepted(self):
        text = '![折线](figure/one.png)\n\n*图 1　四轮变化。*\n\n![直方图](figure/two.png)\n\n图 2　完整样本。\n'
        self.assertEqual([r['file'] for r in self.images(text)],['one.png','two.png'])

    def test_missing_caption_alt_or_file_and_path_escape_are_rejected(self):
        for text in (
            '![折线](figure/one.png)\n\n只有解释没有图注。',
            '![](figure/one.png)\n\n图 1　四轮变化。',
            '![折线](figure/missing.png)\n\n图 1　四轮变化。',
            '![折线](figure/../figure/one.png)\n\n图 1　四轮变化。',
            '![折线](/tmp/one.png)\n\n图 1　四轮变化。',
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.images(text)

    def test_local_provenance_is_rejected_but_external_reference_is_allowed(self):
        text='\n'.join(f'## {n} 短标题' for n in range(1,7))
        self.assertEqual(checker.validate_narrative(text+'\n[文档](https://example.com/raw/index.html)'),6)
        with self.assertRaisesRegex(ValueError,'local source/path'):
            checker.validate_narrative(text+'\n结果来自 runs/old/summary.csv。')
        with self.assertRaisesRegex(ValueError,'1 through 6'):
            checker.validate_narrative(text.replace('## 3 ','## 4 '))


class HistogramEvidenceTests(unittest.TestCase):
    def samples(self, elapsed, bad=False):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path=Path(directory.name)/'samples.csv.gz'
        with gzip.open(path,'wt',newline='',encoding='utf-8') as stream:
            writer=csv.DictWriter(stream,fieldnames=['elapsed_ns','ok','http_status','curl_code'])
            writer.writeheader()
            for n in elapsed:
                writer.writerow({'elapsed_ns':n,'ok':'0' if bad else '1','http_status':'200','curl_code':'0'})
        return path

    def test_bin_boundaries_and_nearest_rank_keep_the_maximum(self):
        path=self.samples([100_000,200_000,200_000,1_000_000])
        data=checker.histogram_from_samples(path,[0.1,0.2,1.0])
        self.assertEqual(data['counts'],[1,3])
        self.assertEqual(data['percent'],[25.0,75.0])
        self.assertEqual((data['n'],data['p95_ms'],data['maximum_ms']),(4,1.0,1.0))

    def test_truncated_tail_and_unsuccessful_samples_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'truncates'):
            checker.histogram_from_samples(self.samples([100_000,2_000_000]),[0.1,0.2,1.0])
        with self.assertRaisesRegex(ValueError,'unsuccessful'):
            checker.histogram_from_samples(self.samples([100_000],bad=True),[0.1,1.0])


class PlotEvidenceTests(unittest.TestCase):
    class Saved:
        def values(self,load,group,metric):
            return {'baseline':[100,200,300,400],'A':[200,100,600,200],
                    'B':[110,210,310,410],'AB':[220,110,620,220]}[group]
        def value(self,load,group,metric,stat='median'):
            return {'median':median,'minimum':min,'maximum':max}[stat](self.values(load,group,metric))
        def pair(self,load,before,after,metric='throughput'):
            return [100*(b/a-1) for a,b in zip(self.values(load,before,metric),self.values(load,after,metric))]
        def change(self,load,before,after,metric='throughput'):
            return 100*(self.value(load,after,metric)/self.value(load,before,metric)-1)

    def test_missing_groups_and_changed_plotted_values_are_rejected(self):
        saved=self.Saved()
        panel={'workload':'html','groups':[{'group':g,'values':saved.values('html',g,'throughput')} for g in checker.LABELS]}
        manifest={'figures':{'rounds.png':{'data':{'panels':[panel]}}}}
        self.assertEqual(checker.check_figures(manifest,saved),(16,0))
        missing=copy.deepcopy(manifest)
        missing['figures']['rounds.png']['data']['panels'][0]['groups'].pop()
        with self.assertRaisesRegex(ValueError,'omit a comparison group'):
            checker.check_figures(missing,saved)
        changed=copy.deepcopy(manifest)
        changed['figures']['rounds.png']['data']['panels'][0]['groups'][0]['values'][0]+=1
        with self.assertRaisesRegex(ValueError,'plot round'):
            checker.check_figures(changed,saved)

    def test_paired_direction_is_independently_recomputed(self):
        saved=self.Saved()
        panel={'workload':'html','from':'baseline','to':'A','rounds':[1,2,3,4],
               'values':[100,-50,100,-50],'median_change_pct':25,
               'ratio_of_group_medians_pct':-20}
        self.assertEqual(checker.check_panel(panel,saved),4)
        panel['values'][1]=50
        with self.assertRaisesRegex(ValueError,'paired plot'):
            checker.check_panel(panel,saved)


if __name__=='__main__':
    unittest.main()
