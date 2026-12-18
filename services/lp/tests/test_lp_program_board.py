"""The comparison table and GP × LP matrix show only verified fields."""

import copy
import tempfile
import unittest
from pathlib import Path

from services.lp.src.lp_program_service import build
from services.lp.src import lp_program_board as board


def program(pid, inst, name, status, events, **extra):
    base = {'id': pid, 'institution_id': inst, 'institution_name': name, 'title': f'{name} 2026년 PE 위탁운용사 선정',
            'asset_scope': 'PE', 'status': status, 'events': events, 'selected_gps': [], 'basic_publication': True}
    base.update(extra)
    return base


class BoardTests(unittest.TestCase):
    def render(self, programs):
        data = {'as_of': '2026-12-02', 'programs': programs, 'program_aliases': {}}
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            build(copy.deepcopy(data), out)
            return {p.name: p.read_text() for p in out.glob('*.html')}

    def test_phase_groups(self):
        self.assertEqual([board.phase(s) for s in ('접수 중', '접수 마감', '1차 심사 결과', '선정 완료', '결과 보도', '모집 공고')],
                         ['open', 'review', 'review', 'done', 'done', 'notice'])

    def test_table_and_matrix_use_official_selection_only(self):
        url = 'https://www.example.go.kr/notice/'
        selected = program('a-2025-1', 'nps', '국민연금', '선정 완료',
                           [{'date': '2025-03-02', 'type': '모집 공고', 'title': '모집', 'url': url + '1'},
                            {'date': '2025-06-01', 'type': '선정 결과', 'title': '결과', 'url': url + '2'}],
                           deadline='2025-04-01T17:00:00+09:00', commitment_label='3,000억원', fund_target_label='1조원',
                           manager_count_label='5곳',
                           selected_gps=[{'id': 'gp-a', 'name': '가나파트너스', 'asset_scope': 'PE', 'source_url': url + '2'}])
        open_now = program('b-2026-1', 'ktcu', '교직원공제회', '접수 중',
                           [{'date': '2026-11-20', 'type': '모집 공고', 'title': '모집', 'url': url + '3'}],
                           deadline='2026-12-20T17:00:00+09:00')
        pages = self.render([selected, open_now])
        index = pages['index.html']
        self.assertIn('class="board-table"', index)
        self.assertIn('data-phase="open"', index)
        self.assertIn('2025.03.02', index)
        self.assertIn('2025.04.01', index)
        self.assertIn('3,000억원', index)
        self.assertIn('href="selected-gp-gp-a.html">가나파트너스', index)
        self.assertIn('href="institution-gp-matrix.html"', index)
        matrix = pages['institution-gp-matrix.html']
        self.assertIn('가나파트너스', matrix)
        self.assertIn('data-year="2025" href="program-a-2025-1.html"', matrix)
        self.assertNotIn('교직원공제회</a></th>', matrix)
        gp_page = pages['selected-gp-gp-a.html']
        self.assertIn('class="gp-history"', gp_page)
        self.assertIn('공식 선정 1건 · 출자기관 1곳', gp_page)
        self.assertIn('href="institution-gp-matrix.html">← 운용사', gp_page)
        self.assertIn('aria-current="page">운용사', gp_page)
        self.assertIn("URLSearchParams(location.search)", index)
        self.assertIn('data-phase="done" class="kpef-status">선정 완료', pages['program-a-2025-1.html'])

    def test_gp_commitment_label_uses_only_stated_amounts(self):
        p = {'gp_tracks': {'가': '중형', '나': '소형'},
             'segments': [{'name': '중형 리그', 'amount_krw': 25000000000, 'manager_count': 5, 'per_fund_max_krw': 5000000000},
                          {'name': '소형', 'amount_krw': 10000000000, 'manager_count': 5}]}
        self.assertEqual(board.gp_commitment_label(p, '가'), '펀드당 50억원 이내')
        self.assertEqual(board.gp_commitment_label(p, '나'), '소형 100억원 · 5곳')
        self.assertEqual(board.gp_commitment_label({'gp_tracks': {}}, '다'), '')

    def test_result_without_structured_roster_links_to_the_official_result(self):
        url = 'https://www.example.go.kr/notice/'
        unnamed = program('c-2026-1', 'kdb', '산업은행', '선정 결과 발표',
                          [{'date': '2026-04-15', 'type': '모집 공고', 'title': '모집', 'url': url + '4'},
                           {'date': '2026-05-27', 'type': '선정 결과', 'title': '결과', 'url': url + '5'}])
        index = self.render([unnamed])['index.html']
        self.assertIn(f'class="board-source" href="{url}5"', index)


if __name__ == '__main__':
    unittest.main()
