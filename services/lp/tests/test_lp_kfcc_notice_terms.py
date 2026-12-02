import copy
import unittest
from services.lp.src.lp_institution_notice_terms import extract_terms
from services.lp.src.lp_kfcc_notice_terms import allocation
from services.lp.src.lp_notice_publication import _scope

BODY = '''1. PE 부문선정개요
구분\t구분\t전략\t세부전략\t선정수\t총위탁금액\t운용사별 위탁금액
국 내\tPE\tSpecial Situation\t특수상황 전략에 50% 이상 투자\t2개사\t1,200억원\t500~700억원
국 내\tPE\tBuyout, Growth\tBuyout 또는 Growth Capital 50% 이상 투자\t8개사\t3,200억원\t300~500억원
1-1. 선정 기준
운용 방식\t위탁펀드형 대체투자 (블라인드형)
선정 방식\t공개모집을 통한 경쟁방식
선정 대상\t기관전용 사모 집합투자기구
2. VC 부문 선정 개요
구분\t구분\t세부전략\t선정수\t총위탁금액\t운용사별 위탁금액
국 내\tPE\t벤처기업\t2개사\t600억원\t200~300억원
3. 추진일정
② 1차심사\t5월 2주 ~ 5월 4주\t심사
③ 2차심사\t5월 4주 ~ 6월 1주\t심사
④ 현장실사\t6월 1주 ~ 2주\t심사
⑤ 최종선정\t6월 3주 ~ 4주\t심사
접수기한 : 2025년 05월 14일 14시까지'''

BODY_2024 = """1. 선정 개요
구분\t구분\t전략\t세부 전략\t선정수\t총위탁금액\t펀드별 최소결성규모
국내\tCredit\tMezzanine\t메자닌 전략에 80% 이상 투자\t5개사\t4,000억원 이하\t4,000억원 이상
국내\tEquity\tBuyouy, Growth\t중소·중견기업에 대한 Buyout 50%이상 투자 (그 외 Growth Capital 투자)\t2개사\t1,000억원 이하\t3,000억원 이상
2. 지원 자격
- 첨부 파일을 참조하시기 바랍니다.
4. 제안서 양식 및 접수 방법(첨부 서식 참조)
- 접수기간 : 2024년 9월 2일(월) ~ 9월 13일(금) 14:00"""
ATTACHMENT_2024 = """1. 선정 개요
국 내
Credit
Mezzanine
5개사
4,000억원
이하
4,000억원
이상
Equity
Buyout,
Growth
중소·중견기업에 대한 Buyout 50%
이상 투자 (그 외 Growth Capital 투자)
2개사
1,000억원
이하
3,000억원
이상
운용 방식
위탁펀드형 대체투자 (블라인드형)
선정 방식
일괄방식 (공개모집을 통한 경쟁방식)
선정 대상
자본시장과 금융투자업에 관한 법률」에 따른 기관전용 사모 집합투자기구 
(단, 창업·벤처전문 사모집합투자기구는 제외)
② 1차 심사 
9월 2주~9월 4주
⑤ 최종 선정
10월 4주~10월 5주
□ 접수기한 : 2024년 09월 13일 14시 까지"""
ATT_URL = 'https://www.kfcc.co.kr/upload/neoboard/A01/2024.hwp'


