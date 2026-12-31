"""A notice offering PE and VC funds: its PE share comes only from table cells, and
its single total is a joint PE·VC amount. Constructed fixtures; no notice registry."""
import base64
import copy
import hashlib
import random
import struct
import unittest

from services.lp.src.lp_attachment_text import hwp_tables
from services.lp.src.lp_institution_notice_terms import extract_terms
from services.lp.src.lp_notice_publication import publish_basic_notices
from services.lp.tests.test_lp_attachment_text import compound

NOW = '2026-12-29T12:00:00+09:00'
PLAN = [['분야', '산은 출자금액', '산은 출자비율', '선정 운용사 수'],
        ['PE', '700', '29.2%', '2개'],
        ['VC', '300', '28.6%', '3개'],
        ['합계', '1,000', '-', '5개']]
BOTH = ('출자대상 투자기구 ○ 「자본시장과 금융투자업에 관한 법률」에 의한 기관전용 사모집합투자기구 '
        '○ 「벤처투자 촉진에 관한 법률」에 의한 벤처투자조합 ※ 선정된 위탁운용사는 투자기구 변경을 요청할 수 있음')
PE_ONLY = ('출자대상 투자기구 ○ 「자본시장과 금융투자업에 관한 법률」에 의한 기관전용 사모집합투자기구 '
           '○ 「자본시장과 금융투자업에 관한 법률」에 의한 일반 사모집합투자기구 ※ 선정된 위탁운용사는 확인')


def rec(tag, level, payload):
    return struct.pack('<I', tag | (level << 10) | (len(payload) << 20)) + payload


def hwp(rows, order=None):
    cells = [(r, c, text) for r, row in enumerate(rows) for c, text in enumerate(row)]
    if order:
        random.Random(order).shuffle(cells)
    body = rec(77, 1, struct.pack('<IHH', 0, len(rows), len(rows[0])))
    for r, c, text in cells:
        body += rec(72, 1, struct.pack('<IHH', 0, 0, 0) + struct.pack('<HHHH', c, r, 1, 1))
        body += rec(67, 2, text.encode('utf-16-le'))
    return compound([body])


def board_notice(institution, host, number, title, body, *, attachment=None, text='', day='2026-05-07', path='/board/'):
    url = f'https://{host}{path}{number}'
    n = {'institution_id': institution, 'url': url, 'title': title, 'date': day, 'body': body,
         'sha256': hashlib.sha256(body.encode()).hexdigest(), 'source_channel': 'institution_board',
         'attachment_texts': {}, 'attachment_hashes': {}, 'attachment_bytes': {}}
    if attachment is not None:
        file_url = f'https://{host}/file/{number}.hwp'
        n['attachment_texts'][file_url] = text
        n['attachment_hashes'][file_url] = hashlib.sha256(attachment).hexdigest()
        n['attachment_bytes'][file_url] = base64.b64encode(attachment).decode('ascii')
    return n


def regional(rows=PLAN, stated='1,000', vehicles=BOTH, **extra):
    # The stored text glues the cells ("PE70029.2%2개"); only the HWP cells separate them.
    text = (f'1. 선정개요 위탁운용금액 ○ 위탁운용금액 : 총 {stated}억원 이내\n'
            '분야별 출자계획 ○ 출자계획 분야 산은출자금액 산은출자비율 선정운용사수 '
            'PE70029.2%2개VC30028.6%3개합계1,000-5개\n' + vehicles)
    return board_notice('kdb', 'www.kdb.co.kr', 7001, '『2026 지역 성장 펀드』 위탁운용사 선정계획 공고',
                        '『2026 지역 성장 펀드』 위탁운용사 선정계획을 공고합니다.', attachment=hwp(rows),
                        text=text, **extra)


def publish(documents, existing=()):
    return publish_basic_notices({'programs': copy.deepcopy(list(existing)), 'priority_notices': copy.deepcopy(documents)}, [], NOW)


class HwpTableCellTests(unittest.TestCase):
    def test_cells_follow_their_own_coordinates_not_record_order(self):
        for order in (None, 3, 11):
            table, = hwp_tables(hwp(PLAN, order))
            grid = {(c['row'], c['col']): c['text'] for c in table['cells']}
            self.assertEqual((table['rows'], table['cols']), (4, 4))
            self.assertEqual([grid[(r, 1)] for r in range(4)], ['산은 출자금액', '700', '300', '1,000'])
            self.assertEqual(grid[(1, 2)], '29.2%')

    def test_cell_outside_its_table_is_rejected(self):
        body = rec(77, 1, struct.pack('<IHH', 0, 1, 1)) + rec(72, 1, struct.pack('<IHHHHHH', 0, 0, 0, 2, 0, 1, 1))
        with self.assertRaises(ValueError):
            hwp_tables(compound([body]))


