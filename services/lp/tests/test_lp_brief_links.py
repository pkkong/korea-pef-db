"""LP <-> Brief links (E-3): program stages out, related Brief articles in.

Reference case: 공무원연금공단 2024년 국내 사모대체 블라인드펀드(PEF), official
recruitment 2024-05-21 (geps.or.kr notice 34171) and result 2024-06-28
(notice 34573, four managers).
"""
import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.lp.src import lp_brief_links as links
from services.lp.src.lp_program_service import build

SRC = Path(__file__).resolve().parents[1] / 'src'
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

GEPS_ID = 'geps-2024-a055fa44d647e750'
RECRUIT = 'https://www.geps.or.kr/notiCommunication_notice_center/34171?curPage=1'
RESULT = 'https://www.geps.or.kr/notiCommunication_notice_center/34573?curPage=1'
SELECTED = ['아이엠엠프라이빗에쿼티', '엠비케이파트너스', '프랙시스캐피탈파트너스', '프리미어파트너스']


def geps_program():
    return {
        'id': GEPS_ID, 'institution_id': 'geps', 'institution_name': '공무원연금공단',
        'title': '2024년 공무원연금공단 국내 사모대체 블라인드펀드(PEF) 위탁운용사 선정',
        'asset_scope': 'PE', 'status': '선정 완료',
        'events': [
            {'date': '2024-05-21', 'type': '모집 공고', 'title': '모집 공고', 'url': RECRUIT},
            {'date': '2024-06-03', 'type': '접수 마감', 'title': '접수 마감', 'url': RECRUIT},
            {'date': '2024-06-28', 'type': '선정 결과', 'title': '선정 결과', 'url': RESULT},
        ],
        'selected_gps': [{'name': n, 'master_id': gp_id, 'asset_scope': 'PE', 'source_url': RESULT}
                         for n, gp_id in zip(SELECTED, ('9', '2', '165', '283'))],
    }


def archive(*articles, day='2024-06-28'):
    return [{'reportDate': day, 'articles': list(articles)}]


GEPS_ARTICLE = {
    'title': '공무원연금, 국내 PE 위탁운용사로 IMM PE 등 4곳 선정', 'source': '더벨',
    'url': 'https://news.example/geps-2024',
    'lpProfileLinks': [{'code': 'geps', 'name': '공무원연금공단', 'url': 'https://kpef-lp.vercel.app/institution-geps.html'}],
    'programLinks': [{'id': GEPS_ID, 'code': 'geps', 'name': '2024년 국내 사모대체 블라인드펀드(PEF)',
                      'stage': '선정 결과', 'url': f'https://kpef-lp.vercel.app/program-{GEPS_ID}.html'}],
}


class ProgramStages(unittest.TestCase):
    def test_event_types_map_to_stage_families(self):
        self.assertEqual(links.event_stage('모집 공고'), 'recruitment')
        self.assertEqual(links.event_stage('접수 마감'), 'recruitment')
        self.assertEqual(links.event_stage('서류심사 결과'), 'shortlist')
        self.assertEqual(links.event_stage('우선협상대상자'), 'shortlist')
        self.assertEqual(links.event_stage('최종 선정'), 'selection')
        self.assertEqual(links.event_stage('선정 결과'), 'selection')
        self.assertEqual(links.event_stage('정정'), '')

    def test_public_context_lists_every_program_and_institution_page(self):
        with tempfile.TemporaryDirectory() as folder:
            context = build({'as_of': '2026-12-11', 'programs': [geps_program()]}, Path(folder))['public_notice_context']
        row = context['programs'][0]
        self.assertEqual((row['id'], row['lpCode'], row['year'], row['assetScope']), (GEPS_ID, 'geps', '2024', 'PE'))
        self.assertEqual([(s['stage'], s['date']) for s in row['stages']],
                         [('recruitment', '2024-05-21'), ('recruitment', '2024-06-03'), ('selection', '2024-06-28')])
        self.assertEqual(row['selectedGpNames'], SELECTED)
        self.assertEqual(context['institutions'][0]['url'], 'https://kpef-lp.vercel.app/institution-geps.html')
        # The LP -> GP rows keep their shape.
        self.assertEqual([n['noticeId'] for n in context['notices']], [GEPS_ID])