class KfccTermsTests(unittest.TestCase):
    def notice(self, body=BODY):
        return {'institution_id': 'kfcc', 'source_channel': 'institution_board',
                'url': 'https://www.kfcc.co.kr/mgNotice/mgNoticeDetail.do?no=1',
                'title': '2025년 위탁펀드형 대체투자 운용사 선정 공고', 'date': '2025-04-30',
                'body': body, 'sha256': 'a'*64, 'attachment_texts': {}}

    def test_vc_typo_is_excluded_by_section_and_ranges_are_preserved(self):
        n = self.notice()
        self.assertEqual(_scope(n), 'mixed_pe_blind')
        result = extract_terms(n)
        self.assertEqual(result['commitment_amount_krw'], 440_000_000_000)
        self.assertEqual(result['manager_count'], 10)
        self.assertEqual(result['segments'][0]['per_fund_min_krw'], 50_000_000_000)
        self.assertEqual(result['segments'][1]['per_fund_max_krw'], 50_000_000_000)
        self.assertEqual(result['deadline'], '2025-05-14T14:00:00+09:00')
        self.assertNotIn('벤처기업', result['primary_investment']['text'])

    def test_week_windows_never_become_invented_calendar_days(self):
        result = extract_terms(self.notice())
        stages = result['planned_schedule']
        self.assertEqual(len(stages), 4)
        self.assertEqual(stages[1]['date'], '2025-05')
        self.assertEqual(stages[1]['end_date'], '2025-06')
        self.assertEqual(stages[1]['date_label'], '5월 4주 ~ 6월 1주')
        self.assertTrue(all(s['status']=='planned' for s in stages))

    def test_credit_missing_blind_or_missing_boundary_cannot_qualify(self):
        for body in (BODY.replace('Special Situation','Credit'), BODY.replace('블라인드형','일반형'),
                     BODY.replace('2. VC 부문 선정 개요','기타'), BODY.replace('국 내\tPE','해외\tPE')):
            self.assertIsNone(allocation(self.notice(body)))
            self.assertEqual(_scope(self.notice(body)), 'unknown')

    def test_forged_columns_or_unreconciled_manager_range_fail(self):
        for body in (BODY.replace('1,200억원','9,000억원'), BODY.replace('2개사\t1,200','x개사\t1,200')):
            with self.assertRaises(ValueError):
                allocation(self.notice(body))

    def test_identity_and_format_are_independent_of_specific_notice_id(self):
        n=self.notice()
        changed=copy.deepcopy(n); changed['url']=n['url'].replace('no=1','no=98765')
        self.assertEqual(allocation(n)['commitment_amount_krw'], allocation(changed)['commitment_amount_krw'])
        changed['institution_id']='ibk'
        self.assertIsNone(allocation(changed))

    def notice_2024(self, body=BODY_2024, attachment=ATTACHMENT_2024, name='붙임1. 2024년 대체투자 공고(안).hwp'):
        n = self.notice(body)
        n.update({'title': '2024년 새마을금고중앙회 위탁펀드형 대체투자 운용사 선정 공고', 'date': '2024-08-30',
                  'attachment_texts': {ATT_URL: attachment}, 'attachment_hashes': {ATT_URL: 'b'*64},
                  'attachments': [{'name': name, 'url': ATT_URL}]})
        return n

    def test_2024_equity_row_is_the_only_pe_allocation(self):
        n = self.notice_2024()
        self.assertEqual(_scope(n), 'mixed_pe_blind')
        result = extract_terms(n)
        self.assertEqual(result['commitment_amount_krw'], 100_000_000_000)
        self.assertEqual(result['commitment_label'], '1,000억원 이내')
        self.assertEqual(result['manager_count'], 2)
        self.assertEqual(result['amount_scope'], 'pe_only')
        self.assertEqual(result['fund_target_label'], '최소 3,000억원 (펀드별)')
        self.assertEqual([s['name'] for s in result['segments']], ['Buyout, Growth'])
        self.assertNotIn('메자닌', result['primary_investment']['text'])
        self.assertEqual(result['deadline'], '2024-09-13T14:00:00+09:00')
        self.assertEqual([(s['date'], s['end_date']) for s in result['planned_schedule']], [('2024-09', '2024-09'), ('2024-10', '2024-10')])
        self.assertEqual(result['planned_schedule'][0]['source_url'], ATT_URL)

    def test_2024_requires_the_attachment_to_confirm_blind_pef_and_the_same_row(self):
        for attachment in (ATTACHMENT_2024.replace('블라인드형', '프로젝트형'),
                           ATTACHMENT_2024.replace('기관전용 사모', '벤처투자'),
                           ATTACHMENT_2024.replace('2개사\n1,000억원', '3개사\n1,000억원'),
                           ATTACHMENT_2024.replace('(단, 창업·벤처전문 사모집합투자기구는 제외)', '')):
            self.assertIsNone(allocation(self.notice_2024(attachment=attachment)))
        self.assertIsNone(allocation(self.notice_2024(name='붙임2. 제안서 양식.hwp')))
        unhashed = self.notice_2024(); unhashed['attachment_hashes'] = {}
        self.assertIsNone(allocation(unhashed))

    def test_2024_rejects_other_rows_or_strategies(self):
        for body in (BODY_2024.replace('국내\tEquity', '해외\tEquity'), BODY_2024.replace('Buyouy, Growth', 'Venture'),
                     BODY_2024.replace('국내\tCredit', '국내\tVC'), BODY_2024.replace('국내\tEquity\tBuyouy', '국내\tCredit\tBuyouy')):
            self.assertIsNone(allocation(self.notice_2024(body=body)))
        with self.assertRaises(ValueError):
            allocation(self.notice_2024(body=BODY_2024.replace('1,000억원 이하\t3,000', '9,000억원 이하\t3,000')))


if __name__ == '__main__':
    unittest.main()
