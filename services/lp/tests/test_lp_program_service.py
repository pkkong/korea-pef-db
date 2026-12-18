"""Prevent result attribution across programs and fabricated completion."""
import copy
import tempfile
import unittest
from pathlib import Path
from html.parser import HTMLParser
from urllib.parse import urlsplit
from services.lp.src.lp_program_service import validate, build, assert_selected_gp_history

class Links(HTMLParser):
    def __init__(self):
        super().__init__(); self.links=[]
    def handle_starttag(self, tag, attrs):
        if tag=='a': self.links.extend(v for k,v in attrs if k=='href' and not v.startswith('https://'))

class ProgramContracts(unittest.TestCase):
    def setUp(self):
        self.data={'as_of':'2026-09-13','programs':[{'id':'fund-2026','institution_id':'fund','institution_name':'Fund','title':'PE selection','asset_scope':'PE','status':'선정 완료','events':[{'date':'2026-08-25','type':'최종 선정','title':'Result','url':'https://official.example/result'}],'selected_gps':[{'name':'GP','master_id':'240','asset_scope':'PE','source_url':'https://official.example/result'}]}]}
    def test_unrelated_result_cannot_support_selected_gp(self):
        self.data['programs'][0]['selected_gps'][0]['source_url']='https://official.example/other-program'
        with self.assertRaises(ValueError): validate(self.data)
    def test_completed_without_selection_rejected(self):
        self.data['programs'][0]['selected_gps']=[]
        with self.assertRaises(ValueError): validate(self.data)
    def test_future_event_rejected(self):
        self.data['programs'][0]['events'][0]['date']='2026-09-14'
        with self.assertRaises(ValueError): validate(self.data)
    def test_program_institution_gp_links_resolve(self):
        with tempfile.TemporaryDirectory() as folder:
            out=Path(folder); build(copy.deepcopy(self.data),out)
            for page in out.glob('*.html'):
                parser=Links();parser.feed(page.read_text())
                for href in parser.links:
                    target = urlsplit(href)
                    destination = out / target.path if target.path else page
                    self.assertTrue(destination.is_file(), f'{page.name}: {href}')
                    if target.fragment:
                        self.assertIn(f'id="{target.fragment}"', destination.read_text(), f'{page.name}: {href}')
            self.assertIn('program-fund-2026.html',(out/'selected-gp-240.html').read_text())

    def test_preservation_allows_validated_additions_without_replacing_history(self):
        old=copy.deepcopy(self.data['programs']);new=copy.deepcopy(old)
        new[0]['selected_gps'].append({'id':'source-derived','name':'New sourced GP','asset_scope':'PE',
                                     'source_url':old[0]['events'][0]['url']})
        validate({'as_of':self.data['as_of'],'programs':new})
        assert_selected_gp_history(old,new)
        old[0]['selected_gps']=[]
        assert_selected_gp_history(old,new)

    def test_preservation_rejects_changed_or_removed_name_source_and_scope(self):
        old=copy.deepcopy(self.data['programs'])
        for key in ('name','source_url','asset_scope','master_id'):
            new=copy.deepcopy(old);new[0]['selected_gps'][0][key]='changed'
            with self.subTest(key=key),self.assertRaises(ValueError):assert_selected_gp_history(old,new)
        new=copy.deepcopy(old);new[0]['selected_gps']=[]
        with self.assertRaises(ValueError):assert_selected_gp_history(old,new)
        with self.assertRaises(ValueError):assert_selected_gp_history(old,[])

if __name__=='__main__': unittest.main()


