"""One broken side collection file keeps that source's previous data instead of stopping the save."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import publish_lp_programs as publisher  # noqa: E402


class SideCollections(unittest.TestCase):
    def test_broken_missing_and_valid_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            broken = root / 'lp-shared-collection.json'
            broken.write_text('{"notices": [')            # cut off mid-write
            wrong = root / 'lp-institution-collection.json'
            wrong.write_text('[]')                          # JSON, but not a collection
            good = root / 'lp-priority-collection.json'
            good.write_text(json.dumps({'sources': {'ktcu': {'notices': []}}}))
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertIsNone(publisher.read_side_collection(broken, '협회', 'notices'))
                self.assertIsNone(publisher.read_side_collection(wrong, '기관 게시판', 'notices'))
                self.assertIsNone(publisher.read_side_collection(root / 'absent.json', '협회', 'notices'))
            self.assertEqual(publisher.read_side_collection(good, '우선 기관', 'sources'),
                             {'sources': {'ktcu': {'notices': []}}})
            self.assertIn('::warning title=LP 협회 수집 파일 깨짐::lp-shared-collection.json', err.getvalue())
            self.assertIn('::warning title=LP 기관 게시판 수집 파일 깨짐::', err.getvalue())

    def test_main_reads_every_side_file_through_the_tolerant_reader(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        body = source[source.index('def main():'):]
        # The growth collection is read the same way since 12/31: a broken file is that
        # institution's failure, and the publication keeps its stored growth data.
        for flag in ('collection', 'priority_collection', 'shared_collection', 'institution_collection'):
            self.assertIn(f'read_side_collection(args.{flag},', body)
        self.assertNotIn('json.loads(args.collection.read_text())', body)
        self.assertEqual(set(publisher.PRIORITY_SOURCES), {'ktcu', 'koreapost', 'kexim'})


if __name__ == '__main__':
    unittest.main()
