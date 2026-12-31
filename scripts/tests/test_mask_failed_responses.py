import json
import re
import tempfile
import unittest
from pathlib import Path

from scripts import mask_failed_responses as m

ROOT = Path(__file__).resolve().parents[2]
PAGE = '''<html><meta name="_csrf" content="0a1b2c3d"><table class="board"><tr><td>담당자</td><td>홍길동</td>
<td>문의: 김철수 과장 (02-000-0000, 010.0000.0000) <a href="mailto:someone%40example.co.kr">someone@example.co.kr</a></td>
<td>대표번호 1588-0000</td><td>공고 2026-12-23, 1,500억원, 게시물 20261223001</td></tr></table></html>'''


class Mask(unittest.TestCase):
    def copy(self, files):
        folder = Path(tempfile.mkdtemp())
        (folder / 'in').mkdir()
        for name, raw in files.items():
            (folder / 'in' / name).write_bytes(raw)
        rows = m.copy(folder / 'in', folder / 'out')
        return rows, {p.name: p.read_text() for p in (folder / 'out').glob('*')} if (folder / 'out').exists() else {}

    def test_contacts_go_and_the_page_shape_stays(self):
        for encoding in ('utf-8', 'cp949'):
            rows, kept = self.copy({'홍길동.html': PAGE.encode(encoding)})
            text = kept['response-001.txt']
            for gone in ('홍길동', '김철수', '0000', 'someone', '0a1b2c3d'):
                self.assertNotIn(gone, text)
            for stays in ('<table class="board">', '2026-12-23', '1,500억원', '20261223001'):
                self.assertIn(stays, text)
            self.assertNotIn('홍길동', kept['index.json'])      # nor the file's own name

    def test_a_file_that_is_not_text_or_keeps_a_contact_is_left_out(self):
        rows, kept = self.copy({'a.pdf': b'%PDF-1.7 02-000-0000', 'b.bin': b'\x00\x01', 'c.html': b'02-<b>000</b>-0000'})
        self.assertEqual(list(kept), ['index.json'])
        self.assertTrue(all(r['left_out'] for r in rows))
        self.assertEqual(len(json.loads(kept['index.json'])), 3)

    def test_nothing_unread_leaves_nothing(self):
        self.assertEqual(m.copy(Path('/nonexistent-folder'), Path('/nonexistent-target')), [])

    def test_only_the_masked_copy_is_uploaded_for_one_day(self):
        action = (ROOT / '.github/actions/keep-unread-responses/action.yml').read_text()
        self.assertEqual(re.findall(r'path: (.+)', action), ['/tmp/lp-unread-responses-masked'])
        self.assertIn('retention-days: 1\n', action)
        workflow = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        self.assertNotIn('path: /tmp/lp-unread-responses', workflow)
        self.assertEqual(workflow.count('uses: ./.github/actions/keep-unread-responses'), 10)


if __name__ == '__main__':
    unittest.main()