class ProgramListPresentation(unittest.TestCase):
    """List wording and order shown to readers; stored statuses stay unchanged."""
    def program(self, pid, status, inst, name, deadline=None, event='2026-10-01', label=None):
        return {'id': pid, 'institution_id': inst, 'institution_name': name, 'title': pid, 'asset_scope': 'PE',
                'status': status, 'deadline': deadline, 'commitment_label': label, 'selected_gps': [],
                'events': [{'date': event, 'type': '모집 공고', 'title': pid, 'url': 'https://official.example/' + pid}]}

    def render(self, programs):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            data = {'as_of': '2026-11-12', 'programs': programs}
            before = copy.deepcopy(data)
            build(data, out)
            self.assertEqual([p['institution_name'] for p in data['programs']],
                             [p['institution_name'] for p in before['programs']])
            return {p.name: p.read_text() for p in out.glob('*.html')}

    def test_open_first_year_shown_and_status_names_unified(self):
        pages = self.render([
            self.program('recent', '서류심사 결과', 'a', 'A', '2026-10-01', event='2026-11-10'),
            self.program('open', '접수 중', 'b', 'B', '2026-11-16T15:00:00+09:00', event='2026-11-01'),
            self.program('old', '접수 마감', 'c', 'C', '2023-08-14T16:00:00+09:00', event='2023-07-20'),
            self.program('done', '선정 결과 발표', 'd', 'D', '2026-03-06', event='2026-04-10'),
        ])
        index = pages['index.html']
        self.assertLess(index.index('program-open.html'), index.index('program-recent.html'))
        self.assertIn('2023.08.14 마감', index)
        self.assertIn('11.16 마감<span class="program-dday" data-lp-dday="2026-11-16">', index)
        self.assertIn('<span data-phase="open" class="kpef-status program-status action">접수 중', index)
        # Status is text: only 접수 중 takes the action colour; no coloured dots.
        self.assertIn('class="kpef-status program-status">', index)
        self.assertNotIn('border-radius:50%;margin-right', index)
        self.assertNotIn('서류심사 결과</', index); self.assertNotIn('선정 결과 발표', index)
        # Phase tabs replace the old status dropdown: 접수 중·심사 중·결과 발표 counts.
        self.assertNotIn('aria-label="진행 상태"', index)
        self.assertIn('class="kpef-chip" data-phase="open" aria-pressed="false">접수 중 <span>1</span>', index)
        self.assertIn('class="kpef-chip" data-phase="review" aria-pressed="false">심사 중 <span>2</span>', index)
        self.assertIn('class="kpef-chip" data-phase="done" aria-pressed="false">결과 발표 <span>1</span>', index)
        self.assertIn('class="kpef-status">1차 심사 결과<', pages['program-recent.html'])

    def test_one_institution_name_and_unallocated_total_hidden(self):
        pages = self.render([
            self.program('x', '접수 마감', 'pck', '총회연금재단', '2026-10-29'),
            self.program('y', '접수 마감', 'pck', '대한예수교장로회 총회연금재단', '2026-07-16',
                         label='전체 대체투자 최대 1,000억원 · PE 배정 미확인'),
        ])
        index = pages['index.html']
        self.assertNotIn('대한예수교장로회', index)
        self.assertNotIn('대한예수교장로회', pages['program-y.html'])
        self.assertNotIn('PE 배정 미확인', index)
        self.assertIn('<h1 class="kpef-detail-title">총회연금재단</h1>', pages['institution-pck.html'])

    def selected(self, pid, inst, name, gp_name, key, master=None, event='2026-09-01'):
        p = self.program(pid, '선정 완료', inst, name, '2026-08-01', event=event)
        url = 'https://official.example/result-' + pid
        p['events'].append({'date': event, 'type': '최종 선정', 'title': 'result', 'url': url})
        p['selected_gps'] = [{'name': gp_name, 'id': key, 'master_id': master, 'source_url': url, 'asset_scope': 'PE'}]
        return p

    def test_source_titles_cleaned_and_identical_names_told_apart(self):
        pages = self.render([
            {**self.program('a', '접수 마감', 'k', 'K', '2026-07-01', event='2026-06-10'), 'title': '같은 공고'},
            {**self.program('b', '접수 마감', 'k', 'K', '2026-10-12', event='2026-09-20'), 'title': '같은 공고'},
            {**self.program('c', '접수 마감', 'm', 'M', '2026-08-14'), 'title': '[사업공고] ’26년 군인공제회 「PE」 선정 공고(우정사업본부 공고 2026-33호)'},
        ])
        index = pages['index.html']
        self.assertIn('>같은 공고 · 6월 공고<', index); self.assertIn('>같은 공고 · 9월 공고<', index)
        self.assertIn('>2026년 군인공제회 PE<', index)
        self.assertIn('<h1 class="kpef-detail-title">2026년 군인공제회 PE</h1><p class="source-title">공고명 [사업공고]', pages['program-c.html'])
        self.assertIn('<title>2026년 군인공제회 PE · LP</title>', pages['program-c.html'])

    def test_institution_directory_and_merged_manager_history(self):
        pages = self.render([
            self.selected('g1', 'kgrowth', '한국성장금융', '에스지프라이빗에쿼티', '138', master='138'),
            self.selected('x1', 'kexim', '한국수출입은행', '에스지 프라이빗에쿼티', 'kexim-1', event='2026-10-01'),
            self.selected('x2', 'kexim', '한국수출입은행', '다른운용사', 'kexim-2'),
        ])
        self.assertIn('href="institution-directory.html">출자기관 2곳</a>', pages['index.html'])
        directory = pages['institution-directory.html']
        self.assertLess(directory.index('institution-kexim.html'), directory.index('institution-kgrowth.html'))
        self.assertIn('출자사업 2건 · 선정 운용사 2곳', pages['institution-kexim.html'])
        self.assertIn('class="inst-table"', directory)
        # Same edge-to-edge viewport as the 브리프 shell, so the shared safe-area padding applies.
        self.assertIn('viewport-fit=cover', directory)
        self.assertIn('data-sort-key="2" data-numeric>진행 중', directory)
        self.assertIn('<td data-sort="2" data-label="출자사업">2건</td>', directory)
        for key in ('138', 'kexim-1'):
            page = pages[f'selected-gp-{key}.html']
            self.assertIn('선정 이력 2건', page)
            self.assertIn('program-g1.html', page); self.assertIn('program-x1.html', page)
        self.assertIn('선정 이력 1건', pages['selected-gp-kexim-2.html'])

    def test_detail_marks_current_step_hides_placeholders_and_has_meta(self):
        p = self.program('s', '접수 마감', 'k', 'K', '2026-10-01')
        p['primary_investment'] = {'text': '별도 투자대상·의무비율 미확인'}
        p['schedule_stages'] = [
            {'stage': 'announcement', 'label': '모집 공고', 'date': '2026-09-01', 'precision': 'date', 'status': 'confirmed', 'source_url': 'https://official.example/s'},
            {'stage': 'application', 'label': '접수 마감', 'date': '2026-10-01', 'precision': 'date', 'status': 'announced_deadline', 'source_url': 'https://official.example/s'},
            {'stage': 'selection', 'label': '최종 선정', 'date': '2026-12-01', 'precision': 'date', 'status': 'planned', 'source_url': 'https://official.example/s'}]
        page = self.render([p])['program-s.html']
        self.assertNotIn('stage-flow', page)
        self.assertIn('<time>2026.09.01</time>', page)
        self.assertIn('data-phase="review" class="kpef-status">접수 마감', page)
        self.assertNotIn('주목적', page); self.assertNotIn('선정 결과 미확인', page)
        self.assertIn('<meta name="description" content="K · s · 접수 마감.', page)
        self.assertIn('<link rel="canonical" href="https://kpef-lp.vercel.app/program-s.html">', page)

    def test_detail_renders_several_sourced_mandates_without_a_summary(self):
        p = self.program('joint', '접수 마감', 'kdb', '한국산업은행')
        p['primary_investment'] = {'items': ['AI 밸류체인에 60% 이상 투자', '중소·중견기업에 60% 이상 투자'],
                                   'source_url': 'https://www.kdb.co.kr/offering.pdf'}
        detail = self.render([p])['program-joint.html']
        self.assertIn('<strong>주목적</strong><p>AI 밸류체인에 60% 이상 투자</p><p>중소·중견기업에 60% 이상 투자</p>', detail)

    def reported(self, pid, managers=('가PE', '나PE'), complete=True, stage='최종 선정'):
        return {'program_id': pid, 'stage': stage, 'reported_at': '2026-10-15', 'complete': complete,
                'managers': list(managers), 'note': '보도 메모',
                'sources': [{'publisher': '딜사이트', 'title': '기사', 'date': '2026-10-15', 'url': 'https://news.example/1'}]}

    def test_reported_result_labelled_sourced_and_never_over_official(self):
        closed = self.program('r', '접수 마감', 'k', 'K', '2026-09-01')
        official = self.selected('o', 'm', 'M', '공식운용사', 'm-1')
        data_programs = [closed, official]
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            build({'as_of': '2026-11-12', 'programs': data_programs,
                   'reported_results': {'r': self.reported('r', complete=False), 'o': self.reported('o')}}, out)
            index = (out / 'index.html').read_text(); detail = (out / 'program-r.html').read_text()
            official_page = (out / 'program-o.html').read_text()
        self.assertIn('10.15 보도 · 확인 2개사', index)
        self.assertIn('<span class="badge">보도 기준</span>', detail)
        self.assertIn('<li>가PE</li>', detail); self.assertIn('보도로 확인된 일부 운용사입니다.', detail)
        self.assertIn('href="https://news.example/1"', detail); self.assertIn('딜사이트 2026.10.15', detail)
        self.assertNotIn('보도 기준', official_page); self.assertNotIn('가PE', official_page)
        self.assertNotIn('selected-gp-', detail)

    def test_mixed_scope_marked_in_list_and_detail(self):
        p = self.selected('v', 'kgrowth', '한국성장금융', '어떤벤처투자', 'kg-1')
        p['asset_scope'] = '기관전용 사모펀드·벤처·신기술조합'
        pages = self.render([p, self.program('pe', '접수 마감', 'k', 'K', '2026-09-01')])
        self.assertIn('한국성장금융 · PE·VC 공동', pages['index.html'])
        self.assertNotIn('K · PE·VC', pages['index.html'])
        self.assertIn('PE·VC 공동 모집</span>', pages['program-v.html'])
        self.assertIn('벤처캐피탈이 포함될 수 있습니다', pages['program-v.html'])

    def test_credit_scope_marked_in_list_institution_and_detail(self):
        p = self.program('cr', '접수 마감', 'k', 'K', '2026-09-01', label='총 3,500억원 이하')
        p['asset_scope'] = '크레딧'
        p['credit_strategy'] = {'text': 'Credit·Distressed 펀드', 'source_url': 'https://example.org/a'}
        pages = self.render([p])
        self.assertIn('K · 크레딧', pages['index.html'])
        self.assertIn('<span class="program-scope">크레딧</span>', pages['program-cr.html'])
        self.assertIn('Credit·Distressed 펀드', pages['program-cr.html'])
        self.assertIn('<span class="history-scope">크레딧</span>', pages['institution-k.html'])
        self.assertNotIn('공고 기준 PE 출자 예정', pages['institution-k.html'])

    def test_final_only_selection_shows_sourced_league_without_a_shortlist(self):
        p = self.selected('joint', 'kdb', '한국산업은행', '공동운용파트너스', 'gp-joint')
        p['asset_scope'] = 'PE·VC 공동 모집'
        p['selected_gps'][0]['asset_scope'] = p['asset_scope']
        p['gp_tracks'] = {'공동운용파트너스': '중형 · 공동운용'}

        detail = self.render([p])['program-joint.html']

        self.assertIn('>공동운용파트너스</a></td><td>중형 · 공동운용</td>', detail)
        # One shared official result: one link under the table, not one per row.
        self.assertIn('<p class="selection-source"><a href="https://official.example/result-joint"', detail)
        self.assertIn('href="https://official.example/result-joint"', detail)

    def test_split_reannouncement_uses_readable_title_and_keeps_official_title(self):
        p = self.program('reopened', '모집 공고', 'kdb', '한국산업은행', event='2025-05-14')
        original = '혁신성장펀드(혁신산업펀드) 2024년 2차 위탁운용사 선정계획 (재)공고'
        p['title'] = original
        p['events'][0]['title'] = original
        title = '혁신성장펀드(혁신산업펀드) 2024년 2차 재공고'

        pages = self.render([p])

        self.assertIn(title, pages['index.html'])
        self.assertIn(f'<h1 class="kpef-detail-title">{title}</h1>', pages['program-reopened.html'])
        self.assertIn(f'<p class="source-title">공고명 {original}</p>', pages['program-reopened.html'])
        self.assertEqual(p['title'], original)

    def test_old_notice_without_deadline_not_current_and_brackets_spaced(self):
        from services.lp.src.lp_program_detail import clean_title
        self.assertEqual(clean_title('「정책금융기관 글로벌 스케일업 협력펀드」출자사업 위탁운용사 선정계획 공고'),
                         '정책금융기관 글로벌 스케일업 협력펀드')
        self.assertEqual(clean_title('『2026 남부권 지역성장지원펀드』위탁운용사 선정계획 공고'),
                         '2026 남부권 지역성장지원펀드')
        # Track words stay; the institution's own name goes (it is shown next to the title).
        self.assertEqual(clean_title('2025년 신협중앙회 국내 기업형 블라인드펀드 위탁운용사(중형PE) 선정 공고', ['신협중앙회']),
                         '2025년 국내 기업형 블라인드펀드 (중형PE)')
        self.assertEqual(clean_title('’26년 군인공제회 국내 PE·VC 블라인드 펀드 선정계획 공고', ['군인공제회']),
                         '2026년 국내 PE·VC 블라인드 펀드')
        # "산업은행 주관" says which leagues the institution runs, so the name stays there.
        self.assertEqual(clean_title('성장지원펀드 2020년 · 산업은행 주관 중견·스케일업 성장·루키',
                                     ['한국산업은행', '산업은행']),
                         '성장지원펀드 2020년 · 산업은행 주관 중견·스케일업 성장·루키')
        # Too little left: the notice wording is kept.
        self.assertEqual(clean_title('[위탁운용사 공고] 경찰공제회 국내 PE·VC 위탁 운용사 선정 공고', ['경찰공제회']),
                         '국내 PE·VC 위탁 운용사 선정 공고')
        old = self.program('old', '모집 공고', 'i', 'I', None, event='2024-12-20')
        fresh = self.program('fresh', '모집 공고', 'i', 'I', None, event='2026-11-01')
        result = self.program('res', '선정 결과 발표', 'i', 'I', None, event='2026-11-04')
        pages = self.render([old, fresh, result])
        index = pages['index.html']
        self.assertIn('data-status="공고"', index); self.assertIn('data-status="모집 공고"', index)
        self.assertIn('class="kpef-status">공고<', pages['program-old.html'])
        self.assertIn('11.04 결과 발표', index)


