import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import lp_credit_programs as c
from services.lp.src.lp_program_service import year_funding_totals

SHA = 'ba67eb227d5706cfc940f13ae25f0456ec153d75fb1dae0339f237cc0bfd6f66'
URL = 'https://fund.nps.or.kr/a'


def entry(pid='nps-2024-credit', **change):
    value = {'program_id': pid, 'institution_id': 'nps', 'strategy': 'Credit·Distressed 펀드',
             'commitment_label': '총 3,500억원 이하', 'manager_count_label': '3개사 이하',
             'source_url': URL, 'attachment_url': 'https://fund.nps.or.kr/f', 'attachment_sha256': SHA,
             'evidence': '선정 개요 Credit·Distressed 펀드 위탁운용금액 ․총 3,500억원 이하 선정운용사 수 ․3개사 이하',
             'reviewed_at': '2026-12-04', 'reviewed_by': 'Claude'}
    value.update(change)
    return value


def write(entries):
    folder = tempfile.TemporaryDirectory()
    path = Path(folder.name) / 'credit.json'
    path.write_text(json.dumps({'credit_programs': entries}, ensure_ascii=False), encoding='utf-8')
    return folder, path


def program(pid='nps-2024-credit', institution='nps', **extra):
    return {'id': pid, 'institution_id': institution, 'asset_scope': 'PE', 'title': '2024년 국내 사모투자',
            'events': [{'url': URL, 'date': '2024-07-02', 'type': '모집 공고'}], **extra}


class CreditProgramTests(unittest.TestCase):
    def test_repository_entries_are_valid(self):
        entries = c.load()
        self.assertIn('nps-2024-ec4858136de0b7e8', entries)

    def test_labels_public_program_and_fills_missing_amount(self):
        folder, path = write([entry()])
        with folder:
            entries = c.load(path)
        p = program()
        self.assertEqual(c.apply([p, program('nps-2023-pef')], entries), ['nps-2024-credit'])
        self.assertEqual(p['asset_scope'], '크레딧')
        self.assertEqual(p['commitment_label'], '총 3,500억원 이하')
        self.assertEqual(p['manager_count_label'], '3개사 이하')
        self.assertEqual(p['credit_strategy'], {'text': 'Credit·Distressed 펀드', 'source_url': URL})
        self.assertTrue(c.is_credit(p))

    def test_keeps_the_programs_own_amount(self):
        folder, path = write([entry()])
        with folder:
            entries = c.load(path)
        p = program(commitment_amount_krw=350_000_000_000, manager_count=3)
        c.apply([p], entries)
        self.assertNotIn('commitment_label', p)
        self.assertNotIn('manager_count_label', p)

    def test_rejects_unquoted_amount_or_wrong_program(self):
        for bad in (entry(commitment_label='총 5,000억원 이하'), entry(institution_id='kdb'), entry(attachment_sha256='x')):
            folder, path = write([bad])
            with folder, self.assertRaises(ValueError):
                c.load(path)
        folder, path = write([entry()])
        with folder:
            entries = c.load(path)
        with self.assertRaises(ValueError):
            c.apply([program(events=[{'url': 'https://fund.nps.or.kr/other', 'date': '2024-07-02', 'type': '모집 공고'}])], entries)

    def test_credit_is_not_added_to_equity_pe_totals(self):
        equity = {'id': 'nps-2024-pef', 'asset_scope': 'PE', 'title': 'PEF', 'commitment_amount_krw': 1_000_000_000_000}
        credit = {'id': 'nps-2024-credit', 'asset_scope': '크레딧', 'title': 'Credit', 'commitment_label': '3,500억원',
                  'commitment_amount_krw': 350_000_000_000}
        totals, counted, excluded = year_funding_totals([equity, credit], ['국민연금'])
        self.assertEqual(sum(totals.values()), 1_000_000_000_000)
        self.assertEqual((counted, excluded['credit']), (1, 1))

    def test_credit_league_inside_pe_programme_is_left_out_of_equity_total(self):
        kbiz = {'id': 'kbiz-2024', 'asset_scope': 'PE', 'title': '국내 블라인드 PE펀드', 'commitment_label': '4,700억원 이내',
                'commitment_amount_krw': 470_000_000_000, 'segments': [
                    {'name': '일반', 'amount_krw': 280_000_000_000}, {'name': '소형', 'amount_krw': 90_000_000_000},
                    {'name': '크레딧', 'amount_krw': 100_000_000_000}]}
        totals, counted, excluded = year_funding_totals([kbiz], ['중소기업중앙회'])
        self.assertEqual(sum(totals.values()), 370_000_000_000)
        self.assertEqual((counted, excluded['credit_league']), (1, 1))
        # Unreconciled leagues never subtract a guessed share.
        broken = {**kbiz, 'segments': kbiz['segments'][:2] + [{'name': '크레딧', 'amount_krw': 50_000_000_000}]}
        totals, _, excluded = year_funding_totals([broken], ['중소기업중앙회'])
        self.assertEqual((sum(totals.values()), excluded['credit_league']), (470_000_000_000, 0))


if __name__ == '__main__':
    unittest.main()