class PeShareFromCellsTests(unittest.TestCase):
    def test_pe_row_is_the_amount_and_the_joint_total_stays_in_the_label(self):
        terms = extract_terms(regional())
        self.assertEqual(terms['amount_scope'], 'pe_only')
        self.assertEqual(terms['commitment_amount_krw'], 70_000_000_000)
        self.assertEqual(terms['commitment_label'], 'PE 부문 700억원 (PE·VC 합계 1,000억원 이내)')
        evidence, = terms['extraction_evidence']['pe_commitment']
        self.assertEqual(evidence['cells'], {'PE 산은출자금액': [1, 1], 'VC 산은출자금액': [2, 1], '합계 산은출자금액': [3, 1]})

    def test_next_collection_corrects_a_stored_combined_amount(self):
        first, holds = publish([regional()])
        self.assertFalse(holds)
        p, = first
        self.assertEqual((p['asset_scope'], p['commitment_amount_krw']), ('PE', 70_000_000_000))
        stored = {**p, 'commitment_amount_krw': 100_000_000_000, 'commitment_label': '1,000억원 이내'}
        stored.pop('publication_version')
        again, _ = publish([regional()], existing=[stored])
        self.assertEqual(again[0]['id'], p['id'])
        self.assertEqual(again[0]['commitment_amount_krw'], 70_000_000_000)
        self.assertEqual(again[0]['commitment_label'], 'PE 부문 700억원 (PE·VC 합계 1,000억원 이내)')

    def test_unreconciled_table_leaves_the_amount_empty_not_the_joint_total(self):
        broken = [regional(stated='1,200'),
                  regional(rows=[PLAN[0], PLAN[1], PLAN[2], ['합계', '900', '-', '5개']]),
                  regional(rows=[PLAN[0], ['PE', '7OO', '29.2%', '2개'], PLAN[2], PLAN[3]])]
        tampered = regional()
        url = next(iter(tampered['attachment_bytes']))
        tampered['attachment_hashes'][url] = 'f' * 64
        for n in broken + [tampered]:
            terms = extract_terms(n)
            self.assertTrue(terms.get('allocation_reading_failed'), n['attachment_texts'])
            self.assertNotIn('commitment_amount_krw', terms)
            self.assertNotIn('commitment_label', terms)

    def test_pe_only_vehicles_do_not_read_a_pe_row(self):
        terms = extract_terms(regional(vehicles=PE_ONLY))
        self.assertEqual(terms['amount_scope'], 'pe_only')
        self.assertEqual(terms['commitment_amount_krw'], 100_000_000_000)
        self.assertNotIn('pe_commitment', terms['extraction_evidence'])


class JointVehicleScopeTests(unittest.TestCase):
    def bank(self, amount_line, vehicles=BOTH, number=900001):
        body = f'1. 선정개요 {amount_line}\n2. 주요출자조건 {vehicles}\n선정운용사수 : 3개사'
        # Any policy-bank board; the rule reads the notice's own vehicle list, not its issuer.
        return board_notice('kdb', 'www.kdb.co.kr', number, '「2025 혁신 펀드」출자사업 위탁운용사 선정계획 공고', body,
                            day='2025-10-13')

    def test_single_total_of_a_pe_and_vc_offering_is_joint(self):
        n = self.bank('위탁운용금액 : 총 2,000억원 이내')
        self.assertEqual(extract_terms(n)['amount_scope'], 'combined')
        (p,), holds = publish([n])
        self.assertFalse(holds)
        self.assertEqual(p['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(p['commitment_label'], '2,000억원 이내 (PE·VC 합계)')
        # A stored copy still marked PE is relabelled from the notice itself.
        stored = {**p, 'asset_scope': 'PE', 'commitment_label': '2,000억원 이내'}
        stored.pop('publication_version')
        (again,), _ = publish([n], existing=[stored])
        self.assertEqual(again['asset_scope'], 'PE·VC 공동 모집')

    def test_lead_banks_name_the_total_they_share(self):
        line = ('주관기관 ○ 중소기업은행(기은), 한국산업은행(산은), 한국수출입은행(수은) '
                '위탁운용금액 ○ 위탁운용금액 : 총 4,500억원(주관기관별 각 1,500억원)')
        (p,), _ = publish([self.bank(line)])
        self.assertEqual(p['asset_scope'], 'PE·VC 공동 모집')
        self.assertEqual(p['commitment_label'], '4,500억원 (기업은행·산업은행·수출입은행 합계)')
        self.assertEqual(p['total_commitment_amount_krw'], 450_000_000_000)
        (q,), _ = publish([self.bank(line.replace('각 1,500억원', '각 1,400억원'))])
        self.assertEqual(q['commitment_label'], '4,500억원 (PE·VC 합계)')
        self.assertNotIn('total_commitment_amount_krw', q)

    def test_pe_only_vehicle_list_keeps_a_pe_total(self):
        n = self.bank('위탁운용금액 : 총 2,000억원 이내', vehicles=PE_ONLY)
        self.assertEqual(extract_terms(n)['amount_scope'], 'pe_only')


if __name__ == '__main__':
    unittest.main()
