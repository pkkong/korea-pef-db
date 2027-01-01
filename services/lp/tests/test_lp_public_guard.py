import unittest

from services.lp.src import lp_public_guard as g


class Contacts(unittest.TestCase):
    def test_phone_numbers_in_every_written_form_are_found(self):
        for text in ('문의 02-123-4567', '(02) 123-4567', '031)123-4567', '010-1234-5678', '02 1234 5678',
                     '대표 1588-0000', '1644-0000', '1811-0000', '+82-2-1234-5678', '+82 10 1234 5678',
                     '+82(0)2-123-4567', '내선 123-4567', '담당 2123-4567', 'a.b@fund.or.kr', 'X@KOREA.KR',
                     '대표 1588 0000', '1644.0000', 'fund(at)nps.or.kr', 'fund [at] nps [dot] or [dot] kr',
                     'fund＠nps.or.kr', '문의 2123-4500'):
            with self.subTest(text=text):
                self.assertTrue(g.contacts(text))

    def test_figures_dates_and_notice_numbers_are_not_phones(self):
        for text in ('총 1,500억원 이내', '150000000000', '2,400억원 / VC|300|28.6%', '2026-12-28T15:00:00+09:00',
                     '2026.12.28 15:00', '2026-12-31', '제2024-1234호', '2024-0001호', '1995-2000년', '1990-2005',
                     '300-2000억원', '1,000-2,000억원', '10:00~15:00', '펀드 3-1234개', 'bbs_seq=20250400085',
                     'https://www.ibk.co.kr/x?srno=315849&tel=02-123-4567', 'idx=1147', 'sha 1e8c526aad90',
                     '7호 3차', '2026년 23건', 'PE|700|29.2%|1,200억원|2개|2,400억원',
                     '1000-2000', '규모 1500-3000', '1500 3000', '1,000-2,000', 'about the fund at nps.or.kr'):
            with self.subTest(text=text):
                self.assertEqual(g.contacts(text), [])


class Problems(unittest.TestCase):
    def test_any_address_field_and_plain_http_count_as_the_source(self):
        for item in ({'link': 'http://www.kamco.or.kr/a', 'quote': '총 500억원'},
                     {'page': 'https://m.sema.or.kr/b', 'quote': '총 1,200억원'},
                     {'note': '출처 https://www.thebell.co.kr/c 기사', 'excerpt': '본문'},
                     {'source_url': 'https://www.kgrowth.or.kr/n', 'rows': [{'snippet': '분야별 출자'}]}):
            with self.subTest(item=item):
                self.assertEqual([k for k, _ in g.problems(item)], ['quote from a site the project does not quote'])

    def test_a_quote_without_an_address_is_found(self):
        self.assertEqual(g.problems({'evidence': [{'quote': '총 500억원'}]}),
                         [('quote without an address', '.evidence[0].quote')])

    def test_quotes_from_readable_sites_and_fingerprints_pass(self):
        self.assertEqual(g.problems({'source_url': 'https://www.kdb.co.kr/a', 'quote': 'PE|700',
                                     'rows': [{'quote_sha256': 'ab', 'source_url': 'https://www.kamco.or.kr/a'}]}), [])

    def test_contacts_and_internal_names_anywhere_are_found(self):
        found = g.problems({'until': '운영팀 확인', 'note': ['담당 1588-0000'], 'path': '/Users/x/a'})
        self.assertEqual(sorted(k for k, _ in found), ['contact', 'internal role or path', 'internal role or path'])

    def test_hosts_match_themselves_and_subdomains_only(self):
        self.assertTrue(g.unquoted('http://m.kamco.or.kr/x'))
        self.assertTrue(g.unquoted('https://kgrowth.or.kr/x'))
        self.assertFalse(g.unquoted('https://notkamco.or.kr/x'))
        self.assertFalse(g.unquoted('https://www.kdb.co.kr/x'))
        self.assertFalse(g.unquoted('ftp://kamco.or.kr/x'))



