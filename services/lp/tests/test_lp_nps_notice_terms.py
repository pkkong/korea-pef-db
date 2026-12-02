import unittest

from services.lp.src.lp_nps_notice_terms import offered_tracks, pe_share
from services.lp.src.lp_notice_publication import _scope


def notice(body):
    return {'institution_id': 'nps', 'url': 'https://fund.nps.or.kr/x', 'sha256': 'a' * 64, 'body': body, 'attachment_texts': {}}


class NpsPeShareTests(unittest.TestCase):
    def test_pef_section_budget_count_and_range(self):
        r = pe_share(notice('Ⅰ. 일괄심사방식 1. 선정 개요 (1) PEF 항 목 내 용 위탁운용금액 ․총 8,000억원 이내 선정운용사 수 및 배정금액 '
                            '․5개사 이내, 펀드별 800~2,000억원 범위 이내에서 자율적으로 제안 (2) 벤처펀드 항 목 내 용 위탁운용금액 ․총 1,500억원 이내'))
        self.assertEqual((r['commitment_label'], r['manager_count'], r['per_fund_range_krw']),
                         ('PE 부문 8,000억원 이내', 5, [80_000_000_000, 200_000_000_000]))

    def test_trillion_won_label(self):
        r = pe_share(notice('(1) PEF 항 목 내 용 위탁운용금액 ․총 1조원 이하 선정운용사 수 및 배정금액 ․4개사 이하, 펀드별 1,000~3,500억원'))
        self.assertEqual(r['commitment_label'], 'PE 부문 1조원 이하')

    def test_tracked_change_garbage_and_vc_only_give_nothing(self):
        self.assertEqual(pe_share(notice('(1) PEF 항 목 내 용 위탁운용금액 ․총 3,524,000억원 이하 선정운용사 수 ․346개사 이하')), {})
        self.assertEqual(pe_share(notice('(1) 벤처펀드 항 목 내 용 위탁운용금액 ․총 1,500억원 이내 4개사')), {})



def board_notice(title, attachment):
    url = 'https://fund.nps.or.kr/fileDown.do?atchFileId=FL1&atchFileSn=1'
    return {'institution_id': 'nps', 'source_channel': 'institution_board', 'title': title, 'date': '2025-09-30',
            'url': 'https://fund.nps.or.kr/impa/dlnginstslctnpbancdtl/getOHEF0018M0.do?pstId=ZZ202500000000001247&hmpgBbsCd=BS20240066',
            'sha256': 'a' * 64, 'body': title + ' ※ 첨부한 공고내용 및 첨부파일을 참고하시기 바랍니다.',
            'attachment_texts': {url: attachment}, 'attachment_hashes': {url: 'b' * 64},
            'attachments': [{'url': url, 'name': '공고내용.pdf'}]}


COMMON = (' ※ 일괄심사방식 전 분야 공통사항 예) 직전 기금펀드가 ‘PEF’인 기존 기금운용사가 금번 ‘벤처펀드’ 분야 지원시 '
          '기존 ‘PEF’ 평가대상 제외 2. 출자조건 펀드만기 PEF/Credit·Distressed 펀드 벤처펀드 10년 이내 '
          '‘자본시장과 금융투자업에 관한 법률’에 의한 기관전용사모집합투자기구 관리보수 (PEF, 벤처펀드)')


class NpsOfferedTrackTests(unittest.TestCase):
    """2025-1호·2026-1호 offer only 벤처펀드 and 2024-2호 only Credit·Distressed under the
    same "국내 사모투자" title; PEF mentions in common terms are not a PEF offer."""

    def test_overview_tracks_from_each_layout(self):
        self.assertEqual(offered_tracks(notice('(1) PEF 항 목 내 용 위탁운용금액 (2) 벤처펀드 항 목 내 용')), {'pef', 'venture'})
        self.assertEqual(offered_tracks(notice('1. 선정 개요 Credit·Distressed 펀드 항 목 내 용 위탁운용금액')), {'credit'})
        self.assertEqual(offered_tracks(notice('Ⅰ. 선정 개요 항 목 벤처펀드 위탁운용금액 ․총 1,500억원 이내')), {'venture'})
        self.assertEqual(offered_tracks(notice('(1) 벤처펀드 항 목 내용 위탁운용금액' + COMMON)), {'venture'})
        self.assertEqual(offered_tracks({**notice('(1) PEF 항 목 내 용'), 'institution_id': 'geps'}), set())

    def test_venture_only_year_is_not_published_as_pe(self):
        n = board_notice('2025년 국민연금기금 국내 사모투자 위탁운용사 선정',
                         'Ⅰ. 일괄심사방식 1. 선정 개요 (1) 벤처펀드 항 목 내 용 위탁운용금액 ․총 3,524,000억원 이하' + COMMON)
        self.assertEqual(_scope(n), 'vc_only')

    def test_credit_only_year_is_outside(self):
        n = board_notice('2024년 국민연금기금 국내 사모투자 위탁운용사 선정 공고',
                         'Ⅰ. 일괄심사방식 1. 선정 개요 Credit·Distressed 펀드 항 목 내 용 위탁운용금액 ․총 3,500억원 이하' + COMMON)
        self.assertEqual(_scope(n), 'outside')

    def test_year_with_pef_track_stays_pe(self):
        n = board_notice('2024년 국내사모 위탁운용사 선정 공고',
                         '1. 선정 개요 (1) PEF 항 목 내 용 위탁운용금액 ․총 1조원 이하 (2) Credit·Distressed 펀드 항 목 내 용 '
                         '(3) 벤처펀드 항 목 내 용' + COMMON)
        self.assertIn(_scope(n), ('pe_blind', 'mixed_pe_blind'))


if __name__ == '__main__':
    unittest.main()
