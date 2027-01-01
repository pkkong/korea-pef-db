import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from services.lp.src import build_lp_collection_health as health
from services.lp.src import lp_run_result as tool
from services.lp.src import verify_lp_publication as verify
from services.lp.src.lp_stored_publication import StoredMismatch

ROOT = Path(__file__).resolve().parents[3]
STORED = {'success': True, 'publisher_run_id': 'run-new', 'programs': 130, 'phases': [{'lp_phase': 'publication_commit'}]}
CHECK = {'run_id': 'run-new', 'program_ids': ['a'], 'programs_sha256': 'f' * 64, 'program_aliases': {},
         'program_withdrawals': [], 'baseline_ids': ['a']}


def phases(*names):
    return {'success': False, 'phases': [{'lp_phase': n, **({'programs': 130} if n == 'source_validation_and_pages' else {})}
                                         for n in names]}


class Saved(unittest.TestCase):
    def test_stored_with_run_and_count(self):
        self.assertEqual(tool.saved(STORED), '됨 (실행 번호 run-new, 사업 130개)')

    def test_not_stored(self):
        for status in ({}, {'success': False}, phases(), phases('source_validation_and_pages'),
                       phases('source_validation_and_pages', 'evidence_storage'),
                       phases('source_validation_and_pages', 'public_state_storage_started')):
            with self.subTest(status=status):
                self.assertTrue(tool.saved(status).startswith('안 됨'), tool.saved(status))
        self.assertIn('저장을 시작하지 못함', tool.saved({}))

    def test_a_refused_receipt_after_the_database_confirmed_is_still_stored(self):
        text = tool.saved(phases('source_validation_and_pages', 'public_state_storage', 'publication_commit'))
        self.assertTrue(text.startswith('됨 (실행 번호 모름, 사업 130개)'))
        self.assertIn('저장 영수증은 확인하지 못함', text)

    def test_stopped_while_confirming_is_neither(self):
        self.assertTrue(tool.saved(phases('source_validation_and_pages', 'public_state_storage')).startswith('확인 못 함'))


class Summary(unittest.TestCase):
    def run_steps(self, folder, status, stored=None, step=True):
        """The stored check and the result step as the workflow runs them; returns the summary."""
        folder = Path(folder)
        (folder / 'check.json').write_text(json.dumps(CHECK))
        if status is not None:
            (folder / 'status.json').write_text(status if isinstance(status, str) else json.dumps(status))
        result, summary = folder / 'stored.json', folder / 'summary.md'
        code = None
        if step:
            with patch.object(sys, 'argv', ['verify', '--check', str(folder / 'check.json'), '--stored', '--result', str(result)]), \
                    patch.dict(os.environ, {'SUPABASE_DB_URL': 'x', 'GITHUB_STEP_SUMMARY': str(summary)}), \
                    patch.object(verify, 'stored_verify', stored), redirect_stdout(io.StringIO()):
                try:
                    verify.main()
                    code = 0
                except SystemExit as stop:
                    code = stop.code
        self.assertFalse(summary.exists())          # nothing goes above the save result
        with patch.object(sys, 'argv', ['result', '--status', str(folder / 'status.json'), '--stored-check', str(result),
                                        '--summary', str(summary)]), redirect_stdout(io.StringIO()):
            tool.main()
        return code, summary.read_text(encoding='utf-8')

    def test_stored_and_matching_comes_first(self):
        found = {'run_id': 'run-new', 'programs': 1, 'fingerprint': 'f' * 64, 'updated_at': '2026-12-31 07:11:39+00'}
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_steps(folder, STORED, lambda *_: found)
        self.assertEqual(code, 0)
        self.assertEqual(text.splitlines()[0], '## 저장: 됨 (실행 번호 run-new, 사업 130개)')
        self.assertEqual(text.splitlines()[2], '**되읽기: 일치**')
        self.assertLess(text.index('되읽기'), text.index('### LP 판단 필요 0건'))

    def test_withdrawn_programs_whose_original_changed_or_was_not_matched_are_counted(self):
        found = {'run_id': 'run-new', 'programs': 1, 'fingerprint': 'f' * 64, 'updated_at': '2026-12-31 07:11:39+00',
                 'program_withdrawal_checks': {'matched': ['ibk-2024-a'], 'changed': ['kexim-2026-b'],
                                               'unchecked': ['nps-2025-c']}}
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_steps(folder, STORED, lambda *_: found)
        self.assertEqual(code, 0)
        self.assertIn('### LP 내린 사업 원문 확인: 맞음 1건', text)
        self.assertIn('원문이 바뀜, 다시 검토 필요: 1건 (kexim-2026-b)', text)
        self.assertIn('가진 원문이 없어 맞춰 보지 못함: 1건 (nps-2025-c)', text)
        self.assertLess(text.index('되읽기'), text.index('내린 사업 원문 확인'))

    def test_a_different_stored_state(self):
        def differs(*_):
            raise StoredMismatch('stored run is run-old, this run is run-new')
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_steps(folder, STORED, differs)
        self.assertEqual(code, 1)                   # the run still fails
        self.assertIn('**되읽기: 불일치** (stored run is run-old, this run is run-new)', text)

    def test_no_answer_from_the_database_is_not_a_difference(self):
        def silent(*_):
            raise OSError('could not connect to private.example user postgres')
        with tempfile.TemporaryDirectory() as folder:
            code, text = self.run_steps(folder, STORED, silent)
        self.assertEqual(code, 1)
        self.assertIn('## 저장: 됨', text)
        self.assertIn('**되읽기: 못 함** (OSError)', text)
        self.assertNotIn('private.example', text)

    def test_not_stored_so_the_check_never_ran(self):
        for status in (None, '', '{"success": tr', '[]', phases('source_validation_and_pages')):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                _, text = self.run_steps(folder, status, step=False)
                self.assertTrue(text.startswith('## 저장: 안 됨'), text)
                self.assertIn('**되읽기: 못 함**', text)