class InstitutionYearComparison(unittest.TestCase):
    program = ProgramListPresentation.program
    selected = ProgramListPresentation.selected

    def render(self, programs, reported=None):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-12', 'programs': copy.deepcopy(programs),
                   'reported_results': reported or {}}, Path(folder))
            return (Path(folder) / 'institution-test.html').read_text()

    def row(self, page, pid):
        import re
        return re.search(r'<tr data-program-id="' + pid + r'">(.*?)</tr>', page, re.S)[1]

    def test_posting_year_is_separate_from_business_and_result_years(self):
        old = self.selected('old', 'test', '테스트기관', '공식운용사', 'gp-old', event='2020-12-29')
        old.update(title='2021년 사업', business_year='2021')
        old['events'][1]['date'] = '2026-11-01'
        old['events'].append({'date': '2021-01-15', 'type': '변경 공고', 'title': '정정',
                              'url': 'https://official.example/amended'})
        recent = self.program('recent', '접수 마감', 'test', '테스트기관', event='2023-03-03')
        unknown = self.selected('undated', 'test', '테스트기관', '다른공식운용사', 'gp-undated')
        unknown['events'] = unknown['events'][1:]
        unknown.update(title='2025년 모집 추정 금지', business_year='2025')
        unknown['planned_events'] = [{'date': '2024-01-01', 'type': '모집 공고', 'title': '예정',
                                      'url': 'https://official.example/planned'}]
        page = self.render([old, unknown, recent])
        comparison = page.split('<section class="institution-history"', 1)[1]
        positions = [comparison.index(f'id="recruitment-{year}"') for year in ('2023', '2020', 'undated')]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('id="recruitment-2021"', comparison)
        self.assertNotIn('id="recruitment-2026"', comparison)
        self.assertIn('모집 2020.12.29', self.row(page, 'old'))
        self.assertIn('최종 선정 2026.11.01', self.row(page, 'old'))
        self.assertNotIn('마감', self.row(page, 'old'))
        self.assertIn('모집 공고일 미확인', self.row(page, 'undated'))
        for p in [old, recent, unknown]:
            self.assertEqual(page.count(f'<tr data-program-id="{p["id"]}"'), 1)
            self.assertIn(f'href="program-{p["id"]}.html"', page)

    def test_amount_basis_and_missing_fields_are_not_totals_or_fund_size(self):
        joint = self.program('joint', '접수 마감', 'test', '테스트기관',
                             label='공동출자자 모집 계획 2,100억원 (PE·VC 포함)')
        joint['asset_scope'] = 'PE·VC 공동 모집'
        joint['fund_target_label'] = '최소 5,000억원'
        joint['commitment_amount_krw'] = None
        cap = self.program('cap', '접수 마감', 'test', '테스트기관')
        cap.update(per_fund_amount_krw=30_000_000_000, per_fund_qualifier='이내')
        missing = self.program('missing', '접수 마감', 'test', '테스트기관')
        missing.update(commitment_amount_krw=0, fund_target_label='최소 9,999억원')
        uncertain = self.program('uncertain', '접수 마감', 'test', '테스트기관',
                                 label='전체 대체투자 1,000억원 · PE 배정 미확인')
        uncertain['commitment_amount_krw'] = 100_000_000_000
        mixed_number = self.program('mixed-number', '접수 마감', 'test', '테스트기관')
        mixed_number.update(asset_scope='PE·VC 공동 모집', commitment_amount_krw=70_000_000_000)
        pe_label = self.program('pe-label', '접수 마감', 'test', '테스트기관', label='PE 부문 200억원')
        pe_label.update(asset_scope='PE·VC 공동 모집', commitment_amount_krw=20_000_000_000)
        page = self.render([joint, cap, missing, uncertain, mixed_number, pe_label])
        self.assertIn('공동출자자 모집 계획 2,100억원 (PE·VC 포함)', self.row(page, 'joint'))
        self.assertIn('PE·VC 공동 모집', self.row(page, 'joint'))
        self.assertIn('펀드당 300억원 이내', self.row(page, 'cap'))
        for pid in ('missing', 'uncertain', 'mixed-number'):
            self.assertNotIn('억원', self.row(page, pid))
        self.assertIn('PE 부문 200억원', self.row(page, 'pe-label'))
        self.assertNotIn('PE·VC 합계', self.row(page, 'pe-label'))
        self.assertNotIn('5,000억원', page)
        self.assertNotIn('9,999억원', page)
        self.assertNotIn('연간 출자 총액', page)

    def test_year_total_separates_own_joint_and_unsplit_planned_amounts(self):
        own = self.program('own', '접수 마감', 'test', '테스트기관', event='2024-02-01', label='1,000억원')
        own['commitment_amount_krw'] = 100_000_000_000
        split = self.program('split', '접수 마감', 'test', '테스트기관', event='2024-05-01')
        split.update(commitment_amount_krw=200_000_000_000, contribution_allocations={
            '테스트기관': 50_000_000_000, '다른기금': 150_000_000_000})
        plan = self.program('plan', '접수 마감', 'test', '테스트기관', event='2024-06-01')
        plan['funding_plan'] = {'basis': 'joint_contributors_recruitment_plan',
                                'planned_joint_commitment_total_krw': 300_000_000_000,
                                'lead_institution_own_planned_krw': 120_000_000_000}
        unknown_plan = self.program('unknown-plan', '접수 마감', 'test', '테스트기관', event='2024-07-01')
        unknown_plan['funding_plan'] = {'basis': 'joint_contributors_recruitment_plan',
                                        'planned_joint_commitment_total_krw': 40_000_000_000,
                                        'lead_institution_own_planned_krw': None}
        bad_sum = self.program('bad-sum', '접수 마감', 'test', '테스트기관', event='2024-08-01')
        bad_sum.update(commitment_amount_krw=10_000_000_000, contribution_allocations={'테스트기관': 9_000_000_000})
        mixed = self.program('mixed', '접수 마감', 'test', '테스트기관', event='2024-03-01')
        mixed.update(asset_scope='PE·VC 공동 모집', commitment_amount_krw=900_000_000_000)
        reopen = self.program('reopen', '접수 마감', 'test', '테스트기관', event='2024-09-01')
        reopen.update(title='소형 리그 재공고', commitment_amount_krw=30_000_000_000)
        missing = self.program('missing', '접수 마감', 'test', '테스트기관', event='2024-10-01',
                               label='전체 1,000억원 · PE 배정 미확인')
        missing['commitment_amount_krw'] = 100_000_000_000
        only_missing = self.program('only-missing', '접수 마감', 'test', '테스트기관', event='2022-01-01')
        page = self.render([own, split, plan, unknown_plan, bad_sum, mixed, reopen, missing, only_missing])
        year = page.split('id="recruitment-2024"', 1)[1].split('</section>', 1)[0]
        total = year.split('<p class="history-total">', 1)[1].split('</p>', 1)[0]
        # A bare PE amount has no contributor table: it is not assumed to be the institution's own.
        # own 500 + 1,200; joint 1,500 + 1,800; unsplit 1,000 + 400 + 100.
        self.assertIn('공고 기준 PE 출자 예정 6,500억원', total)
        self.assertIn('5건 · 기관 자체 1,700억원 · 공동 출자자 3,300억원 · 출자자 구분 미표시 1,500억원', total)
        self.assertIn('합계 제외: PE·VC 공동 모집 1건 · 재공고 1건 · 금액 미표시 1건', total)
        # The 'not actual commitments' caution is said once, under the year table.
        self.assertNotIn('실제 약정액', total)
        self.assertEqual(page.count('실제 약정액 아님'), 1)
        self.assertLess(year.index('history-total'), year.index('<table'))
        old = page.split('id="recruitment-2022"', 1)[1].split('</section>', 1)[0]
        self.assertNotIn('history-total', old)

    def test_only_official_selected_names_and_sourced_strategy_are_compared(self):
        official = self.selected('official', 'test', '테스트기관', '공식선정운용사', 'gp-official')
        official['primary_investment'] = {'text': '국내 성장기업에 60% 이상 투자',
                                          'source_url': 'https://official.example/purpose'}
        official['segments'] = [{'name': '크레딧 리그', 'amount_krw': 40_000_000_000},
                                {'name': '성장 리그', 'per_fund_max_krw': 5_000_000_000}]
        unconfirmed = self.program('unconfirmed', '접수 마감', 'test', '테스트기관')
        unconfirmed['primary_investment'] = {'text': '출처 없는 전략'}
        unconfirmed['preferred_gps'] = ['우선협상운용사']
        unconfirmed['manager_list_sources'] = {'preferred_gps': 'https://official.example/preferred'}
        unconfirmed['events'].append({'date': '2026-10-02', 'type': '우선협상대상자', 'title': '우선협상',
                                      'url': 'https://official.example/preferred'})
        press = self.program('press', '접수 마감', 'test', '테스트기관')
        reported = {'press': {'program_id': 'press', 'stage': '최종 선정', 'reported_at': '2026-10-03', 'complete': True,
                             'managers': ['보도운용사'], 'sources': [{'publisher': '예시신문', 'title': '예시 결과',
                              'date': '2026-10-03', 'url': 'https://news.example/result'}]}}
        page = self.render([official, unconfirmed, press], reported)
        row = self.row(page, 'official')
        self.assertIn('selected-gp-gp-official.html', row)
        self.assertIn('href="https://official.example/result-official"', row)
        self.assertIn('href="https://official.example/purpose"', row)
        self.assertIn('국내 성장기업에 60% 이상 투자', row)
        self.assertIn('크레딧 부문 · 400억원', row)
        self.assertIn('성장 부문', row)
        self.assertNotIn('리그', row)
        self.assertNotIn('50억원', row)
        other = self.row(page, 'unconfirmed')
        for value in ('우선협상운용사', '보도운용사', '출처 없는 전략'):
            self.assertNotIn(value, other)
        press_row = self.row(page, 'press')
        for value in ('우선협상운용사', '출처 없는 전략', 'selected-gp-'):
            self.assertNotIn(value, press_row)
        # Press names only with the label and the article link (2026-11-12 decision).
        self.assertIn('1곳<span class="history-reported">보도 기준</span>', press_row)
        self.assertIn('<li>보도운용사</li>', press_row)
        self.assertIn('href="https://news.example/result"', press_row)
        self.assertIn('결과 보도', press_row)
        self.assertIn('<summary><h2>선정 운용사 <span>', page)
        self.assertLess(page.index('연도별'), page.index('class="institution-gps"'))

    def test_year_rows_keep_open_deadline_priority_and_escape_source_words(self):
        early = self.program('early', '접수 중', 'test', '테스트기관', '2026-11-20', event='2026-10-01')
        late = self.program('late', '접수 중', 'test', '테스트기관', '2026-12-01', event='2026-11-01')
        closed = self.program('closed', '접수 마감', 'test', '테스트기관', event='2026-11-10')
        early['display_title'] = '<script>사업</script> & 투자'
        early['primary_investment'] = {'text': '<성장> & 투자', 'source_url': 'https://official.example/purpose?a=1&b=2'}
        page = self.render([closed, late, early])
        order = [page.index(f'<tr data-program-id="{pid}"') for pid in ('early', 'late', 'closed')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(page, self.render([early, closed, late]))
        row = self.row(page, 'early')
        self.assertIn('&lt;script&gt;사업&lt;/script&gt; &amp; 투자', row)
        self.assertIn('&lt;성장&gt; &amp; 투자', row)
        self.assertNotIn('<script>', row)
        self.assertIn('접수 중', row)
        self.assertIn('11.20 마감', row)
        self.assertIn('aria-label="모집 공고 연도"', page)


    def test_year_overview_long_rosters_and_manager_ranking(self):
        a = self.selected('a', 'test', '테스트기관', '반복운용사', 'gp-repeat', event='2024-02-01')
        b = self.selected('b', 'test', '테스트기관', '반복운용사', 'gp-repeat', event='2025-02-01')
        b['selected_gps'] += [dict(b['selected_gps'][0], name=f'운용사{i}', page_key=f'gp-{i}') for i in range(5)]
        page = self.render([a, b])
        nav = page.split('aria-label="모집 공고 연도"', 1)[1].split('</nav>', 1)[0]
        self.assertIn('href="#recruitment-2025">2025년</a>', nav)
        self.assertLess(nav.index('2025년'), nav.index('2024년'))
        row = self.row(page, 'b')
        self.assertIn('6곳', row)
        self.assertIn('<summary>외 2곳</summary>', row)
        self.assertIn('운용사4', row.split('<summary>외 2곳</summary>', 1)[1])
        ranking = page.split('class="gp-rank"', 1)[1]
        self.assertLess(ranking.index('반복운용사'), ranking.index('운용사0'))
        self.assertIn('2회', ranking)

    def test_reported_roster_labelled_in_year_table_but_not_in_official_counts(self):
        official = self.selected('off', 'test', '테스트기관', '공식운용사', 'gp-off', event='2024-02-01')
        press = self.program('press', '접수 마감', 'test', '테스트기관', event='2024-03-01')
        partial = self.program('part', '접수 마감', 'test', '테스트기관', event='2023-03-01')
        none = self.program('none', '접수 마감', 'test', '테스트기관', event='2022-03-01')
        reported = {'press': ProgramListPresentation.reported(None, 'press', managers=[f'보도PE{i}' for i in range(5)]),
                    'part': ProgramListPresentation.reported(None, 'part', managers=['일부PE'], complete=False),
                    'none': ProgramListPresentation.reported(None, 'none', managers=[], stage='선정 없음'),
                    'off': ProgramListPresentation.reported(None, 'off', managers=['숨김PE'])}
        page = self.render([official, press, partial, none], reported)
        row = self.row(page, 'press')
        self.assertIn('5곳<span class="history-reported">보도 기준</span>', row)
        self.assertIn('<li>보도PE0</li>', row); self.assertIn('<summary>외 1곳</summary>', row)
        self.assertIn('href="https://news.example/1"', row); self.assertIn('딜사이트 보도', row)
        self.assertNotIn('selected-gp-', row)
        self.assertIn('확인 1곳<span class="history-reported">보도 기준</span>', self.row(page, 'part'))
        self.assertIn('선정 없음<span class="history-reported">보도 기준</span>', self.row(page, 'none'))
        self.assertNotIn('숨김PE', page)
        nav = page.split('aria-label="모집 공고 연도"', 1)[1].split('</nav>', 1)[0]
        self.assertIn('<td>1곳 · 보도 기준 5곳</td>', nav)
        self.assertIn('<td>보도 기준 1곳</td>', nav)
        ranking = page.split('class="gp-rank"', 1)[1]
        self.assertNotIn('보도PE0', ranking)


class GpIdentityAndProfileLinks(unittest.TestCase):
    """Same manager across LPs and links to the GP service's published profiles."""
    program = ProgramListPresentation.program
    selected = ProgramListPresentation.selected
    def render_with(self, programs, profiles):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder)
            build({'as_of': '2026-11-12', 'programs': programs}, out, gp_profiles=profiles)
            return {p.name: p.read_text() for p in out.glob('*.html')}

    def test_name_key_ignores_legal_form_spacing_and_spelling_variants(self):
        from services.lp.src.lp_program_service import gp_name_key
        self.assertEqual(gp_name_key('어펄마캐피탈 매니져스코리아'), gp_name_key('어펄마캐피탈매니저스코리아'))
        self.assertEqual(gp_name_key('(주)케이스톤파트너스'), gp_name_key('케이스톤파트너스 주식회사'))
        # Reviewed rename in data/gp_alias_merge_rules.csv.
        self.assertEqual(gp_name_key('우리프라이빗에퀴티'), gp_name_key('우리프라이빗에퀴티자산운용'))
        self.assertNotEqual(gp_name_key('브이아이지파트너스'), gp_name_key('브이아이지파트너스이호'))

    def test_spelling_variants_share_one_history(self):
        pages = self.render_with([
            self.selected('a1', 'kgrowth', '한국성장금융', '어펄마캐피탈 매니져스코리아', 'kg-1'),
            self.selected('b1', 'kexim', '한국수출입은행', '어펄마캐피탈매니저스코리아', 'kx-1', event='2026-10-01'),
        ], {})
        for key in ('kg-1', 'kx-1'):
            self.assertIn('선정 이력 2건', pages[f'selected-gp-{key}.html'])
        self.assertIn('선정 운용사 1곳', pages['institution-kgrowth.html'])

    def test_profile_links_by_master_id_or_exact_name(self):
        pages = self.render_with([
            self.selected('a1', 'kgrowth', '한국성장금융', '에스지프라이빗에쿼티', '138', master='138'),
            self.selected('b1', 'kexim', '한국수출입은행', '우리프라이빗에퀴티', 'kx-1'),
            self.selected('c1', 'kexim', '한국수출입은행', '공개프로필없는운용사', 'kx-2'),
        ], {'138': '에스지프라이빗에쿼티', '719': '우리프라이빗에퀴티자산운용'})
        self.assertIn('href="https://kpef-gp.vercel.app/gp-138.html">GP 프로필 보기', pages['selected-gp-138.html'])
        self.assertIn('href="https://kpef-gp.vercel.app/gp-719.html">GP 프로필 보기', pages['selected-gp-kx-1.html'])
        self.assertNotIn('GP 프로필', pages['selected-gp-kx-2.html'])
        self.assertIn('class="gp-profile" href="https://kpef-gp.vercel.app/gp-719.html"', pages['program-b1.html'])

    def test_ambiguous_profile_names_and_missing_contract_give_no_link(self):
        programs = [self.selected('a1', 'kgrowth', '한국성장금융', '같은이름', 'kg-1')]
        pages = self.render_with(copy.deepcopy(programs), {'1': '같은이름', '2': '같은 이름'})
        self.assertNotIn('GP 프로필', pages['selected-gp-kg-1.html'])
        pages = self.render_with(copy.deepcopy(programs), None)
        self.assertNotIn('GP 프로필', pages['selected-gp-kg-1.html'])

    def test_reported_managers_get_profile_links(self):
        p = self.program('r1', '접수 마감', 'sema', '과학기술인공제회', '2026-09-01', event='2026-08-14')
        p['reported_result'] = {'program_id': 'r1', 'stage': '최종 선정', 'reported_at': '2026-11-02', 'complete': True,
                                'managers': ['제네시스프라이빗에쿼티', 'BNW인베스트먼트'],
                                'sources': [{'publisher': 'X', 'title': 't', 'date': '2026-11-02', 'url': 'https://news.example/1'}]}
        pages = self.render_with([p], {'20271': '제네시스프라이빗에쿼티'})
        self.assertEqual(1, pages['program-r1.html'].count('class="gp-profile"'))


