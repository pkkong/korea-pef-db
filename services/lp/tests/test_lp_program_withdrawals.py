import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import lp_program_withdrawals as w

SHA = '05f0d6353e207085b006c576aa05637056465a4758664a70dcee54ac8b835d9b'


def entry(pid='nps-2025-vc', **change):
    value = {'program_id': pid, 'institution_id': 'nps', 'title': '2025년 국내 사모투자 <b>',
             'reason': '벤처펀드만 모집', 'source_url': 'https://fund.nps.or.kr/a',
             'attachment_url': 'https://fund.nps.or.kr/f', 'attachment_sha256': SHA,
             'evidence': '(1) 벤처펀드 항 목', 'reviewed_at': '2026-12-03', 'reviewed_by': 'Claude'}
    value.update(change)
    return value


def program(pid, institution='nps'):
    return {'id': pid, 'institution_id': institution, 'institution_name': '국민연금'}


class ProgramWithdrawalTests(unittest.TestCase):
    def load(self, *entries):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'w.json'
            path.write_text(json.dumps({'withdrawals': list(entries)}), encoding='utf-8')
            return w.load(path)

    def test_reviewed_file_is_valid_and_names_the_nps_venture_only_call(self):
        entries = w.load()
        self.assertIn('nps-2025-a021493d0d23958b', entries)
        self.assertEqual(entries['nps-2025-a021493d0d23958b']['institution_id'], 'nps')
        self.assertEqual(w.load(Path('/nonexistent/none.json')), {})

    def test_invalid_entries_are_rejected(self):
        for bad in (entry(attachment_sha256='x'), entry(source_url='http://a'), entry(pid='kdb-2025-x'),
                    entry(evidence=' '), {**entry(), 'extra': 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.load(bad)
        with self.assertRaises(ValueError):
            self.load(entry(), entry())

    def test_a_notice_on_an_unquoted_site_carries_fingerprints_not_the_quote(self):
        printed = {**{k: v for k, v in entry(pid='ibk-2024-x', institution_id='ibk').items() if k not in ('evidence', 'reviewed_by')},
                   'source_url': 'https://www.ibk.co.kr/n', 'attachment_url': 'https://www.ibk.co.kr/f', 'evidence_sha256': SHA}
        self.assertEqual(set(self.load(printed)), {'ibk-2024-x'})
        for missing in ('evidence_sha256', 'attachment_sha256', 'attachment_url', 'source_url', 'reviewed_at'):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                self.load({k: v for k, v in printed.items() if k != missing})
        for bad in ({'evidence_sha256': 'x'}, {'attachment_sha256': SHA.upper()}, {'reviewed_at': '12/31'},
                    {'reason': '첫 줄\n둘째 줄'}, {'reason': '문의 1588-0000'}, {'title': ' '}, {'evidence': '원문'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.load({**printed, **bad})
        # The quoted shape is refused for a site the project does not quote, by either address.
        for change in ({'source_url': 'https://www.ibk.co.kr/n'}, {'attachment_url': 'http://www.kamco.or.kr/f'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.load(entry(**change))
        reviewed = w.load()
        for pid in ('ibk-2024-c9b6a442662014b6', 'kexim-2026-cd0f5e73635aca54'):
            self.assertEqual(set(reviewed[pid]), w.FINGERPRINTED)

    def test_held_originals_are_matched_changed_or_reported_as_unchecked_never_raised(self):
        entries = self.load(entry(), entry(pid='nps-2024-vc', attachment_url='https://fund.nps.or.kr/g(1).pdf'))
        held = [{'attachment_hashes': {'https://fund.nps.or.kr/f': SHA}}, None, {}]
        self.assertEqual(w.verify(entries, held), {'matched': ['nps-2025-vc'], 'unchecked': ['nps-2024-vc'], 'changed': []})
        # The same address written with percent escapes is the same attachment.
        held.append({'attachment_hashes': {'https://fund.nps.or.kr/g%281%29.pdf': '0' * 64}})
        self.assertEqual(w.verify(entries, held), {'matched': ['nps-2025-vc'], 'unchecked': [], 'changed': ['nps-2024-vc']})
        # Two different fingerprints for one attachment: changed, not matched.
        held.append({'attachment_hashes': {'https://fund.nps.or.kr/f': '1' * 64}})
        self.assertEqual(w.verify(entries, held)['changed'], ['nps-2024-vc', 'nps-2025-vc'])
        text = w.summary_markdown(w.verify(entries, held))
        self.assertIn('원문이 바뀜, 다시 검토 필요: 2건 (nps-2024-vc, nps-2025-vc)', text)
        self.assertIn('맞춰 보지 못함: 0건', text)

    def test_published_program_leaves_lists_and_keeps_a_notice_page(self):
        entries = self.load(entry())
        current = {'programs': [program('nps-2025-vc'), program('nps-2024-pe')]}
        kept, withdrawn = w.apply(current, [program('nps-2025-vc'), program('nps-2024-pe')], entries)
        self.assertEqual([p['id'] for p in kept], ['nps-2024-pe'])
        self.assertEqual(set(withdrawn), {'nps-2025-vc'})
        page = w.pages(withdrawn, {'nps': '국민연금'})['program-nps-2025-vc.html']
        self.assertIn('data-program-withdrawn="nps-2025-vc"', page)
        self.assertIn('institution-nps.html', page)
        self.assertNotIn('<b>', page)
        # The next run keeps the notice even though the program is no longer in the baseline.
        kept, again = w.apply({'programs': kept, 'program_withdrawals': withdrawn}, kept, entries)
        self.assertEqual(again, withdrawn)

    def test_unpublished_entry_makes_no_page_and_cannot_return(self):
        entries = self.load(entry())
        kept, withdrawn = w.apply({'programs': []}, [program('nps-2025-vc')], entries)
        self.assertEqual((kept, withdrawn), ([], {}))
        with self.assertRaises(ValueError):
            w.apply({'programs': [], 'program_withdrawals': {'nps-2025-vc': {}}}, [program('nps-2025-vc')], {})
        with self.assertRaises(ValueError):
            w.apply({'programs': [program('nps-2025-vc', 'kdb')]}, [program('nps-2025-vc', 'kdb')], entries)


if __name__ == '__main__':
    unittest.main()


class ChangedOriginalInARun(unittest.TestCase):
    def test_one_changed_original_stays_withdrawn_and_the_other_institutions_new_value_is_saved(self):
        import copy
        from unittest.mock import patch
        from services.lp.tests.test_lp_program_publish import SRC, prepare
        import lp_program_withdrawals as loaded
        current = json.loads((SRC.parents[2] / 'data/lp_programs_pilot.json').read_text(encoding='utf-8'))
        withdrawn = next(p['id'] for p in current['programs'] if p['institution_id'] == 'ktcu')
        growth = copy.deepcopy(next(p for p in current['programs'] if p['institution_id'] == 'kgrowth'))
        before = growth.get('commitment_amount_krw') or 0
        growth['commitment_amount_krw'] = before + 100_000_000_000
        entries = {withdrawn: {'program_id': withdrawn, 'institution_id': 'ktcu', 'title': '공고', 'reason': '공동출자만',
                               'source_url': 'https://x.or.kr/n', 'attachment_url': 'https://x.or.kr/f(1).pdf',
                               'attachment_sha256': SHA, 'evidence_sha256': SHA, 'reviewed_at': '2026-12-31'}}
        runs = {}
        for name, digest in (('same', SHA), ('changed', '0' * 64)):
            report = {'checked_at': '2026-12-31', 'programs': [growth],
                      'notices': [{'source_id': '1047', 'title': '공고', 'date': '2026-12-31', 'body': '본문',
                                   'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=1047'}],
                      # The run holds the attachment under its percent-escaped address.
                      'institution_collection': {'notices': [{'attachment_hashes': {'https://x.or.kr/f%281%29.pdf': digest}}],
                                                 'holds': []}}
            with patch.object(loaded, 'load', return_value=entries):
                runs[name], _ = prepare(copy.deepcopy(current), report)
        self.assertEqual(runs['same']['program_withdrawal_checks'], {'matched': [withdrawn], 'unchecked': [], 'changed': []})
        changed = runs['changed']
        self.assertEqual(changed['program_withdrawal_checks'], {'matched': [], 'unchecked': [], 'changed': [withdrawn]})
        self.assertEqual(sorted(changed['program_withdrawals']), [withdrawn])
        self.assertNotIn(withdrawn, [p['id'] for p in changed['programs']])
        self.assertIn({'program_id': withdrawn, 'reason': w.CHANGED_REASON}, changed['program_holds'])
        saved = next(p for p in changed['programs'] if p['id'] == growth['id'])
        self.assertEqual(saved['commitment_amount_krw'], before + 100_000_000_000)
        self.assertEqual(changed['programs'], runs['same']['programs'])