class HealthLine(unittest.TestCase):
    def report(self, folder, stored, publication='', verified='false', extra=True):
        folder = Path(folder)
        (folder / 'p.json').write_text(publication)
        if stored is not None:
            (folder / 's.json').write_text(json.dumps(stored))
        args = ['health', '--publication', str(folder / 'p.json'), '--publication-verified', verified,
                '--output', str(folder / 'h.json'), '--markdown', str(folder / 'h.md')]
        for name in ('growth', 'priority', 'institution'):
            args += ['--' + name, str(folder / 'none.json')]
        if extra:
            args += ['--stored-check', str(folder / 's.json')]
        with patch.object(sys, 'argv', args):
            health.main()
        return (folder / 'h.md').read_text()

    def test_names_the_read_back_and_never_the_public_screen(self):
        for stored, word in (({'result': 'matched'}, '일치'), ({'result': 'mismatched'}, '불일치'),
                             ({'result': 'not_read'}, '못 함'), (None, '못 함')):
            with self.subTest(stored=stored), tempfile.TemporaryDirectory() as folder:
                text = self.report(folder, stored, verified='true' if word == '일치' else 'false')
                self.assertIn(f'· 저장본 되읽기: {word}\n', text)
                self.assertNotIn('공개 화면', text)
                self.assertNotIn('공개 주소', text)

    def test_a_failed_save_leaves_an_empty_receipt_and_still_a_report(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIn('| 한국산업은행 | 매일 | 미관측 |', self.report(folder, None, publication=''))

    def test_after_an_upload_the_public_address_is_what_was_checked(self):
        with tempfile.TemporaryDirectory() as folder:
            text = self.report(folder, None, verified='true', extra=False)
        self.assertIn('· 공개 주소 확인: 통과\n', text)
        self.assertNotIn('되읽기', text)


class Workflow(unittest.TestCase):
    def test_both_save_jobs_say_it_first_and_whatever_failed(self):
        text = (ROOT / '.github/workflows/collect-kgrowth-programs.yml').read_text()
        jobs = dict(re.findall(r'^  ([a-z-]+):\n((?:    .*\n|\n|  #.*\n)+)', text[text.index('\njobs:\n'):], re.M))
        for name in ('collect', 'collect-fallback'):
            with self.subTest(job=name):
                steps = jobs[name].split('\n      - name: ')
                writes = [s for s in steps if 'GITHUB_STEP_SUMMARY' in s]
                self.assertTrue(writes[0].startswith('Say first whether this run was stored and read back\n'))
                self.assertIn('        if: always()\n', writes[0])
                self.assertNotIn('continue-on-error', jobs[name][jobs[name].index('Store evidence'):])
                self.assertIn('--stored --result /tmp/lp-stored-check.json', jobs[name])
                self.assertIn('--stored-check /tmp/lp-stored-check.json --output', jobs[name])
        # The job after an upload reads the public address, so it does not name the read-back.
        self.assertNotIn('--stored-check', jobs['verify-static-lp'])
        # An institution whose job fails still fails the run.
        self.assertNotIn('continue-on-error: true\n        run: python3 services/lp/src/collect_ktcu_program.py', text)
        self.assertNotRegex(jobs['collect-ktcu'], r'\n    continue-on-error')


if __name__ == '__main__':
    unittest.main()