class RelatedBriefs(unittest.TestCase):
    def test_archive_is_indexed_only_by_stored_lp_links(self):
        foreign = {**GEPS_ARTICLE, 'url': 'https://news.example/foreign',
                   'programLinks': [{**GEPS_ARTICLE['programLinks'][0], 'url': f'https://evil.example/program-{GEPS_ID}.html'}],
                   'lpProfileLinks': [{'code': 'nps', 'name': 'x', 'url': 'https://kpef-lp.vercel.app/institution-geps.html'}]}
        name_only = {'title': '공무원연금 대체투자', 'url': 'https://news.example/names', 'lpNames': ['공무원연금공단']}
        context = links.context_from_archive(archive(GEPS_ARTICLE, foreign, name_only))
        self.assertEqual(list(context['programs']), [GEPS_ID])
        self.assertEqual([r['url'] for r in context['programs'][GEPS_ID]], ['https://news.example/geps-2024'])
        self.assertEqual(context['programs'][GEPS_ID][0]['briefUrl'], 'https://kpef-newsletter.vercel.app/?date=2024-06-28')
        self.assertEqual(context['programs'][GEPS_ID][0]['stage'], '선정 결과')
        self.assertEqual(list(context['institutions']), ['geps'])

    def test_program_and_institution_pages_show_related_briefs(self):
        data = {'as_of': '2026-12-11', 'programs': [geps_program()],
                'brief_context': links.context_from_archive(archive(GEPS_ARTICLE))}
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            build(copy.deepcopy(data), out)
            detail = (out / f'program-{GEPS_ID}.html').read_text()
            institution = (out / 'institution-geps.html').read_text()
        for page in (detail, institution):
            self.assertIn('<h2>관련 브리프</h2>', page)
            self.assertIn('href="https://news.example/geps-2024"', page)
            self.assertIn('href="https://kpef-newsletter.vercel.app/?date=2024-06-28">브리프 06.28</a>', page)
        self.assertIn('더벨 · 선정 결과', detail)

    def test_without_brief_context_pages_are_unchanged(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            build({'as_of': '2026-12-11', 'programs': [geps_program()]}, Path(a))
            build({'as_of': '2026-12-11', 'programs': [geps_program()],
                   'brief_context': links.context_from_archive([])}, Path(b))
            for page in Path(a).glob('*.html'):
                self.assertEqual(page.read_text(), (Path(b) / page.name).read_text(), page.name)
                self.assertNotIn('관련 브리프', page.read_text())


class PublisherIsolation(unittest.TestCase):
    def test_brief_read_is_opt_in_and_failure_keeps_previous_context(self):
        import publish_lp_programs as publisher
        with patch.dict(os.environ, {'LP_BRIEF_ARCHIVE_URL': ''}):
            self.assertIsNone(publisher.load_brief_context())
        with patch.dict(os.environ, {'LP_BRIEF_ARCHIVE_URL': 'https://brief.example/archive.json'}), \
             patch('lp_brief_links.fetch_archive', side_effect=OSError('down')), \
             patch('publish_lp_programs.publication_phase'):
            self.assertIsNone(publisher.load_brief_context())
        with patch.dict(os.environ, {'LP_BRIEF_ARCHIVE_URL': 'https://brief.example/archive.json'}), \
             patch('lp_brief_links.fetch_archive', return_value=archive(GEPS_ARTICLE)), \
             patch('publish_lp_programs.publication_phase'):
            context = publisher.load_brief_context()
        self.assertEqual(list(context['programs']), [GEPS_ID])


if __name__ == '__main__':
    unittest.main()
