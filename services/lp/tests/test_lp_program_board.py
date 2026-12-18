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


class QualityCheckRules(unittest.TestCase):
    """2026-12-18 전수 점검: table fits the body, amounts read whole, words and years are plain."""
    render = BoardTests.render

    def test_amount_sub_line_never_shows_a_fragment(self):
        cases = {'총 350억원 이내': '<b>350억원 이내</b>',
                 '총 13,850억원 내외 (PE·VC 합계)': '<b>1.4조원 내외</b><small>PE·VC 합계</small>',
                 '블라인드 500억원 이내': '<b>500억원 이내</b><small>블라인드</small>',
                 '정책출자 총 1,000억원 이내': '<b>1,000억원 이내</b><small>정책출자</small>',
                 '1,500억원 · 3개사': '<b>1,500억원</b><small>3개사</small>',
                 '총 이내': ''}
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(board._amount_html(label), expected)

    def test_trillions_use_one_decimal(self):
        self.assertEqual(board.krw_label(1_385_000_000_000), '1.4조원')
        self.assertEqual(board.krw_label(850_000_000_000), '8,500억원')
        self.assertEqual(board.won_text('총 1조 3,850억원 내외'), '총 1.4조원 내외')
        self.assertEqual(board._won('1조 3,850억원'), 13850)

    def test_track_word_and_count_unit(self):
        self.assertEqual(board.section_name('중형 리그'), '중형 부문')
        p = {'gp_tracks': {'가': '첨단전략 소형'},
             'segments': [{'name': '첨단전략 소형', 'amount_krw': 50_000_000_000, 'manager_count': '2개사'},
                          {'name': '첨단전략 중형', 'amount_krw': 10_000_000_000, 'manager_count': 1}]}
        self.assertEqual(board.gp_commitment_label(p, '가'), '첨단전략 소형 500억원 · 2개사')

    def test_table_row_shows_one_name_and_hides_empty_phase_chips(self):
        url = 'https://www.example.go.kr/notice/'
        gps = [{'id': f'gp-{i}', 'name': f'운용사{i}', 'asset_scope': 'PE', 'source_url': url + '2'} for i in range(10)]
        long = program('ibk-2026-1', 'ibk', 'IBK기업은행', '선정 완료',
                       [{'date': '2026-03-02', 'type': '모집 공고', 'title': '모집', 'url': url + '1'},
                        {'date': '2026-06-01', 'type': '선정 결과', 'title': '결과', 'url': url + '2'}],
                       selected_gps=gps)
        index = self.render([long])['index.html']
        table = index.split('class="board-table"', 1)[1]
        self.assertIn('운용사0</a><small><a href="program-ibk-2026-1.html#selection">외 9곳</a></small>', table)
        self.assertNotIn('운용사1<', table)
        self.assertNotIn('결성 목표', table)
        self.assertNotIn('min-width:1180px', index)
        self.assertIn('data-phase="done" aria-pressed="false">결과 발표 <span>1</span>', index)
        self.assertNotIn('data-phase="open"', index.split('board-phases', 1)[1].split('</div>', 1)[0])

    def test_matrix_shows_full_years_and_a_phone_list(self):
        url = 'https://www.example.go.kr/notice/'
        p = program('a-2023-1', 'nps', '국민연금', '선정 완료',
                    [{'date': '2023-03-02', 'type': '모집 공고', 'title': '모집', 'url': url + '1'},
                     {'date': '2023-06-01', 'type': '선정 결과', 'title': '결과', 'url': url + '2'}],
                    selected_gps=[{'id': 'gp-a', 'name': '가나파트너스', 'asset_scope': 'PE', 'source_url': url + '2'}])
        matrix = self.render([p])['institution-gp-matrix.html']
        self.assertIn('href="program-a-2023-1.html" title="', matrix)
        self.assertIn('>2023</a>', matrix)
        self.assertNotIn('>23</a>', matrix)
        self.assertIn('<ol class="matrix-list"><li data-search=', matrix)
        self.assertIn('<dt>국민연금</dt><dd><a data-year="2023"', matrix)

    def test_reannouncement_title_keeps_its_last_word(self):
        from services.lp.src.lp_program_detail import clean_title
        self.assertEqual(clean_title('2026 회수시장 지원 세컨더리 펀드 (소형) 선정계획 재공고'),
                         '2026 회수시장 지원 세컨더리 펀드 (소형) 재공고')

    def test_institution_type_falls_back_to_reviewed_directory_only(self):
        from services.lp.src.lp_program_service import institution_kind
        self.assertEqual(institution_kind('kdb'), '정책금융기관')
        self.assertEqual(institution_kind('pck_pension'), '연금')
        self.assertEqual(institution_kind('no_such_lp'), '')


if __name__ == '__main__':
    unittest.main()
