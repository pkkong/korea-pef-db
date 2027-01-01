"""A board's checked notices are judged against its baseline; only a reviewed baseline clears a flag (2027-01-01)."""
import json
import tempfile
import unittest
from pathlib import Path

from services.lp.src import collect_lp_institution_boards as boards
from services.lp.src import lp_board_shrink as shrink
from services.lp.src import lp_publication_runner as runner
from services.lp.src.build_lp_collection_health import build_report
from services.lp.tests.test_lp_publication_runner import receipt

UNREAD = 'unread'


def read(count, older=0):
    return {'listing_pages': [{'count': 10}], 'candidate_count': count, 'older_rows_skipped': older}


def run(sequence, start=None, reviews=None):
    """Feed daily coverages through publication; return the stored coverage after each day."""
    stored = start or {}
    out = []
    for day, c in enumerate(sequence, start=1):
        c = {'listing_pages': [], 'candidate_count': 0} if c == UNREAD else c
        stored = shrink.judge(stored, c, f'2027-01-{day:02d}', (reviews or {}).get(day))
        out.append(stored)
    return out


def flags(days):
    return [bool(d.get('shrink')) for d in days]


class QASequences(unittest.TestCase):
    def test_1_a_day_not_read_keeps_the_flag(self):
        # 44 -> 0 / not read / 0 / 0: flagged every day (2027-01-01)
        days = run([read(0), UNREAD, read(0), read(0)], start=read(44))
        self.assertEqual(flags(days), [True, True, True, True])
        self.assertEqual({d['shrink']['since'] for d in days}, {'2027-01-01'})
        self.assertEqual({d['shrink_baseline']['candidate_count'] for d in days}, {44})

    def test_2_a_lasting_drop_stays_until_a_reviewed_lower_baseline(self):
        review = {'channel': 'kdb', 'candidate_count': 10, 'reviewed_at': '2027-01-03', 'reason': '1년 창 밖으로 나간 글'}
        days = run([read(10), read(10), read(10), read(10), read(4)], start=read(44), reviews={3: review})
        self.assertEqual(flags(days), [True, True, False, False, True])
        self.assertEqual(days[2]['shrink_baseline']['source'], 'review')
        self.assertEqual(days[4]['shrink']['baseline'], 10)

    def test_3_a_slow_slide_is_caught_against_the_baseline(self):
        days = run([read(30), read(20), read(12), read(8)], start=read(44))
        self.assertEqual(flags(days), [False, True, True, True])
        self.assertEqual(days[1]['shrink']['baseline'], 44)

    def test_4_exactly_half_counts_small_boards_only_at_zero(self):
        self.assertEqual(flags(run([read(2)], start=read(4))), [True])
        self.assertEqual(flags(run([read(1), read(0)], start=read(3))), [False, True])
        self.assertEqual(flags(run([read(3)], start=read(7))), [True])


class Baseline(unittest.TestCase):
    def test_it_rises_by_itself_never_falls(self):
        days = run([read(50), read(40), read(60)], start=read(44))
        self.assertEqual([d['shrink_baseline']['candidate_count'] for d in days], [50, 50, 60])
        self.assertEqual(flags(days), [False, False, False])

    def test_a_recovered_count_clears_the_flag_and_keeps_the_baseline(self):
        # decided 2027-01-01: 44->0->44 clears; 44->0->unread->44 clears; 44->0->20 stays; 44->0->44->0 again.
        self.assertEqual(flags(run([read(0), read(44)], start=read(44))), [True, False])
        self.assertEqual(flags(run([read(0), UNREAD, read(44)], start=read(44))), [True, True, False])
        self.assertEqual(flags(run([read(0), read(20)], start=read(44))), [True, True])
        days = run([read(0), read(44), read(0)], start=read(44))
        self.assertEqual(flags(days), [True, False, True])
        self.assertEqual({d['shrink_baseline']['candidate_count'] for d in days}, {44})
        self.assertEqual(days[2]['shrink']['since'], '2027-01-03')

    def test_time_alone_never_clears(self):
        self.assertEqual(flags(run([read(0)] * 5 + [UNREAD] * 3, start=read(44))), [True] * 8)

    def test_the_summary_tells_moved_out_of_window_from_left_the_list(self):
        day = run([read(10, older=30)], start=read(44, older=0))[0]
        self.assertEqual((day['shrink']['moved_out_of_window'], day['shrink']['left_the_list']), (30, 4))
        self.assertEqual(shrink.summary_lines({'kdb': day}, {'kdb': '산업은행'}),
                         ['산업은행: 기준 44 -> 10 (창 밖으로 나감 30, 목록에서 사라짐 4, 2027-01-01부터)'])

    def test_the_first_judgement_sets_a_baseline_without_a_flag(self):
        self.assertEqual(flags(run([read(0)])), [False])
        self.assertEqual(flags(run([UNREAD, read(0)], start=read(44))), [False, True])

    def test_a_stored_zero_is_no_baseline(self):
        # 2027-01-01: the store before the window fix holds KDB at 0.
        days = run([read(0), read(44), read(0)], start=read(0))
        self.assertNotIn('shrink_baseline', days[0])
        self.assertEqual(flags(days), [False, False, True])

    def test_a_review_on_the_day_the_baseline_was_set_counts(self):
        review = {'channel': 'kdb', 'candidate_count': 10, 'reviewed_at': '2027-01-01', 'reason': '창 밖으로 나감'}
        days = run([read(10), read(10)], start=read(44), reviews={1: review, 2: review})
        self.assertEqual(flags(days), [False, False])
        self.assertEqual(days[1]['shrink_baseline']['candidate_count'], 10)


