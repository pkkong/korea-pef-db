"""Guard the 2023 second Growth Support call, its reannouncement and result tables."""

from datetime import date
import unittest

from services.lp.src import lp_kdb_growth_support_2023_second as growth


def call_fixture(role):
    label, visual = {'recruitment': ('일반 대형', '대형\n700\n100\n16.0%\n2,500\n2\n5,000\n일반\n자산'),
                     'reannouncement': ('매칭', '700\n100\n16.0%\n2,500\n2\n5,000\n매칭\n자산')}[role]
    day = {'recruitment': '2023년 9월 25일(월)', 'reannouncement': '○\n2023년 10월 23일(월)'}[role]
    text = ('정책출자자 합 계정부재정 재정모펀드( ) 한국산업은행\n700 100 800\n'
            f'성장지원\n{label} 700 100 16.0% 2,500 2 5,000 신한\n자산\n'
            '기관전용사모집합투자기구 신기술사업투자조합 벤처투자조합')
    pages = [
        {'text': ('정책출자자 위탁운용금액 : 총 800억원 이내\n정부재정(재정모펀드)\n한국산업은행\n합계\n금\n액\n'
                  '700\n100\n800\n출자계획 (기업투자 블라인드펀드)\n성장지원\n신한\n분 야 별\n' + visual + '\n'
                  '성장지원펀드와 혁신산업펀드 간 중복지원은 허용하지 않음\n접수일시\n' + day + ' 10:00 ~ 15:00')},
        {'text': ('「자본시장과금융투자업에관한법률』에 의한 기관전용사모집합투자기구"\n* 경영참여 목적에 한함\n'
                  '신기술사업투자조합\n벤처투자조합\n공동운용(Co-GP) 제안은 허용하지 않음')},
        {'text': ('나. 주요 출자조건\n성장지원 매칭\n주 목적\n정책출자금액의 2배 이상을 창업 후 3년 이상 경과하고 투자 전 기업\n'
                  '투자비율\n가치가 500억원 이상인 중소 • 중견기업에 투자')},
    ]
    return text, pages


TABLES = {
    'intake': ('성장지원 \n일반 대형 / (2)\n2,500\n총 ( 5,000) 3\n프라이빗에쿼티IMM \n가람 파트너스\n나래프라이빗에쿼티\n'),
    'applications': ('성장지원 \n일반/대형 \n(2) \n2,500 \n(총 5,000) \n3 \nIMM 프라이빗에쿼티 \n가람 파트너스 \n나래프라이빗에쿼티 \n'),
    'screening': ('성장지원 \n일반/대형 \n(2) \n2,500 \n(총 5,000) \n3 \nIMM 프라이빗에쿼티 \n가람 파트너스 \n나래프라이빗에쿼티 \n'),
    'selection': ('성장지원 \n매칭(2)\n2,500\n총 ( 5,000)\n프라이빗에쿼티IMM \n신한자산운용\n가람 파트너스\n'),
}


class GrowthSupportSecondTests(unittest.TestCase):
    def test_both_calls_must_show_the_same_offer_and_their_own_deadline(self):
        first = growth._call_terms('recruitment', *call_fixture('recruitment'))
        again = growth._call_terms('reannouncement', *call_fixture('reannouncement'))
        self.assertEqual(first[0], again[0])
        self.assertEqual(first[0]['duty'], (2, 3, 500))
        self.assertEqual((first[1], again[1]), ((date(2023, 9, 25), '15:00'), (date(2023, 10, 23), '15:00')))
        # pypdf 6.10 glues the cells without spaces; the same values must still be read.
        glued = call_fixture('recruitment')[0].replace('한국산업은행\n700', '한국산업은행700').replace(
            '성장지원\n일반 대형 700', '성장지원일반대형 700').replace('5,000 신한\n자산', '5,000신한자산')
        self.assertEqual(growth._call_terms('recruitment', glued, call_fixture('recruitment')[1]), first)
        text, pages = call_fixture('reannouncement')
        for revised in (
            (text.replace('700 100 16.0%', '600 200 16.0%'), pages),
            (text, [dict(text=pages[0]['text'].replace('23일(월)', '23일(화)')), *pages[1:]]),
            (text, [pages[0], dict(text=pages[1]['text'].replace('경영참여', '시장매매')), pages[2]]),
            (text, [*pages[:2], dict(text=pages[2]['text'].replace('성장지원 매칭', '혁신산업 일반'))]),
            (text, [dict(text=pages[0]['text'].replace('5,000\n매칭', '5,000\n일반')), *pages[1:]]),
        ):
            with self.assertRaises(ValueError):
                growth._call_terms('reannouncement', *revised)

    def test_rosters_keep_one_track_and_expand_only_the_reordered_latin_name(self):
        terms = growth._call_terms('reannouncement', *call_fixture('reannouncement'))[0]
        applied, screened, selected = growth._rosters(TABLES, terms)
        self.assertEqual(applied, ['IMM프라이빗에쿼티', '가람파트너스', '나래프라이빗에쿼티'])
        self.assertEqual(screened, applied)
        self.assertEqual(selected, ['IMM프라이빗에쿼티', '가람파트너스'])
        for role, text in (
            ('selection', TABLES['selection'].replace('신한자산운용', '산업은행')),
            ('selection', TABLES['selection'].replace('가람 파트너스', '다른파트너스')),
            ('selection', TABLES['selection'].replace('매칭(2)', '매칭(3)')),
            ('intake', TABLES['intake'].replace('나래프라이빗에쿼티', '다른프라이빗에쿼티')),
            ('screening', TABLES['screening'].replace('2,500', '2,000')),
        ):
            with self.assertRaises(ValueError):
                growth._rosters({**TABLES, role: text}, terms)
        # Without the Latin-first spelling in the later tables there is no expansion.
        later = {k: v.replace('IMM 프라이빗에쿼티', '다른 프라이빗에쿼티') for k, v in TABLES.items()}
        with self.assertRaises(ValueError):
            growth._rosters(later, terms)


if __name__ == '__main__':
    unittest.main()
