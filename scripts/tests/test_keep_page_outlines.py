import re
import tempfile
import unittest
from pathlib import Path

from scripts import keep_page_outlines as m

ROOT = Path(__file__).resolve().parents[2]
HEAD = '<!-- outline of sha256 ' + '0' * 64 + ' -->\n'


class KeepOutlines(unittest.TestCase):
    def test_only_outlines_are_copied_and_under_new_names(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / 'in', Path(folder) / 'out'
            source.mkdir()
            (source / 'gildong.html').write_text(HEAD + '<ul id="ulList">\n[12]\n</ul>\n')
            (source / 'raw.html').write_text('<html><p>gildong</p></html>')
            (source / 'a.pdf').write_bytes(b'%PDF-1.7 \x00\xff')
            self.assertEqual(m.copy(source, target), (1, 2))
            self.assertEqual([p.name for p in target.iterdir()], ['outline-001.html'])
        self.assertEqual(m.copy(Path('/nonexistent-folder'), Path('/nonexistent-target')), (0, 0))

    def test_only_checked_outlines_are_uploaded_for_one_day(self):
        action = (ROOT / '.github/actions/keep-page-outlines/action.yml').read_text()
        self.assertEqual(re.findall(r'path: (.+)', action), ['/tmp/lp-page-outlines-checked'])
        self.assertIn('retention-days: 1\n', action)
        workflow = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        self.assertNotIn('path: /tmp/lp-page-outlines', workflow)
        self.assertEqual(workflow.count('uses: ./.github/actions/keep-page-outlines'), workflow.count('--failed-outline /tmp/lp-page-outlines/'))


if __name__ == '__main__':
    unittest.main()
