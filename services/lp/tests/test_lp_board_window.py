"""The board window moves by days, not calendar years (2027-01-01)."""
import unittest
from urllib.parse import parse_qs, urlsplit

from services.lp.src import collect_lp_institution_boards as boards
from services.lp.tests.test_lp_board_adapter_pck import CONFIG, TITLE, URL, detail, listing

DAYS = ('2026-12-31', '2027-01-01', '2027-02-28', '2027-07-01', '2027-12-31')


def at(day):
    # 01:00 KST on that day
    return f'{day}T01:00:00+09:00'


class Window(unittest.TestCase):
    def test_history_years_count_back_from_the_same_day(self):
        expected = {1: ('2025-12-31', '2026-01-01', '2026-02-28', '2026-07-01', '2026-12-31'),
                    2: ('2024-12-31', '2025-01-01', '2025-02-28', '2025-07-01', '2025-12-31'),
                    4: ('2022-12-31', '2023-01-01', '2023-02-28', '2023-07-01', '2023-12-31')}
        for years, starts in expected.items():
            for day, start in zip(DAYS, starts):
                with self.subTest(years=years, day=day):
                    self.assertEqual(boards.window_start({'history_years': years}, at(day)), start)

    def test_the_window_never_jumps_a_year_overnight(self):
        # Before 2027-01-01 the KDB board (1 year) went from all of 2026 to nothing of it.
        before = boards.window_start({'history_years': 1}, at('2026-12-31'))
        after = boards.window_start({'history_years': 1}, at('2027-01-01'))
        self.assertEqual((before, after), ('2025-12-31', '2026-01-01'))

    def test_29_february_and_the_kst_day(self):
        self.assertEqual(boards.window_start({'history_years': 1}, at('2028-02-29')), '2027-02-28')
        # 2026-12-31 20:00 UTC is already 2027-01-01 in Seoul
        self.assertEqual(boards.window_start({'history_years': 1}, '2026-12-31T20:00:00+00:00'), '2026-01-01')

    def test_since_and_lookback_days_are_unchanged(self):
        self.assertEqual(boards.window_start({'since': '2023-07-01', 'history_years': 2}, at('2027-01-01')), '2023-07-01')
        self.assertEqual(boards.window_start({'lookback_days': 365, 'history_years': 2}, at('2027-01-01')), '2026-01-02')


def board(rows):
    """A PCK-shaped board: rows of (id, date); detail pages carry the same date."""
    dates = {str(i): d for i, d in rows}

    def fetch(url, referer=None):
        if 'read.asp' in url:
            ident = parse_qs(urlsplit(url).query)['seq'][0]
            return detail(ident, stamp=dates[ident]).encode()
        page = int(parse_qs(urlsplit(url).query)['page'][0])
        return listing([(i, TITLE, d, False) for i, d in rows] if page == 1 else [], page=page, last=1).encode()
    return fetch


def one_year(config=CONFIG):
    return {'pck_pension': dict(config, history_years=1)}


class Collect(unittest.TestCase):
    def test_a_one_year_board_keeps_last_years_notices_on_1_january(self):
        r = boards.collect(one_year(), fetch_factory=lambda c: board([(990001, '2026-03-02')]),
                           checked_at=at('2027-01-01'))
        c = r['coverage']['pck_pension']
        self.assertEqual((len(r['notices']), c['candidate_count'], c['window_start']), (1, 1, '2026-01-01'))

    def test_two_and_four_year_boards_keep_their_oldest_year_on_1_january(self):
        rows = [(990001, '2025-03-02'), (990002, '2023-03-02')]
        for years, day, expected in ((2, '2026-12-31', 1), (2, '2027-01-01', 1), (2, '2027-07-01', 0),
                                     (4, '2027-01-01', 2), (4, '2027-07-01', 1)):
            with self.subTest(years=years, day=day):
                r = boards.collect({'pck_pension': dict(CONFIG, history_years=years)},
                                   fetch_factory=lambda c: board(rows), checked_at=at(day))
                self.assertEqual(len(r['notices']), expected)
                self.assertFalse(r['holds'])


if __name__ == '__main__':
    unittest.main()