class ReasonFields(unittest.TestCase):
    """decided 2027-01-01: basis, evidence, until and note may say in our words what a refused site gave, with
    its figures, but not carry its wording. Shown text is not checked here."""
    MOEL = 'https://www.moel.go.kr/common/downloadFile.do?file_seq=1'
    KG = 'https://www.kgrowth.or.kr/notice_view.asp?idx=1'

    def test_a_value_in_quote_marks_is_not_wording(self):
        for text in ("'2,000억원 이내'", "'이내'", "'3개사 이하'", "'(PE·VC 합계)'", "'총 1,500억원'"):
            with self.subTest(text=text):
                self.assertEqual(g.passages(text), [])

    def test_a_sentence_in_quote_marks_is_wording(self):
        self.assertEqual(g.passages("금액 글 '공동출자자 모집 계획 2,100억원 (PE·VC 포함)'에서 뽑음"),
                         ['공동출자자 모집 계획 2,100억원 (PE·VC 포함)'])

    def test_a_reason_carrying_a_refused_sites_wording_is_refused(self):
        for key in ('basis', 'until', 'note'):
            value = {'evidence': {'source_url': self.KG, key: "금액 글 '공동 정책출자 예정 2,700억원'에서 뽑은 값"}}
            with self.subTest(key=key):
                self.assertEqual([k for k, _ in g.problems(value)], ['wording from a site the project does not quote'])
        field = {'until': "첨부 '투자 금액은 총액으로 한다는 문장'을 따르는 기록이 생기면", 'evidence': [{'source_url': self.MOEL}]}
        self.assertEqual(len(g.problems(field)), 1)

    def test_our_words_with_figures_pass(self):
        value = {'until': "첨부 공고문의 금액 글(총액 2,000억원, 한도어 없음)을 따르는 기록. 게시판 요약의 '이내'는 빼는 형식",
                 'evidence': [{'source_url': self.MOEL, 'quote_sha256': '0' * 64}]}
        self.assertEqual(g.problems(value), [])
        kdb = {'evidence': {'source_url': 'https://www.kdb.co.kr/x', 'basis': "금액 글 '공동 정책출자 예정 1,200억원 이내'에서 뽑은 값"}}
        self.assertEqual(g.problems(kdb), [])

    def test_shown_text_is_not_checked(self):
        program = {'source_url': self.KG, 'primary_investment': {'text': '분야별 주목적 투자: 미래차', 'items': ["'공급망·산업안보 방파제 기업에 투자'"]}}
        self.assertEqual(g.problems(program), [])

    def test_moel_is_refused_for_quotes(self):
        self.assertTrue(g.unquoted(self.MOEL))
        self.assertEqual([k for k, _ in g.problems({'source_url': self.MOEL, 'quote': '투자 금액 : 총액'})],
                         ['quote from a site the project does not quote'])


class OnlyPublicDataFiles(unittest.TestCase):
    """The guard checks reviewed data files bound for the public repository; collecting and storing never read it."""
    SRC = __import__('pathlib').Path(__file__).resolve().parents[1] / 'src'

    def test_only_reviewed_file_loaders_use_the_guard(self):
        users = sorted(p.name for p in self.SRC.glob('*.py') if p.name != 'lp_public_guard.py'
                       and 'lp_public_guard' in p.read_text(encoding='utf-8'))
        self.assertEqual(users, ['lp_build_supplement.py', 'lp_program_withdrawals.py'])

    def test_collection_still_reads_the_refused_hosts_it_reads(self):
        import json
        channels = json.loads((self.SRC.parents[2] / 'data' / 'lp_institution_board_channels.json').read_text(encoding='utf-8'))
        channels = channels.get('channels', channels) if isinstance(channels, dict) else channels
        moel = [c for c in channels if c.get('institution_id') in ('moel_iaci', 'moel_eif') and 'moel.go.kr' in c.get('listing_url', '')]
        self.assertEqual(len(moel), 2)
        self.assertTrue(all(c.get('enabled', True) for c in moel))
        for name in ('collect_lp_institution_boards.py', 'publish_lp_programs.py', 'lp_publication_runner.py'):
            with self.subTest(name=name):
                self.assertNotIn('lp_public_guard', (self.SRC / name).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
