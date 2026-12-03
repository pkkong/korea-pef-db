"""Generic result-roster readers on verbatim official result texts (2026 KDB 국민성장 정책성, 성장금융 IBK 생산적금융)."""

import unittest

from services.lp.src import lp_result_tables as tables
from services.lp.src.lp_notice_publication import GP_SUFFIX_WORDS, split_glued_names

# Text extracted from the KDB result PDFs of 2026-05-27 and 2026-07-13, as stored by the daily collector.
KDB_FIRST = '< 국민성장펀드(간접투자분야) 정책성펀드2026년 1차 위탁운용사 선정 결과 >(2026.5.27) (단위 : 개, 억원)지원분야(운용사 수)펀드규모선정 운용사명 (가나다순)도전(2)750(총 1,500)삼호그린인베스트먼트에이스톤벤처스소형(2)1,000(총 2,000)아주아이비투자파라투스인베스트먼트대형(2)5,000(총 10,000)스카이레이크에쿼티파트너스에이티넘인베스트먼트코스닥(1)1,500(총 1,500)미래에셋벤처투자/브레인자산운용 (Co-GP)M&A(1)3,000(총 3,000)웰투시인베스트먼트AI·반도체중형(2)2,000(총 4,000)대신프라이빗에쿼티인터베스트프로젝트(위탁)(1)2,400키움프라이빗에쿼티'
KDB_SECOND = '< 국민성장펀드(간접투자분야) 정책성펀드2026년 2차 위탁운용사 선정 결과 >(2026. 7. 13) (단위 : 개, 억원)지원분야(운용사 수) 펀드규모선정 운용사명 (가나다순)\n중형(3)2,000~4,000(총 8,000)도미누스에쿼티파트너스우리벤처파트너스한국투자파트너스스케일업(1)5,000스틱인베스트먼트AI·반도체-소형(1)1,000에스엘인베스트먼트지역전용(2)500~1,000(총 2,000)에스비아이인베스트먼트케이비증권 / 에코프로파트너스(Co-GP)'
# Body of 성장금융 notice 1142 (2026-11-27).
IBK_RESULT = '「IBK 생산적금융펀드 1호」 일반매칭 위탁운용사 선정 결과\nㅇ 중형리그(5개사) - 운용사명(가나다순)\n- 그래비티벤처스-케이기술투자\n- 대덕벤처파트너스\n- 에스앤에스인베스트먼트\n- 유일기술투자\n- 플래티넘기술투자\nㅇ 소형리그(5개사) - 운용사명(가나다순)\n- 엑스퀘어드\n- 오엔벤처투자\n- 제이케이피파트너스\n- 케이유니콘인베스트먼트\n- 플럭스벤처스\n문의 : 한국성장금융 투자운용2팀(02-2090-9165)'


def reader(known=frozenset()):
    return lambda text: split_glued_names(text, known)


class ResultTableTests(unittest.TestCase):
    def test_kdb_size_table_reads_every_league_with_its_count(self):
        second = tables.size_table_roster(KDB_SECOND, reader(), GP_SUFFIX_WORDS)
        self.assertEqual(second, [('중형', ['도미누스에쿼티파트너스', '우리벤처파트너스', '한국투자파트너스']),
                                  ('스케일업', ['스틱인베스트먼트']), ('AI·반도체-소형', ['에스엘인베스트먼트']),
                                  ('지역전용', ['에스비아이인베스트먼트', '케이비증권/에코프로파트너스'])])
        first = tables.size_table_roster(KDB_FIRST, reader({'인터베스트'}), GP_SUFFIX_WORDS)
        self.assertEqual([len(names) for _, names in first], [2, 2, 2, 1, 1, 2, 1])
        self.assertEqual(first[5], ('AI·반도체중형', ['대신프라이빗에쿼티', '인터베스트']))

    def test_kdb_size_table_holds_when_a_name_is_not_uniquely_readable(self):
        # '인터베스트' has no manager-name ending; without a published match the table is held.
        self.assertIsNone(tables.size_table_roster(KDB_FIRST, reader(), GP_SUFFIX_WORDS))
        self.assertIsNone(tables.size_table_roster(KDB_SECOND.replace('중형(3)', '중형(4)'), reader(), GP_SUFFIX_WORDS))

    def test_league_list_body(self):
        rosters = tables.league_list_roster(IBK_RESULT)
        self.assertEqual([(label, len(names)) for label, names in rosters], [('중형리그', 5), ('소형리그', 5)])
        self.assertEqual(rosters[0][1][0], '그래비티벤처스-케이기술투자')
        self.assertIsNone(tables.league_list_roster(IBK_RESULT.replace('(5개사)', '(4개사)', 1)))


class GrowthFinanceRosterTests(unittest.TestCase):
    def program(self, segments):
        return {'id': 'kgrowth-2026-ibk-productive-1-general', 'institution_id': 'kgrowth', 'status': '선정 결과 발표',
                'asset_scope': '기관전용·창업벤처전문 사모펀드·벤처·신기술조합', 'selected_gps': [], 'segments': segments}

    def result(self, body):
        return {'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=1142&str_type=1&tab=1',
                'title': '【선정결과】「IBK 생산적금융펀드 1호」일반매칭 위탁운용사 선정 결과', 'body': body,
                'date': '2026-11-27', 'institution_id': 'kgrowth'}

    def test_multi_league_result_must_match_the_recruitment_segments(self):
        from services.lp.src import lp_notice_publication as pub
        segments = [{'name': '소형', 'manager_count': 5}, {'name': '중형', 'manager_count': 5}]
        p, holds = self.program(segments), []
        pub._attach_result_roster(p, [self.result(IBK_RESULT)], holds)
        self.assertEqual(len(p['selected_gps']), 10)
        self.assertEqual(p['gp_tracks']['그래비티벤처스-케이기술투자'], '중형')
        self.assertEqual(p['status'], '선정 완료')
        p, holds = self.program([{'name': '소형', 'manager_count': 4}, {'name': '중형', 'manager_count': 5}]), []
        pub._attach_result_roster(p, [self.result(IBK_RESULT)], holds)
        self.assertEqual(p['selected_gps'], [])
        self.assertEqual(holds[0]['reason'], '결과 리그·인원이 모집 공고와 다름')


if __name__ == '__main__':
    unittest.main()