class PublicNoticeContextContract(unittest.TestCase):
    """LP -> GP contract rows: official results only, GP hydrate's row shape."""
    program = ProgramListPresentation.program
    selected = ProgramListPresentation.selected

    def test_only_official_results_with_lp_links(self):
        official = self.selected('a1', 'kgrowth', '한국성장금융', '에스지프라이빗에쿼티', '138', master='138')
        reported = self.program('r1', '접수 마감', 'sema', '과학기술인공제회', '2026-09-01')
        reported_results = {'r1': {'program_id': 'r1', 'stage': '최종 선정', 'reported_at': '2026-11-02', 'complete': True,
                                   'managers': ['보도운용사'], 'sources': [{'publisher': 'X', 'title': 't', 'date': '2026-11-02', 'url': 'https://n.example/1'}]}}
        with tempfile.TemporaryDirectory() as folder:
            result = build({'as_of': '2026-11-12', 'programs': [official, reported], 'reported_results': reported_results}, Path(folder))
        context = result['public_notice_context']
        self.assertEqual('lp-public-notice-context-v1', context['schemaVersion'])
        self.assertEqual(['a1'], [row['noticeId'] for row in context['notices']])
        row = context['notices'][0]
        self.assertEqual(['에스지프라이빗에쿼티'], row['selectedGpNames'])
        self.assertEqual('https://kpef-lp.vercel.app/program-a1.html', row['noticeUrl'])
        self.assertEqual(('kgrowth', '한국성장금융', 'final_selection', '2026-09-01'),
                         (row['lpCode'], row['lpName'], row['eventType'], row['eventDate']))