class ReviewFile(unittest.TestCase):
    def test_the_review_file_shape(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'r.json'
            self.assertEqual(shrink.load_reviews(path), {})
            good = {'channel': 'kdb', 'candidate_count': 15, 'reviewed_at': '2027-07-01', 'reason': '창 밖으로 나감'}
            path.write_text(json.dumps({'reviews': [good]}))
            self.assertEqual(shrink.load_reviews(path), {'kdb': good})
            for bad in (dict(good, candidate_count=-1), dict(good, reason=' '), dict(good, reviewed_at='7/1'),
                        {k: v for k, v in good.items() if k != 'reason'}, dict(good, extra=1)):
                path.write_text(json.dumps({'reviews': [bad]}))
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    shrink.load_reviews(path)
            path.write_text(json.dumps({'reviews': [good, good]}))
            with self.assertRaises(ValueError):
                shrink.load_reviews(path)

    def test_the_repository_has_no_review_yet(self):
        self.assertEqual(shrink.load_reviews(), {})


class Publication(unittest.TestCase):
    def test_publication_judges_against_the_stored_coverage(self):
        current = {'institution_notices': [], 'institution_collection_coverage': {'kdb': read(44), 'ibk': read(21)}}
        incoming = {'notices': [], 'holds': [], 'coverage': {'kdb': read(0), 'ibk': read(21)}}
        out = boards.update_catalog(current, incoming, '2027-01-01T01:00:00+00:00')['institution_collection_coverage']
        self.assertEqual(out['kdb']['shrink']['baseline'], 44)
        self.assertNotIn('shrink', out['ibk'])
        self.assertNotIn('shrink', current['institution_collection_coverage']['kdb'])
        kept = boards.update_catalog(current, None, '2027-01-01T01:00:00+00:00')['institution_collection_coverage']
        self.assertEqual(kept, current['institution_collection_coverage'])

    def test_the_receipt_names_the_boards_and_the_run_summary_says_drop_not_ok(self):
        value = dict(receipt(), institution_shrinks=['kdb'])
        self.assertEqual(runner.validate_receipt(json.dumps(value).encode())['institution_shrinks'], ['kdb'])
        for bad in (['KDB'], ['kdb', 'kdb'], 'kdb'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.validate_receipt(json.dumps(dict(value, institution_shrinks=bad)).encode())
        report = {'checked_at': '2027-01-01T01:00:00+00:00', 'notices': [], 'holds': [],
                  'coverage': {'kdb': {'listing_pages': [{'count': 10}], 'detail_count': 0, 'attachment_count': 0}}}
        pub = {'programs_by_institution': {'kdb': 2}, 'programs': 2}
        rows = {r['institution_id']: r for r in build_report(institution=report, publication=dict(pub, institution_shrinks=['kdb']))['institutions']}
        self.assertEqual(rows['kdb']['source_health'], 'shrunk')
        rows = {r['institution_id']: r for r in build_report(institution=report, publication=pub)['institutions']}
        self.assertEqual(rows['kdb']['source_health'], 'ok')

    def test_publication_prints_the_summary_lines(self):
        source = (Path(__file__).resolve().parents[1] / 'src' / 'publish_lp_programs.py').read_text()
        self.assertIn("board_shrink.summary_lines(data['institution_collection_coverage'])", source)


if __name__ == '__main__':
    unittest.main()
