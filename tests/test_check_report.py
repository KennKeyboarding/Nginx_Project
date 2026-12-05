"""Report audit regressions: semantic identity survives layout changes."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_report', ROOT/'scripts/check_report.py')
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class SemanticReportTests(unittest.TestCase):
    def document(self, tables):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        target = Path(directory.name)/'fixture.docx'
        w = checker.W
        document = ET.Element(w+'document')
        body = ET.SubElement(document,w+'body')
        for key, rows in tables:
            table = ET.SubElement(body,w+'tbl')
            props = ET.SubElement(table,w+'tblPr')
            if key is not None:
                ET.SubElement(props,w+'tblCaption',{w+'val':key})
            for row in rows:
                tr = ET.SubElement(table,w+'tr')
                for content in row:
                    cell = ET.SubElement(tr,w+'tc')
                    p = ET.SubElement(cell,w+'p')
                    r = ET.SubElement(p,w+'r')
                    ET.SubElement(r,w+'t').text = content
        with zipfile.ZipFile(target,'w') as archive:
            archive.writestr('word/document.xml',ET.tostring(document))
            archive.writestr('word/_rels/document.xml.rels','<Relationships/>')
        return target

    def test_reordered_and_additional_tables_are_accepted(self):
        path = self.document([
            (None,[['附加说明']]), ('unrelated',[['附加数据'],['3']]),
            ('zip_main',[['组别','吞吐'],['B','12,272']]),
            ('html_main',[['组别','吞吐'],['A','55,596']]),
        ])
        doc = checker.DocumentEvidence(path)
        self.assertEqual(doc.check_table('html_main',('组别','吞吐'),[('A','55,596')]),2)
        self.assertEqual(doc.check_table('zip_main',('组别','吞吐'),[('B','12,272')]),2)
        self.assertEqual(doc.table_count,4)

    def test_changed_numeric_cell_is_rejected(self):
        doc = checker.DocumentEvidence(self.document([('html_main',[['组别','吞吐'],['A','55,597']])]))
        with self.assertRaisesRegex(ValueError,'disagrees with saved data'):
            doc.check_table('html_main',('组别','吞吐'),[('A','55,596')])

    def test_missing_identity_is_rejected_even_when_numbers_match(self):
        doc = checker.DocumentEvidence(self.document([(None,[['组别','吞吐'],['A','55,596']])]))
        with self.assertRaisesRegex(ValueError,'missing semantic table'):
            doc.check_table('html_main',('组别','吞吐'),[('A','55,596')])

    def test_duplicate_identity_is_rejected(self):
        path = self.document([('html_main',[['1']]),('html_main',[['2']])])
        with self.assertRaisesRegex(ValueError,'duplicate table identity'):
            checker.DocumentEvidence(path)


if __name__ == '__main__':
    unittest.main()