class ListSectionsForReaders(unittest.TestCase):
    """Open deadlines first, then recent activity and older history."""
    program = ProgramListPresentation.program
    selected = ProgramListPresentation.selected

    def render(self, programs, reported=None):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-13', 'programs': programs, 'reported_results': reported or {}}, Path(folder))
            return {p.name: p.read_text() for p in Path(folder).glob('*.html')}

    def test_sections_and_reported_status(self):
        shortlisted = self.program('s', '서류심사 결과', 'a', 'A', '2026-10-01', event='2026-10-20')
        shortlisted['events'].append({'date': '2026-10-28', 'type': '서류심사 결과', 'title': 'r', 'url': 'https://official.example/s2'})
        shortlisted['shortlisted_gps'] = ['가', '나', '다']
        reported = self.program('r', '접수 마감', 'b', 'B', '2026-09-01', event='2026-08-14')
        result = {'r': {'program_id': 'r', 'stage': '최종 선정', 'reported_at': '2026-11-02', 'complete': True,
                        'managers': ['X'], 'sources': [{'publisher': 'P', 'title': 't', 'date': '2026-11-02', 'url': 'https://n.example/1'}]}}
        pages = self.render([
            shortlisted, reported, self.selected('d', 'c', 'C', 'GP', 'k1'),
            self.program('open-late', '접수 중', 'c', 'C', '2026-11-30', event='2026-11-12'),
            self.program('open-soon', '접수 중', 'a', 'A', '2026-11-16', event='2026-11-01'),
            self.program('closed', '접수 중', 'b', 'B', '2026-11-11', event='2026-10-01'),
            self.program('old', '모집 공고', 'e', 'E', event='2024-12-20'),
        ], result)
        index = pages['index.html']
        order = [index.index(t) for t in ('>접수 중 <', 'program-open-soon.html', 'program-open-late.html',
                                         '>최근 공고·결과 <', 'program-closed.html', 'program-r.html', 'program-s.html',
                                         '>지난 공고·결과 <', 'program-d.html', 'program-old.html')]
        self.assertEqual(order, sorted(order))
        self.assertIn('data-status="결과 보도"', index)
        self.assertIn('11.11 마감', index)
        self.assertIn('10.28 1차 심사 결과 · 3개사', index)
        self.assertNotIn('data-lp-dday="2026-11-11"', index)


