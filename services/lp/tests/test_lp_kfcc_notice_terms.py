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

ATTACHMENT_2020 = '2020년도\n새마을금고 중앙회 위탁펀드형 대체투자 운용사 선정 공고\n- 대체투자본부 기업금융부 -\n2020. 9. \nⅠ\n 선정 개요\n 1. 일괄 선정 개요\n구 분\n선정규모\n운용사 수 \n내 용(대상)\nA타입\n2,000억원\n내외\n3개\n 펀드 결성 규모 5천억원 이상\nB타입\n1,000억원\n내외\n3개\n 펀드 결성 규모 2천억원 이상 ~\n                5천억원 미만\n계\n3,000억원\n이내\n6개\n *1. A타입과 B타입에서 선정된 펀드의 결성 규모 대비 약 10%~20% 내외로 약정 예정\n *2. 운용사 간 경쟁상황, 출자조건, 적격성 여부 등을 검토 하여 본회 필요시  \n    선정 운용사 수는 타입별 3개 미만이 될 수 있음\nⅡ\n 공통 기준\n구     분\n세    부    내    용\n펀드운용방식\n ○ 블라인드형\n선정방식\n ○ 공개모집을 통한 경쟁방식으로 선정\n납입방식\n ○ 캐피탈 콜(Capital Call) \n신청자격 \n ○ 사무소의 소재지가 국내인 운용사\n ○ 관련법상 집합투자기구의 업무집행사원의 결격 사유가 없는 자\n ○ 최근 3년 내 금융감독기관으로부터 기관경고 이상의 제재를 받은\n    사실이 없는 기관\n ○ 부동산 및 SOC(사회간접자본) 부문 운용사 신청 불가\n ○ 위탁운용사 자격기준 충족한 운용사(운용사 요건 또는 핵심운용인력요건)\n    - 첨부 Excel 파일 sheet 2. 운용사 지원자격 서식 확인\n ○ 본회 내부 규정상 거래 제한 등의 결격 사항이 없는 운용사\n결성시한\n ○ 본회의 운용사 선정통보일 기준 익년 상반기 내 펀드 등록 완료\n   ※ 본회와 협의하여 연장 가능\n지원타입 \n ○ 운용사가 자율 지원하되 각 타입별 중복 신청 불가\n출자조건\n선정 대상\n“자본시장과 금융투자업에 관한 법”에 의한 경영참여형\n 사모집합투자기구(PEF)를 운용할 수 있는 업무집행사원\n - 창업·벤처전문 경영참여형사모집합투자기구(PEF) 운용사 제외\n이외 조건\n펀드만기 / 투자기간 / 관리·성과보수율 / 운용사\n출자비율 등 자율 제안, 본회 내부 기준에 따라 평가시 반영\n - 출자조건의 변경 필요시 적정성 검토 후 내부 협의 통해\n   변경 가능\nⅢ\n 선정절차 및 일정\n   □ 선정 절차 \n       ○ 제안서 제출 → 1차평가(정량/ 정성) → 2차평가(구술) → 운용사실사\n           →  최종선정\n   □ 선정 일정\n일         정\n내            용\n비          고\n2020년 9월  8일\n‧ 위탁펀드형  위탁운용사 선정 공고\n‧ 본회 홈페이지 공고\n2020년 9월 18일\n‧ 제안서 접수 마감\n‧ 오후 3시까지 제한\n2020년 9월  중\n‧ 1차 평가 및 2차 평가대상 선정\n‧ 대상자 개별 통보\n2020년 10월  초\n‧ 2차 평가(구술) 및 현장 실사  \n2020년 10월  중\n‧ 위탁운용사 최종 선정\n‧ 개별 통보\n *1. 일정은 업무진행 상황에 따라 변동될 수 있음\n *2. 단계별 선정결과 등은 해당 운용사에 개별 통보될 예정임\nⅣ\n 제안 양식 및 접수 방법\n구분\n내          용\n제안 양식\n ○ 별첨 (EXCEL 파일) 참조\n접수 방법\n ○ 9월 18일(금) 오후 3시까지 접수처로 제출서류 등 일괄 제출\n   ※ 기한 엄수 (기한 내 미제출 시에는 접수 불가)\n접수처\n ○ 새마을금고 중앙회 대체투자본부 기업금융부 2팀\n   ※  서울시 강남구 봉은사로 114길 20(삼성동 164번지) \n      새마을금고 중앙회 9층 기업금융부 2팀\nⅥ\n 기타사항\n   □ 제안서의 제반 내용은 제안한대로 수행하여야 함\n   □ 사실과 다른 제안내용이나 고의적인 오류 등의 허위사실 기재 시 평가대상에서\n      제외되며, 선정 이후에도 선정 취소 가능함\n   □ 제출자료 미비 또는 제출자료 간 불일치시 추가자료 제출을 요구할 수 있으며,\n      불성실 제출자료는 평가대상에서 제외될 수 있음'
ATT_2020 = 'https://www.kfcc.co.kr/upload/neoboard/A01/2020.hwp'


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

    def notice_2020(self, attachment=None, name='1. 2020년도 국내 위탁펀드형 대체투자 운용사 모집 공고_1.hwp'):
        n = self.notice('2020년도 새마을금고중앙회 위탁펀드형 대체투자 운용사 선정계획을 첨부와 같이 공고합니다.')
        n.update({'title': '새마을금고 중앙회 위탁펀드형 대체투자 운용사 선정 공고', 'date': '2020-09-07',
                  'attachment_texts': {ATT_2020: ATTACHMENT_2020 if attachment is None else attachment},
                  'attachment_hashes': {ATT_2020: 'c'*64}, 'attachments': [{'name': name, 'url': ATT_2020}]})
        return n

    def test_2020_lead_attachment_types_add_up_and_are_pe_only(self):
        n = self.notice_2020()
        self.assertEqual(_scope(n), 'mixed_pe_blind')
        result = extract_terms(n)
        self.assertEqual(result['commitment_amount_krw'], 300_000_000_000)
        self.assertEqual(result['commitment_label'], '3,000억원 이내')
        self.assertEqual(result['manager_count'], 6)
        self.assertEqual(result['amount_scope'], 'pe_only')
        self.assertEqual([(s['amount_krw'], s['manager_count']) for s in result['segments']],
                         [(200_000_000_000, 3), (100_000_000_000, 3)])
        self.assertEqual(result['deadline'], '2020-09-18T15:00:00+09:00')
        self.assertEqual([s['date_label'] for s in result['planned_schedule']], ['9월 중', '10월 초', '10월 중'])

    def test_2020_requires_pef_blind_domestic_terms_and_reconciled_totals(self):
        for broken in (ATTACHMENT_2020.replace('블라인드형', '프로젝트형'),
                       ATTACHMENT_2020.replace('운용사 제외', '운용사 포함'),
                       ATTACHMENT_2020.replace('소재지가 국내인', '소재지가 해외인'),
                       ATTACHMENT_2020.replace('업무집행사원\n', '업무집행사원 및 신기술사업투자조합\n', 1)):
            self.assertIsNone(allocation(self.notice_2020(broken)))
        self.assertIsNone(allocation(self.notice_2020(name='2. 제출 서류 안내 및 지원 서식.hwp')))
        body_only = self.notice_2020(); body_only['body'] = '공고합니다.'
        self.assertIsNone(allocation(body_only))
        with self.assertRaises(ValueError):
            allocation(self.notice_2020(ATTACHMENT_2020.replace('계\n3,000억원', '계\n4,000억원')))

    def test_2024_equity_row_is_the_only_pe_allocation(self):
        n = self.notice_2024()
        self.assertEqual(_scope(n), 'mixed_pe_blind')
        result = extract_terms(n)
        self.assertEqual(result['commitment_amount_krw'], 100_000_000_000)
        # The table's own word (12/31): '1,000억원 이하', not 이내.
        self.assertEqual(result['commitment_label'], '1,000억원 이하')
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