class DeadlineCalendarAndNewNotice(unittest.TestCase):
    """Readers can put an open deadline in their own calendar and spot new notices."""
    program = ProgramListPresentation.program

    def render(self, programs):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-13', 'programs': programs}, Path(folder))
            return {p.name: p.read_text() for p in Path(folder).glob('*.html')}

    def test_open_program_gets_calendar_links(self):
        from urllib.parse import unquote
        pages = self.render([self.program('open', '접수 중', 'b', 'B', '2026-11-16T15:00:00+09:00', event='2026-10-26'),
                             self.program('closed', '접수 마감', 'c', 'C', '2026-11-01', event='2026-10-01')])
        detail = pages['program-open.html']
        self.assertIn('data-lp-calendar-until="2026-11-16"', detail)
        self.assertIn('접수 마감 11월 16일 15:00', detail)
        self.assertIn('https://calendar.google.com/calendar/render?action=TEMPLATE', detail)
        # 15:00 KST deadline: the event is 05:00-06:00 UTC on the deadline day.
        self.assertIn('dates=20261116T050000Z%2F20261116T060000Z', detail)
        ics = unquote(detail.split('href="data:text/calendar;charset=utf-8,', 1)[1].split('"', 1)[0])
        lines = ics.split('\r\n')
        self.assertEqual(lines[0], 'BEGIN:VCALENDAR')
        self.assertIn('DTEND:20261116T060000Z', lines)
        self.assertIn('TRIGGER:-P1D', lines)
        self.assertTrue(all(len(line.encode('utf-8')) <= 75 for line in lines))
        self.assertNotIn('data-lp-calendar-until="', pages['program-closed.html'])

    def test_date_only_deadline_is_all_day_and_past_deadline_has_none(self):
        from services.lp.src.lp_calendar import deadline_calendar_block
        p = self.program('d', '접수 중', 'b', 'B', '2026-11-20', event='2026-11-01')
        block = deadline_calendar_block(p, '2026-11-13')
        self.assertIn('dates=20261120%2F20261121', block)
        self.assertIn('DTSTART%3BVALUE%3DDATE%3A20261120', block)
        self.assertEqual(deadline_calendar_block(p, '2026-11-21'), '')

    def test_new_notice_mark_for_one_week(self):
        pages = self.render([self.program('fresh', '접수 중', 'b', 'B', '2026-11-30', event='2026-11-10'),
                             self.program('week', '모집 공고', 'c', 'C', event='2026-11-06'),
                             self.program('older', '접수 중', 'd', 'D', '2026-11-30', event='2026-10-20')])
        index = pages['index.html']
        self.assertIn('data-lp-new-until="2026-11-17">새 공고</span>', index)
        self.assertNotIn('data-lp-new-until="2026-11-13"', index)
        self.assertEqual(index.count('data-lp-new-until="'), 1)


class InstitutionTiles(unittest.TestCase):
    """Institutions get the shared 40px logo circle: the stored symbol, else the short name in the same circle."""
    program = ProgramListPresentation.program

    def test_tiles(self):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-13', 'programs': [
                self.program('a', '접수 중', 'kdb', '한국산업은행', '2026-11-30'),
                self.program('b', '접수 중', 'koreapost', '우정사업본부', '2026-11-30'),
            ]}, Path(folder))
            index = (Path(folder) / 'index.html').read_text()
            directory = (Path(folder) / 'institution-directory.html').read_text()
        # Logos are stored in the repository and embedded once per page as CSS (no hotlinking).
        self.assertIn('<span class="kpef-logo" aria-hidden="true"><i class="lp-logo-img" data-logo="kdb"></i>', index)
        self.assertIn('.lp-logo-img[data-logo="kdb"]{background-image:url(data:image/png;base64,', index)
        self.assertEqual(index.count('[data-logo="kdb"]{background-image'), 1)
        self.assertNotIn('kdb.co.kr', index)
        self.assertIn('data-logo="koreapost"></i><span class="kpef-logo-mono">우본</span></span>', index)
        # No square tiles or colour tints: the circle comes from the shared sheet.
        self.assertNotIn('lp-mark', index)
        self.assertNotIn('data-tone', index)
        self.assertIn('<span class="kpef-logo-mono">우본</span>', directory)

    def test_institution_without_a_stored_logo_gets_a_lettered_tile(self):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-13', 'programs': [self.program('a', '접수 중', 'kexim_test', '시험기관', '2026-11-30')]}, Path(folder))
            index = (Path(folder) / 'index.html').read_text()
        self.assertIn('<span class="kpef-logo mono" aria-hidden="true"><span class="kpef-logo-mono">시험</span></span>', index)
        self.assertNotIn('background-image:url(data:', index)

    def test_every_stored_logo_is_a_small_square_png(self):
        import struct
        from services.lp.src.lp_program_service import LOGO_DIR
        for path in LOGO_DIR.glob('*.png'):
            data = path.read_bytes()
            self.assertEqual(data[:8], b'\x89PNG\r\n\x1a\n', path.name)
            width, height = struct.unpack('>II', data[16:24])
            self.assertEqual((width, height), (64, 64), path.name)
            self.assertLess(len(data), 8000, path.name)

    def test_institution_page_header(self):
        with tempfile.TemporaryDirectory() as folder:
            build({'as_of': '2026-11-13', 'programs': [
                self.program('a', '접수 중', 'koreapost', '우정사업본부', '2026-11-30'),
                self.program('b', '접수 중', 'unknown_lp', '어느재단', '2026-11-30'),
            ]}, Path(folder))
            page = (Path(folder) / 'institution-koreapost.html').read_text()
            unknown = (Path(folder) / 'institution-unknown_lp.html').read_text()
        self.assertIn('<header class="institution-header"><span class="kpef-logo" aria-hidden="true"><i class="lp-logo-img" data-logo="koreapost">', page)
        self.assertIn('<p class="kpef-detail-sub institution-kind">공공기금</p><h1 class="kpef-detail-title">우정사업본부</h1>', page)
        # Counts sit in the shared figures block, not in a sentence that repeats them.
        self.assertIn('<div class="kpef-figure"><dt>출자사업</dt><dd>1건</dd></div><div class="kpef-figure"><dt>진행 중</dt><dd>1건</dd></div>', page)
        self.assertIn('href="https://www.koreapost.go.kr" target="_blank" rel="noopener noreferrer">공식 홈페이지 ↗</a>', page)
        # An institution missing from the master still gets a clean header without type or links.
        self.assertIn('<div class="institution-heading"><h1 class="kpef-detail-title">어느재단</h1>', unknown)
        self.assertNotIn('<div class="institution-links">', unknown)


class ListAmountFallback(unittest.TestCase):
    program = ProgramListPresentation.program

    def test_per_fund_amount_shown_when_no_total(self):
        with tempfile.TemporaryDirectory() as folder:
            p = {**self.program('cu', '접수 마감', 'cu', '신협중앙회', '2025-07-22'),
                 'per_fund_amount_krw': 50_000_000_000, 'per_fund_qualifier': '이내'}
            build({'as_of': '2026-11-13', 'programs': [p]}, Path(folder))
            index = (Path(folder) / 'index.html').read_text()
        self.assertIn('<span>펀드당 500억원 이내</span>', index)


class ReportedResultFile(unittest.TestCase):
    def test_repository_file_is_valid_and_sourced(self):
        import json
        from services.lp.src.lp_reported_results import validate_result, DEFAULT_PATH
        data = json.loads(DEFAULT_PATH.read_text())
        ids = [validate_result(r)['program_id'] for r in data['results']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_loader_skips_unknown_invalid_and_official(self):
        import json
        from services.lp.src.lp_reported_results import load_reported_results
        good = {'program_id': 'a', 'stage': '최종 선정', 'reported_at': '2026-10-15', 'complete': True, 'managers': ['X'],
                'sources': [{'publisher': 'P', 'title': 'T', 'date': '2026-10-15', 'url': 'https://n.example/'}]}
        entries = [good, {**good, 'program_id': 'b'}, {**good, 'program_id': 'zz'},
                   {**good, 'program_id': 'c', 'sources': [{**good['sources'][0], 'url': 'http://insecure'}]},
                   {**good, 'program_id': 'd', 'stage': '선정 없음'}]
        programs = [{'id': 'a'}, {'id': 'b', 'selected_gps': [{'name': 'Y'}]}, {'id': 'c'}, {'id': 'd'}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'r.json'; path.write_text(json.dumps({'results': entries}))
            results, holds = load_reported_results(programs, path)
        self.assertEqual(list(results), ['a'])
        self.assertEqual({h['program_id'] for h in holds}, {'b', 'zz', 'c', 'd'})

