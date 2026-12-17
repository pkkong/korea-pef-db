import copy
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SRC = Path(__file__).resolve().parents[1]/'src'
sys.path.insert(0,str(SRC))
sys.path.insert(0,str(Path(__file__).resolve().parent))
import state_reads
from publish_lp_programs import prepare, document_hash, clean_database_text, source_index, store_documents, store_public_state, store_collection_report

class PublishContracts(unittest.TestCase):
    def test_publication_counts_only_final_public_programs_per_institution(self):
        import contextlib
        import io
        import tempfile
        from publish_lp_programs import main
        programs = [{'id': 'a', 'institution_id': 'ktcu'},
                    {'id': 'b', 'institution_id': 'ktcu'},
                    {'id': 'c', 'institution_id': 'kamco'}]
        # A collected but unverified institution must not become a public count.
        report = {'checked_at': '2026-11-05T01:00:00+00:00', 'notices': [],
                  'review': [{'institution_id': 'kdb'}]}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'collection.json'
            source.write_text(json.dumps(report))
            output = io.StringIO()
            with patch.object(sys, 'argv', ['publish', '--collection', str(source)]), \
                 patch('publish_lp_programs.prepare_publication', return_value=({'programs': programs}, {}, 'revision')), \
                 patch('publish_lp_programs.publish_prepared', return_value='published-run'), \
                 contextlib.redirect_stdout(output):
                main()
        summary = json.loads(output.getvalue())
        self.assertEqual(summary['programs_by_institution'], {'kamco': 1, 'ktcu': 2})
        self.assertEqual(sum(summary['programs_by_institution'].values()), summary['programs'])
        self.assertEqual(summary['program_ids'], ['a', 'b', 'c'])
        self.assertEqual(summary['run_id'], 'published-run')

    def test_complete_report_uses_bounded_utf8_parts_in_same_transaction(self):
        from unittest.mock import Mock
        conn = Mock()
        report = {'body':'한글🙂'*190000,'zero':0,'flag':False,'null':None,'literal':r'\u0000'}
        encoded = json.dumps(report, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        with patch('publish_lp_programs.publication_phase'):
            store_collection_report(conn, encoded, 'report-run', 'multi_lp')
        calls = conn.execute.call_args_list
        self.assertIn('ON COMMIT DROP', calls[0].args[0])
        parts = [c.args[1] for c in calls if 'INSERT INTO pg_temp.lp_collection_report_parts' in c.args[0]]
        self.assertGreater(len(parts), 1)
        self.assertEqual([n for n, _ in parts], list(range(len(parts))))
        self.assertTrue(all(len(p.encode('utf-8')) <= 1024*1024 for _, p in parts))
        self.assertEqual(json.loads(''.join(p for _, p in parts)), report)
        self.assertIn("string_agg(payload,'' ORDER BY seq)::jsonb", calls[-1].args[0])
        self.assertEqual(calls[-1].args[1], ('report-run', 'multi_lp'))
        conn.commit.assert_not_called(); conn.pipeline.assert_not_called()

    def test_report_chunk_failure_does_not_reassemble_or_write_public_state(self):
        from unittest.mock import MagicMock
        from publish_lp_programs import publish_prepared
        conn=MagicMock();conn.__enter__.return_value=conn
        parts = []
        def execute(query, params=None):
            if 'INSERT INTO pg_temp.lp_collection_report_parts' in query:
                parts.append(params)
                if len(parts)==2:raise RuntimeError('part failed')
        conn.execute.side_effect=execute
        with patch('publish_lp_programs.connect',return_value=conn), \
             patch('publish_lp_programs.publication_revision',return_value='same'), \
             patch('publish_lp_programs.store_documents') as documents, \
             patch('publish_lp_programs.store_public_state') as state, \
             patch('publish_lp_programs.publication_phase'), self.assertRaisesRegex(RuntimeError,'part failed'):
            publish_prepared({'body':'한'*800000},{},{},'same','multi',wrap_json=lambda x:x)
        documents.assert_not_called();state.assert_not_called();conn.commit.assert_not_called()
        self.assertFalse(any('INSERT INTO lp_program_private.collection_runs' in c.args[0] for c in conn.execute.call_args_list))
        self.assertIs(conn.__exit__.call_args.args[0],RuntimeError)

    def test_invalid_report_number_fails_before_opening_write_connection(self):
        from publish_lp_programs import publish_prepared
        with patch('publish_lp_programs.connect') as connect, self.assertRaises(ValueError):
            publish_prepared({'bad':float('nan')},{},{},'same','multi',wrap_json=lambda x:x)
        connect.assert_not_called()

    def test_source_replay_runs_after_read_connection_is_closed(self):
        from unittest.mock import MagicMock
        from publish_lp_programs import prepare_publication
        conn = MagicMock()
        active = []
        conn.__enter__.side_effect = lambda: active.append(True) or conn
        conn.__exit__.side_effect = lambda *args: active.clear()
        def offline(current, report, gp_profiles=None):
            self.assertFalse(active, 'Source replay must not hold a pooled connection')
            return {'programs': []}, {'index.html': 'valid'}
        with patch('publish_lp_programs.connect', return_value=conn), patch('publish_lp_programs.baseline', return_value={}) as baseline, \
             patch('publish_lp_programs.publication_revision', return_value=(('old', 'stamp'), [])), \
             patch('publish_lp_programs.prepare', side_effect=offline), patch('publish_lp_programs.publication_phase'):
            self.assertEqual(prepare_publication({})[2], (('old', 'stamp'), []))
            with patch.dict('os.environ', {'LP_EXPECTED_PUBLICATION_BASELINE': 'different'}):
                with self.assertRaisesRegex(ValueError, 'changed since history-import preflight'):
                    prepare_publication({})
            baseline.assert_called_once_with(conn, review_decisions=[])
        self.assertIn('REPEATABLE READ READ ONLY', conn.execute.call_args_list[0].args[0])

    def test_regular_publication_reuses_only_a_verified_current_baseline(self):
        import tempfile
        from unittest.mock import MagicMock, Mock
        from lp_state_storage import pack_state
        from publish_lp_programs import main, prepare_publication

        previous = {'programs': [{'id': 'previous'}], 'history_notices': [{'proof': '원문'}]}
        latest = {'programs': [{'id': 'latest'}], 'supporting_notices': [{'proof': '보존'}]}
        state = ('previous-run', 'previous-time')
        reviews = [{'id': 1, 'action': 'hold'}]

        def database(current_state, current_reviews, data):
            conn = MagicMock()
            conn.__enter__.return_value = conn

            def execute(sql, params=None):
                if sql.startswith('SELECT run_id, updated_at'):
                    return Mock(**{'fetchone.return_value': current_state})
                if 'review_decisions' in sql:
                    return Mock(**{'fetchall.return_value': [(row,) for row in current_reviews]})
                if state_reads.is_state_read(sql):
                    return Mock(**{'fetchone.return_value': state_reads.answer(sql, params, pack_state(data))})
                self.assertTrue(sql.startswith('SET '))

            conn.execute.side_effect = execute
            return conn

        def count_state_reads(conn):
            return sum(call.args[0].startswith(state_reads.PROJECTION) for call in conn.execute.call_args_list)

        with tempfile.TemporaryDirectory() as directory:
            baseline_path = Path(directory) / 'baseline.json'
            revision_path = Path(directory) / 'revision.json'
            paths = baseline_path, revision_path
            export_conn = database(state, reviews, previous)
            with patch('publish_lp_programs.connect', return_value=export_conn), \
                 patch.object(sys, 'argv', ['publish', '--export-baseline', str(baseline_path),
                                           '--export-baseline-revision', str(revision_path)]):
                main()
            self.assertEqual(count_state_reads(export_conn), 1)
            self.assertIn('REPEATABLE READ READ ONLY', export_conn.execute.call_args_list[0].args[0])
            self.assertEqual(json.loads(baseline_path.read_bytes()), {**previous, 'review_decisions': reviews})

            def assert_prepare(current_state, current_reviews, data, expected_reads, exported=paths):
                conn = database(current_state, current_reviews, latest)
                with patch('publish_lp_programs.connect', return_value=conn), \
                     patch('publish_lp_programs.load_gp_profiles', return_value={}), \
                     patch('publish_lp_programs.prepare', side_effect=lambda model, report, gp_profiles: (model, {})), \
                     patch('publish_lp_programs.publication_phase') as phase, \
                     patch.dict('os.environ', {'LP_EXPECTED_PUBLICATION_BASELINE': ''}):
                    prepared, _, revision = prepare_publication({}, exported_baseline=exported)
                self.assertEqual(prepared, {**data, 'review_decisions': current_reviews})
                self.assertEqual(revision, (current_state, current_reviews))
                self.assertEqual(count_state_reads(conn), expected_reads)
                phases = {c.args[0]: c.kwargs for c in phase.call_args_list}
                self.assertEqual(phases['publication_baseline']['source'],
                                 'database' if expected_reads else 'runner_export')
                # A database read logs its state-evidence cache outcome; a reused export reads nothing.
                self.assertEqual('state_evidence_cache' in phases, bool(expected_reads))

            assert_prepare(state, reviews, previous, 0)
            assert_prepare(('new-run', state[1]), reviews, latest, 1)
            assert_prepare((state[0], 'new-time'), reviews, latest, 1)
            assert_prepare(state, [{'id': 1, 'action': 'approve'}], latest, 1)
            assert_prepare(state, reviews, latest, 1, exported=None)
            baseline_path.write_bytes(b'changed')
            assert_prepare(state, reviews, latest, 1)
            revision_path.unlink()
            assert_prepare(state, reviews, latest, 1)

    def test_regular_publication_brief_context_is_enrichment_after_the_baseline(self):
        from unittest.mock import MagicMock
        from lp_brief_links import CONTEXT_VERSION
        from publish_lp_programs import prepare_publication

        def context(program_id):
            return {'schemaVersion': CONTEXT_VERSION, 'readAt': 'stored',
                    'programs': {program_id: [{'url': 'https://news.example/a'}]}, 'institutions': {}}

        stored = {'programs': [{'id': 'p'}], 'brief_context': context('stored')}
        article = {'url': 'https://news.example/b', 'title': '기사', 'source': '언론',
                   'programLinks': [{'id': 'fresh', 'url': 'https://kpef-lp.vercel.app/program-fresh.html',
                                     'stage': '선정'}]}
        archive = [{'reportDate': '2026-12-16', 'articles': [article]}]
        url = 'https://brief.example/archive.json'

        def run(env, fetch):
            conn = MagicMock()
            conn.__enter__.return_value = conn
            with patch('publish_lp_programs.connect', return_value=conn), \
                 patch('publish_lp_programs.publication_revision', return_value=(('run', 'time'), [])), \
                 patch('publish_lp_programs.baseline', return_value=copy.deepcopy(stored)), \
                 patch('publish_lp_programs.load_gp_profiles', return_value={}), \
                 patch('publish_lp_programs.prepare', side_effect=lambda model, report, gp_profiles: (model, {})), \
                 patch('publish_lp_programs.publication_phase') as phase, \
                 patch('lp_brief_links.fetch_archive', **fetch) as fetched, \
                 patch.dict('os.environ', env):
                prepared, _, revision = prepare_publication({})
            self.assertEqual(revision, (('run', 'time'), []))
            # The Brief read never changes the baseline, its revision or the programs.
            self.assertEqual(prepared['programs'], stored['programs'])
            return prepared['brief_context'], fetched, [c.args[0] for c in phase.call_args_list]

        kept, fetched, phases = run({}, {'side_effect': AssertionError('no Brief read without the setting')})
        self.assertEqual(kept, stored['brief_context'])
        fetched.assert_not_called()
        self.assertNotIn('brief_context', phases)

        fresh, fetched, phases = run({'LP_BRIEF_ARCHIVE_URL': url}, {'return_value': archive})
        fetched.assert_called_once_with(url)
        self.assertEqual(list(fresh['programs']), ['fresh'])
        self.assertTrue(fresh['programs']['fresh'][0]['briefUrl'].endswith('/?date=2026-12-16'))
        self.assertIn('brief_context', phases)

        kept, fetched, phases = run({'LP_BRIEF_ARCHIVE_URL': url}, {'side_effect': OSError('Brief down')})
        fetched.assert_called_once_with(url)
        self.assertEqual(kept, stored['brief_context'])
        self.assertIn('brief_context_unavailable', phases)

    def test_history_addition_preserves_existing_details_and_adds_official_gp_context(self):
        import tempfile
        from unittest.mock import MagicMock
        from lp_program_aliases import alias_pages
        from lp_program_service import build
        from lp_state_storage import pack_state
        from publish_lp_programs import prepare_historical_addition
        from services.lp.tests.test_lp_history_import_preflight import payload_fixture, current_fixture, STAMP

        payload = payload_fixture()
        current = current_fixture(payload)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            current['public_notice_context'] = build(copy.deepcopy(current), out)['public_notice_context']
            saved = {p.name: p.read_text() for p in out.glob('*.html')}
        saved.update(alias_pages(current['programs'], current['program_aliases']))
        saved['review.html'] = '<p>Existing review</p>'
        from lp_history_import_preflight import proposal
        data, summary = proposal(current, payload, STAMP)
        new = data['programs'][-1]
        source = 'https://www.kbiz.or.kr/result'
        new['events'].append({'type': '선정 결과', 'date': '2020-10-01', 'url': source, 'title': '선정 결과'})
        new['status'] = '선정 완료'
        new['selected_gps'] = [{'id': 'new-gp', 'name': '새로운파트너스', 'asset_scope': 'PE', 'source_url': source}]
        shared = {'url': source, 'title': '공동 선정 결과'}
        payload['notices'].append(shared)
        current['history_notices'] = [shared]
        data['history_notices'].insert(0, shared)
        summary['history_notices_before'] = 1
        summary['history_notices_after'] = 2
        revision = (('baseline', 'stamp'), current['review_decisions'])
        conn = MagicMock()
        conn.__enter__.return_value = conn
        packed = pack_state(current)
        conn.execute.side_effect = lambda sql, params=None: Mock(**{
            'fetchone.return_value': state_reads.answer(sql, params, packed, saved) if state_reads.is_state_read(sql) else None})
        with patch('publish_lp_programs.connect', return_value=conn), \
             patch('publish_lp_programs.publication_revision', return_value=revision), \
             patch('lp_history_import_preflight.proposal', return_value=(data, summary)), \
             patch('publish_lp_programs.publication_phase'):
            report, published, pages, expected_revision = prepare_historical_addition(payload, 'baseline', STAMP)
            self.assertEqual(expected_revision, revision)
            self.assertEqual(published['programs'][:-1], current['programs'])
            self.assertEqual(pages['program-existing-2026.html'], saved['program-existing-2026.html'])
            self.assertEqual(pages['program-retired-2026.html'], saved['program-retired-2026.html'])
            self.assertEqual(pages['review.html'], saved['review.html'])
            self.assertIn('새로운파트너스', pages['selected-gp-new-gp.html'])
            self.assertIn(new['id'], pages['institution-kbiz.html'])
            self.assertEqual(published['public_notice_context']['notices'][:-1], current['public_notice_context']['notices'])
            self.assertEqual(published['public_notice_context']['notices'][-1]['selectedGpNames'], ['새로운파트너스'])
            self.assertEqual(report['new_program_ids'], [new['id']])
            self.assertEqual(published['history_notices'][0], shared)
            self.assertEqual(report['notices'], data['history_notices'][1:])
            with self.assertRaisesRegex(ValueError, 'changed since history-import preflight'):
                prepare_historical_addition(payload, 'other-run', STAMP)

    def test_history_followup_replaces_only_its_existing_detail(self):
        import tempfile
        from unittest.mock import MagicMock
        from lp_newdeal_history_import import append_followup
        from lp_notice_publication import _refresh
        from lp_program_aliases import alias_pages
        from lp_program_service import build
        from lp_state_storage import pack_state
        from publish_lp_programs import prepare_historical_addition
        from services.lp.tests.test_lp_history_import_preflight import payload_fixture, current_fixture, STAMP

        payload = payload_fixture()
        current = current_fixture(payload)
        program, = current['programs']
        _refresh(program, [], STAMP)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            current['public_notice_context'] = build(copy.deepcopy(current), out)['public_notice_context']
            saved = {p.name: p.read_text() for p in out.glob('*.html')}
        saved.update(alias_pages(current['programs'], current['program_aliases']))
        saved['review.html'] = '<p>Existing review</p>'
        event = {'type': '질의응답', 'title': '기업투자 FAQ', 'date': '2026-07-15',
                 'url': 'https://www.kgrowth.or.kr/notice_view.asp?idx=445&str_type=1&tab=1'}
        data = {**current, 'programs': [append_followup(program, event)], 'history_notices': [event]}
        summary = {'new_programs': [], 'updated_programs': [{'id': program['id'], 'added_events': [event]}],
                   'reused_program_ids': [], 'history_notices_before': 0}
        revision = (('baseline', 'stamp'), current['review_decisions'])
        conn = MagicMock()
        conn.__enter__.return_value = conn
        packed = pack_state(current)
        conn.execute.side_effect = lambda sql, params=None: Mock(**{
            'fetchone.return_value': state_reads.answer(sql, params, packed, saved) if state_reads.is_state_read(sql) else None})
        with patch('publish_lp_programs.connect', return_value=conn), \
             patch('publish_lp_programs.publication_revision', return_value=revision), \
             patch('lp_history_import_preflight.proposal', return_value=(data, summary)), \
             patch('publish_lp_programs.publication_phase'):
            report, published, pages, _ = prepare_historical_addition(payload, 'baseline', STAMP)
        changed = {page for page, html in pages.items() if saved.get(page) != html}
        self.assertEqual(changed, {f"program-{program['id']}.html"})
        self.assertIn('기업투자 FAQ 추가', pages[f"program-{program['id']}.html"])
        self.assertEqual(report['updated_program_ids'], [program['id']])
        self.assertEqual(published['public_notice_context'], current['public_notice_context'])

    def test_changed_publication_or_review_cannot_write_prepared_results(self):
        from unittest.mock import MagicMock
        from publish_lp_programs import publish_prepared
        old = (('run1', 'stamp1'), [{'id': 1, 'action': 'hold'}])
        changes = [(('run2', 'stamp2'), old[1]), (('run1', 'stamp2'), old[1]),
                   (old[0], [{'id': 1, 'action': 'approve'}]), (old[0], []),
                   (old[0], old[1] + [{'id': 2, 'action': 'exclude'}])]
        for newer in changes:
            with self.subTest(revision=newer):
                conn = MagicMock()
                conn.__enter__.return_value = conn
                def read_after_lock(_):
                    self.assertIn('pg_advisory_xact_lock', conn.execute.call_args.args[0])
                    return newer
                with patch('publish_lp_programs.connect', return_value=conn), \
                     patch('publish_lp_programs.publication_revision', side_effect=read_after_lock), \
                     patch('publish_lp_programs.publication_phase'), self.assertRaisesRegex(RuntimeError, 'changed during'):
                    publish_prepared({}, {'programs': []}, {}, old, 'multi_lp', wrap_json=lambda value: value)
                self.assertTrue(all(not c.args[0].startswith('INSERT') for c in conn.execute.call_args_list))
                self.assertIn('READ COMMITTED', conn.execute.call_args_list[0].args[0])
                self.assertIs(conn.__exit__.call_args.args[0], RuntimeError)

    def test_prepared_storage_failure_rolls_back_evidence_and_public_state_together(self):
        from unittest.mock import MagicMock
        from publish_lp_programs import publish_prepared
        conn = MagicMock()
        conn.__enter__.return_value = conn
        revision = (('same', 'stamp'), [])
        with patch('publish_lp_programs.connect', return_value=conn), \
             patch('publish_lp_programs.publication_revision', return_value=revision), \
             patch('publish_lp_programs.store_documents', return_value=2), \
             patch('publish_lp_programs.store_public_state', side_effect=RuntimeError('state write failed')), \
             patch('publish_lp_programs.publication_phase'), self.assertRaisesRegex(RuntimeError, 'state write failed'):
            publish_prepared({}, {'programs': []}, {}, revision, 'multi_lp', wrap_json=lambda value: value)
        self.assertIs(conn.__exit__.call_args.args[0], RuntimeError)
        self.assertTrue(any(c.args[0].startswith('INSERT INTO lp_program_private.collection_runs') for c in conn.execute.call_args_list))
        conn.commit.assert_not_called()

    def test_public_payload_preserves_unicode_zero_and_literal_escapes(self):
        from unittest.mock import Mock
        conn = Mock()
        data = {'programs': [{'title': '국내 PE 출자', 'count': 0, 'flag': False, 'source': r'\u0000',
                              'text': '한🙂'*160000}]}
        pages = {'index.html': '<h1>출자사업</h1>' + '원문😊'*130000}
        with patch('publish_lp_programs.publication_phase'):
            store_public_state(conn, data, pages, 'new-run')
        calls = conn.execute.call_args_list
        self.assertIn('ON COMMIT DROP', calls[0].args[0])
        parts = [c.args[1] for c in calls if 'INSERT INTO pg_temp.lp_program_state_parts' in c.args[0]]
        for field, expected in enumerate((data, pages)):
            selected = [(seq, text) for part_field, seq, text in parts if part_field == field]
            self.assertGreater(len(selected), 1)
            self.assertEqual([seq for seq, _ in selected], list(range(len(selected))))
            self.assertTrue(all(len(text.encode('utf-8')) <= 1024*1024 for _, text in selected))
            self.assertEqual(json.loads(''.join(text for _, text in selected)), expected)
        query, params = conn.execute.call_args.args
        self.assertIn("string_agg(payload,'' ORDER BY seq)::jsonb", query)
        self.assertEqual(params, ('new-run',))
        conn.commit.assert_not_called()

    def test_invalid_public_number_fails_before_writing_or_committing(self):
        from unittest.mock import Mock
        conn = Mock()
        with patch('publish_lp_programs.publication_phase'), self.assertRaises(ValueError):
            store_public_state(conn, {'amount': float('nan')}, {}, 'bad-run')
        conn.execute.assert_not_called()
        conn.commit.assert_not_called()

    def test_batched_evidence_keeps_versions_and_deduplicates_repeated_receipts(self):
        from unittest.mock import MagicMock
        conn=MagicMock();cursor=conn.cursor.return_value.__enter__.return_value
        first={'url':'https://official.example/1','body':'first','checked_at':'earlier','zero':0,'flag':False,'null':None}
        same=dict(first,checked_at='later')
        changed=dict(first,body='corrected')
        docs=[first,same,changed]+[{'url':f'https://official.example/{i}','body':str(i)} for i in range(2,65)]
        count=store_documents(conn,{'notices':docs},{'shared_notices':[{'url':first['url'],'body':'first','original_notices':[]}]},lambda value:value)
        batches=[json.loads(call.args[1][0]) for call in cursor.execute.call_args_list]
        rows=[row for batch in batches for row in batch]
        self.assertEqual(len(rows),count)
        self.assertEqual(len({(row['source_url'],row['content_hash']) for row in rows}),len(rows))
        self.assertEqual(sum(row['source_url']==first['url'] for row in rows),3)
        self.assertEqual(rows[0]['document'],first)
        self.assertEqual(rows[1]['document'],changed)
        self.assertTrue(all(len(batch)<=25 for batch in batches))
        self.assertLess(cursor.execute.call_count,len(rows))
        cursor.executemany.assert_not_called();conn.pipeline.assert_not_called()
        self.assertFalse(conn.commit.called)
        self.assertTrue(all('AS r(source_url text,content_hash text,document jsonb) WHERE true ON CONFLICT DO NOTHING' in call.args[0] for call in cursor.execute.call_args_list))

    def test_bulk_storage_failure_propagates_without_committing_or_writing_public_state(self):
        from unittest.mock import MagicMock
        conn=MagicMock();cursor=conn.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect=RuntimeError('database write failed')
        with self.assertRaisesRegex(RuntimeError,'database write failed'):
            store_documents(conn,{'notices':[{'url':'https://official.example/1','body':'source'}]}, {},lambda value:value)
        self.assertFalse(conn.commit.called)
        self.assertFalse(conn.execute.called)

    def test_document_batches_bound_utf8_bytes_and_keep_oversized_document_whole(self):
        from unittest.mock import MagicMock
        conn=MagicMock();cursor=conn.cursor.return_value.__enter__.return_value
        docs=[{'url':f'https://official.example/{i}','body':'한'*180000} for i in range(3)]
        docs += [{'url':'https://official.example/large','body':'한'*400000},
                 {'url':'https://official.example/last','body':'end'}]
        store_documents(conn,{'notices':docs},{},lambda _:self.fail('document wrapper must not be used'))
        batches=[json.loads(c.args[1][0]) for c in cursor.execute.call_args_list]
        self.assertEqual([r['document'] for b in batches for r in b],docs)
        self.assertEqual(len(batches),5)
        for call,batch in zip(cursor.execute.call_args_list,batches):
            size=len(call.args[1][0].encode('utf-8'))
            if size>1024*1024:
                self.assertEqual(len(batch),1)
                self.assertEqual(batch[0]['document'],docs[3])
        cursor.executemany.assert_not_called();conn.pipeline.assert_not_called();conn.commit.assert_not_called()

    def test_document_statement_failure_prevents_publication_state_write(self):
        from unittest.mock import MagicMock
        from publish_lp_programs import publish_prepared
        conn=MagicMock();conn.__enter__.return_value=conn
        conn.cursor.return_value.__enter__.return_value.execute.side_effect=RuntimeError('write failed')
        with patch('publish_lp_programs.connect',return_value=conn), \
             patch('publish_lp_programs.publication_revision',return_value='same'), \
             patch('publish_lp_programs.store_public_state') as state, \
             patch('publish_lp_programs.publication_phase'), self.assertRaisesRegex(RuntimeError,'write failed'):
            publish_prepared({'notices':[{'url':'https://official.example/1','zero':0}]}, {}, {}, 'same', 'multi',wrap_json=lambda x:x)
        state.assert_not_called();conn.commit.assert_not_called()
        self.assertIs(conn.__exit__.call_args.args[0],RuntimeError)

    def test_source_index_projects_only_notice_identity_without_writes(self):
        from unittest.mock import Mock
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = [(None, 'official title', 'https://www.kgrowth.or.kr/n?id=1')]
        data = source_index(conn)
        self.assertEqual(set(data['notices'][0]), {'institution_id', 'title', 'url'})
        query = conn.execute.call_args.args[0]
        self.assertTrue(query.startswith('SELECT DISTINCT '))
        self.assertNotIn('SELECT *', query)
        self.assertNotIn('body', query)
        self.assertEqual(conn.execute.call_count, 1)

    def test_nested_original_proof_refresh_is_not_a_content_change(self):
        old={'body':'same','original_notices':[{'body':'same original','checked_at':'before',
             'discovery_provenance':{'listing_html':'old counter','listing_sha256':'first'}}]}
        refreshed=copy.deepcopy(old)
        refreshed['original_notices'][0].update(checked_at='after',discovery_provenance={'listing_html':'new counter','listing_sha256':'next'})
        self.assertEqual(document_hash(old),document_hash(refreshed))
        refreshed['original_notices'][0]['body']='changed amount'
        self.assertNotEqual(document_hash(old),document_hash(refreshed))
    def test_database_text_preserves_amount_boundaries_and_literal_escapes(self):
        raw = {'text': ['100\x00200억원\nPE\t모집', r'\u0000'], 'hash': 'original', 'count': 0}
        value = clean_database_text(raw)
        self.assertEqual(value, {'text': ['100 200억원\nPE\t모집', r'\u0000'], 'hash': 'original', 'count': 0})
        self.assertIn('\x00', raw['text'][0])
        with self.assertRaises(ValueError):
            clean_database_text({'bad\x00field': 'evidence'})

    def test_publication_cleans_incoming_and_retained_evidence(self):
        self.report['notices'][0]['body'] = '원문\x00본문'
        self.data['retained_evidence'] = ['100\x00200억원']
        result, pages = prepare(self.data, self.report)
        self.assertEqual(result['tracked_notices'][0]['body'], '원문 본문')
        self.assertEqual(result['retained_evidence'], ['100 200억원'])
        self.assertNotIn('\\u0000', json.dumps(result))
        self.assertFalse(any('\x00' in page for page in pages.values()))

    def test_publication_stores_the_gp_contract_it_used(self):
        result, _ = prepare(self.data, self.report, gp_profiles={'138': '에스지프라이빗에쿼티'})
        self.assertEqual(result['gp_profile_contract'], {'profiles': {'138': '에스지프라이빗에쿼티'}})
        # Without a GP contract the stored one is left as it was.
        self.data['gp_profile_contract'] = {'profiles': {'2': 'MBK'}}
        result, _ = prepare(self.data, self.report)
        self.assertEqual(result['gp_profile_contract'], {'profiles': {'2': 'MBK'}})

    def test_identical_document_is_not_versioned_again_for_check_time(self):
        doc = {'body':'same', 'attachment_hashes':{'file':'v1'}, 'checked_at':'first'}
        later = dict(doc, checked_at='later')
        self.assertEqual(document_hash(doc), document_hash(later))
        later['attachment_hashes'] = {'file':'v2'}
        self.assertNotEqual(document_hash(doc), document_hash(later))

    def setUp(self):
        # The publication workflow sets LP_BRIEF_ARCHIVE_URL for the whole job, so
        # contract tests must not inherit it and read the live Brief archive.
        environ = patch.dict('os.environ')
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('LP_BRIEF_ARCHIVE_URL', None)
        self.data=json.loads((SRC.parents[2]/'data/lp_programs_pilot.json').read_text())
        self.p=next(p for p in self.data['programs'] if p['institution_id']=='kgrowth')
        self.report={'checked_at':'2026-09-21','notices':[{'source_id':'1047','title':'공고','date':'2026-09-21','body':'본문','url':'https://www.kgrowth.or.kr/notice_view.asp?idx=1047'}],'programs':[copy.deepcopy(self.p)]}
    def test_review_preserves_program_and_accepted_fingerprint(self):
        self.data['accepted_notices']=[{'source_id':'1047','sha256':'old'}]
        self.report['accepted_notices']=self.data['accepted_notices']
        self.report['requires_review']=True
        self.report['programs'][0]['title']='UNREVIEWED EDIT'
        result,_=prepare(self.data,self.report)
        self.assertEqual(self.data['accepted_notices'],result['accepted_notices'])
        self.assertNotIn('UNREVIEWED EDIT',[p['title'] for p in result['programs']])

    def test_empty_collection_cannot_erase_pages(self):
        self.report['notices']=[]
        with self.assertRaises(ValueError):prepare(self.data,self.report)
    def test_unreviewed_tracking_survives_publication(self):
        self.report['tracked_notices'] = [{'source_id':'9999','sha256':'new'}]
        self.report['requires_review'] = True
        result,_=prepare(self.data,self.report)
        self.assertEqual(self.report['tracked_notices'], result['tracked_notices'])
    def test_unreviewed_program_cannot_be_published(self):
        self.report['programs'][0]['id']='unreviewed'
        with self.assertRaises(ValueError):prepare(self.data,self.report)
    def test_other_institutions_remain_unchanged(self):
        data,pages=prepare(self.data,self.report)
        before={p['id']:p for p in self.data['programs'] if p['institution_id']!='kgrowth'}
        after={p['id']:p for p in data['programs'] if p['institution_id']!='kgrowth'}
        # Renderer may add page_key to a copy; original input must remain intact.
        for p in after.values():
            for gp in p['selected_gps']:gp.pop('page_key',None)
        self.assertEqual(before,after)
        self.assertEqual(5,len([n for n in pages if n.startswith('program-')]))

    def test_priority_program_comes_from_reprojected_evidence_not_collector_payload(self):
        verified=copy.deepcopy(next(p for p in self.data['programs'] if p['institution_id']=='ktcu'))
        verified['status']='접수 마감'
        self.report['priority_sources']={'ktcu':{'notices':[{'source_id':'61742', 'url':'https://www.ktcu.or.kr/PPW-CSB-000101/61742',
                                                              'date':'2026-09-04','title':'공식 모집','body':'공식 본문'}],
                                                 'programs':[{'id':'unreviewed-ktcu','institution_id':'ktcu'}],
                                                 'holds':[]}}
        with patch('publish_lp_programs.project_ktcu',return_value=([verified],[])):
            data,pages=prepare(self.data,self.report)
        self.assertEqual('접수 마감',next(p for p in data['programs'] if p['id']==verified['id'])['status'])
        self.assertNotIn('unreviewed-ktcu',{p['id'] for p in data['programs']})
        self.assertIn('program-ktcu-2026-blind-pef.html',pages)

    def test_priority_source_failure_keeps_last_published_program(self):
        original=copy.deepcopy(next(p for p in self.data['programs'] if p['institution_id']=='koreapost'))
        self.report['priority_sources']={'koreapost':{'notices':[],'programs':[],
                                                       'holds':[{'program_id':original['id'],'reason':'공식 자료 수집 실패'}]}}
        data,_=prepare(self.data,self.report)
        self.assertEqual(original,next(p for p in data['programs'] if p['id']==original['id']))
        self.assertIn('공식 자료 수집 실패',[hold['reason'] for hold in data['program_holds']])

    def test_new_business_candidates_are_recomputed_from_notices(self):
        notice={'source_id':'114023','url':'https://www.koreaexim.go.kr/HPHKBI039M01/114023',
                'date':'2026-05-11','title':'임상3상 특화펀드 위탁운용사 선정계획 공고',
                'body':'공식 출자 공고'}
        self.report['priority_sources']={'kexim':{'notices':[notice], 'programs':[],
                                                  'discovery_candidates':[{'title':'임의 사업'}],
                                                  'holds':[]}}
        candidate={k:notice[k] for k in ('source_id','url','date','title')}
        candidate['institution_id']='kexim'
        with patch('publish_lp_programs.project_kexim',return_value=([],[])), \
             patch('publish_lp_programs.suggest_kexim',return_value=[]), \
             patch('publish_lp_programs.discover_kexim',return_value=[candidate]):
            data,pages=prepare(self.data,self.report)
        self.assertEqual(1,len(data['discovery_candidates']))
        self.assertEqual(candidate['source_id'],data['discovery_candidates'][0]['source_id'])
        self.assertEqual('unknown',data['discovery_candidates'][0]['scope'])
        self.assertEqual('모집 공고',data['discovery_candidates'][0]['stage'])
        self.assertIn('새 출자공고 후보',pages['review.html'])
        self.assertNotIn('임의 사업',pages['review.html'])

    def test_discovered_notice_survives_listing_age_out_or_source_outage(self):
        notice={'source_id':'0041:352','institution_id':'koreapost',
                'url':'https://www.kpasset.go.kr/board.es?mid=a10510000000&bid=0041&act=view&list_no=352',
                'date':'2026-04-22','title':'우체국예금 해외사모펀드 국내재간접 위탁운용사 안내',
                'body':'공식 후속 공고'}
        self.data['priority_notices']=[notice]
        self.report['priority_sources']={'koreapost':{'notices':[],'programs':[],
                                                       'holds':[{'program_id':'koreapost','reason':'일시적 접속 실패'}]}}
        data,pages=prepare(self.data,self.report)
        self.assertEqual([notice],data['priority_notices'])
        self.assertEqual('0041:352',data['discovery_candidates'][0]['source_id'])
        self.assertIn('우체국예금 해외사모펀드',pages['review.html'])

    def test_same_attachment_keeps_extracted_fund_form_when_ocr_temporarily_fails(self):
        url='https://www.koreaexim.go.kr/HPHKBI039M01/115546'
        document={'source_id':'115546','institution_id':'kexim','url':url,
                  'date':'2026-08-13','title':'2026년 LP성장펀드(Track 1) 출자사업 계획 공고',
                  'body':'공식 공고', 'attachment_hashes':{'official-pdf':'same-bytes'},
                  'attachment_texts':{'official-pdf':'출자 대상 벤처투자조합'}}
        self.data['priority_notices']=[document]
        fresh={key:value for key,value in document.items() if key!='attachment_texts'}
        self.report['priority_sources']={'kexim':{'notices':[fresh], 'programs':[], 'holds':[]}}
        with patch('publish_lp_programs.project_kexim',return_value=([],[])):
            data,_=prepare(self.data,self.report)
        self.assertEqual(document['attachment_texts'],data['priority_notices'][0]['attachment_texts'])
        self.assertEqual('vc_only',data['discovery_candidates'][0]['scope'])

    def test_new_official_program_is_published_without_per_notice_recipe(self):
        from services.lp.tests.test_lp_notice_terms import official, BODY
        notice=official(BODY)
        self.report['priority_sources']={'koreapost':{'notices':[notice], 'holds':[]}}
        data,pages=prepare(self.data,self.report)
        automatic=next(p for p in data['programs'] if p.get('auto_extracted'))
        self.assertEqual('koreapost-2026-domestic-coinvestment',automatic['id'])
        self.assertEqual('2,000억원 이내',automatic['commitment_label'])
        self.assertIn('program-'+automatic['id']+'.html',pages)
        self.assertIn('주목적',pages['program-'+automatic['id']+'.html'])
        # A missing source later preserves the last successful public terms.
        self.report['priority_sources']={'koreapost':{'notices':[], 'holds':[]}}
        later,_=prepare(data,self.report)
        self.assertEqual(automatic,next(p for p in later['programs'] if p['id']==automatic['id']))
        # A conflicting revision is held, rather than overwriting with a guess.
        changed={**notice,'body':notice['body']+'\n투자규모 : 총 3,000억원'}
        self.report['priority_sources']={'koreapost':{'notices':[changed], 'holds':[]}}
        revised,_=prepare(data,self.report)
        self.assertEqual(automatic,next(p for p in revised['programs'] if p['id']==automatic['id']))
        self.assertTrue(any(h['program_id']==automatic['id'] for h in revised['program_holds']))

    def test_full_prepare_fills_retained_preferred_names_and_only_refreshes_check_time(self):
        from services.lp.tests.test_koreapost_coinvestment_preferred import evidence, FAMILY
        from services.lp.tests.test_lp_notice_terms import BODY
        original, preferred = evidence(body='2026년도 ' + FAMILY + '\n' + BODY + '\n출자대상 블라인드형 기관전용 사모집합투자기구')
        source = {'notices': [original, preferred], 'holds': []}
        old_source = copy.deepcopy(source)
        for notice in old_source['notices']:
            notice.pop('detail_proof', None)
            notice.pop('attachment_proofs', None)
        self.report.update(checked_at='2026-11-09T00:00:00+09:00',
                           priority_sources={'koreapost': old_source})
        baseline, _ = prepare(self.data, self.report)
        old = next(p for p in baseline['programs'] if p['id'] == 'koreapost-2026-domestic-coinvestment')
        self.assertTrue(old['auto_extracted'])
        self.assertFalse(old.get('preferred_gps'))
        self.report.update(checked_at='2026-11-10T00:00:00+09:00',
                           priority_sources={'koreapost': source})
        data, pages = prepare(baseline, self.report)
        current = next(p for p in data['programs'] if p['id'] == old['id'])
        self.assertEqual(current['preferred_gps'], ['가나다프라이빗에쿼티'])
        self.assertEqual(current['status'], old['status'])
        self.assertEqual(current['selected_gps'], [])
        self.assertEqual(current['checked_at'], self.report['checked_at'])
        self.assertEqual({k for k in set(old) | set(current) if old.get(k) != current.get(k)},
                         {'preferred_gps', 'manager_list_sources', 'gp_tracks', 'checked_at'})
        self.assertIn('가나다프라이빗에쿼티', pages['program-' + old['id'] + '.html'])
        repeated, _ = prepare(data, self.report)
        self.assertEqual(current, next(p for p in repeated['programs'] if p['id'] == old['id']))

    def test_growth_repeated_collection_revalidates_and_preserves_last_good(self):
        from services.lp.tests.test_kgrowth_notice_terms import notice, DOCUMENT
        n=notice()
        self.report.update(checked_at='2026-11-13T18:00:00+09:00',notices=[n],
                           offering_terms={n['url']:{'commitment_amount_krw':999}})
        first,pages=prepare(self.data,self.report)
        auto=next(p for p in first['programs'] if p.get('auto_extracted'))
        self.assertEqual(auto['commitment_amount_krw'],24_000_000_000)
        self.assertEqual(auto['status'],'접수 마감')
        self.assertIn('<time>2026-12</time>',pages['program-'+auto['id']+'.html'])
        second,_=prepare(first,self.report)
        repeated=next(p for p in second['programs'] if p['id']==auto['id'])
        self.assertEqual(auto,repeated)
        self.assertFalse(any(h['program_id']==auto['id'] for h in second['program_holds']))
        broken=notice(DOCUMENT.replace('▪ 6개','▪ 7개'))
        self.report['notices']=[broken]
        third,_=prepare(second,self.report)
        self.assertEqual(auto,next(p for p in third['programs'] if p['id']==auto['id']))
        self.assertTrue(any(h['program_id']==auto['id'] for h in third['program_holds']))

    def test_growth_mixed_source_is_reviewed_without_other_bank_parser(self):
        from services.lp.tests.test_kgrowth_notice_terms import notice, DOCUMENT
        n=notice(DOCUMENT.replace('▪ 기관전용 사모집합투자기구','▪ 기관전용 사모집합투자기구, 벤처투자조합'))
        self.report.update(checked_at='2026-11-13',notices=[n])
        data,pages=prepare(self.data,self.report)
        self.assertEqual(len(data['programs']),len(self.data['programs']))
        self.assertEqual(data['discovery_candidates'][0]['scope'],'mixed_legal_forms')
        self.assertIn(n['url'],data['kgrowth_offering_terms'])
        self.assertIn('총 240억원',pages['review.html'])
        self.assertFalse(any('공동사업 조건 추출 보류' in h['reason'] for h in data['program_holds']))

    def test_growth_result_is_connected_by_business_not_notice_id(self):
        from services.lp.tests.test_kgrowth_notice_terms import notice
        n=notice();n['title']='【선정공고】'+n['title']
        result={**n,'source_id':'999999','url':n['url'].replace('76543','999999'),
                           'title':n['title'].replace('【선정공고】','【선정결과】').replace('선정계획','선정결과'),'date':'2026-12-08',
                           'attachment_texts':{},'attachment_documents':{},'attachment_hashes':{}}
        self.report.update(checked_at='2026-12-09',notices=[n,result])
        data,_=prepare(self.data,self.report)
        auto=next(p for p in data['programs'] if p.get('auto_extracted'))
        self.assertEqual(auto['status'],'선정 결과 발표')
        self.assertEqual(auto['selected_gps'],[])
        self.assertIn(result['url'],[e['url'] for e in auto['events']])

    def test_growth_amendment_or_cancellation_holds_the_original_business(self):
        from services.lp.tests.test_kgrowth_notice_terms import notice
        n=notice();n['title']='【선정공고】'+n['title']
        self.report.update(checked_at='2026-11-13',notices=[n])
        first,_=prepare(self.data,self.report)
        auto=next(p for p in first['programs'] if p.get('auto_extracted'))
        for title in (n['title']+'(수정)',n['title'].replace('선정계획 공고','선정계획 취소 공고')):
            amended={**n,'source_id':'888888','url':n['url'].replace('76543','888888'),
                     'title':title,'date':'2026-11-12'}
            self.report['notices']=[n,amended]
            data,_=prepare(first,self.report)
            self.assertEqual([auto['id']],[p['id'] for p in data['programs'] if p.get('auto_extracted')])
            self.assertEqual(auto,next(p for p in data['programs'] if p['id']==auto['id']))
            self.assertTrue(any(h['program_id']==auto['id'] and '변경' in h['reason'] for h in data['program_holds']))

    def test_shared_evidence_is_retained_without_approving_fund_terms(self):
        from services.lp.tests.test_lp_shared_notice_catalog import notice
        self.report['checked_at']='2026-10-13'
        self.report['shared_collection']={'notices':[notice()],'coverage':{'notice_count':1}}
        data,pages=prepare(self.data,self.report)
        self.assertEqual(len(self.data['programs']) + 1,len(data['programs']))
        basic = next(p for p in data['programs'] if p.get('basic_publication'))
        self.assertEqual(basic['institution_id'], 'cu')
        self.assertNotIn('commitment_amount_krw', basic)
        self.assertEqual(basic['selected_gps'], [])
        self.assertEqual(data['shared_notices'][0]['institution_id'],'cu')
        self.assertIn('신협중앙회',pages['review.html'])
        self.assertIn('공고 본문',pages['review.html'])
        self.report['shared_collection']={'notices':[]}
        again,_=prepare(data,self.report)
        self.assertEqual(again['shared_notices'],data['shared_notices'])

    def test_basic_notice_gains_terms_without_changing_url_or_duplicating(self):
        from services.lp.tests.test_lp_notice_terms import official, BODY
        n = official('운용방식: 국내 블라인드 PEF 공개모집', title='2026년 국내 신규전략 PEF 선정 공고')
        n['sha256'] = 'a' * 64
        self.report['priority_sources'] = {'koreapost': {'notices': [n], 'holds': []}}
        first, _ = prepare(self.data, self.report)
        basic = next(p for p in first['programs'] if p.get('basic_publication'))
        self.assertNotIn('commitment_amount_krw', basic)
        n['body'] += '\n' + BODY.replace('공동투자건', '혁신기업')
        self.report['priority_sources']['koreapost']['notices'] = [n]
        second, pages = prepare(first, self.report)
        matches = [p for p in second['programs'] if n['url'] in {e['url'] for e in p['events']}]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]['id'], basic['id'])
        self.assertEqual(matches[0]['commitment_amount_krw'], 200_000_000_000)
        self.assertIn('program-' + basic['id'] + '.html', pages)

if __name__=='__main__':unittest.main()


class ReportArchiveContracts(unittest.TestCase):
    """Full reports go to private Storage first; the database keeps a locator."""
    ENV = {'SUPABASE_URL': 'https://example.supabase.co', 'SUPABASE_SERVICE_ROLE_KEY': 'service',
           'SUPABASE_PUBLISHABLE_KEY': 'public'}

    def _conn(self, active=None):
        from unittest.mock import MagicMock
        conn = MagicMock()
        if active is None:
            conn.__enter__.return_value = conn
        else:
            conn.__enter__.side_effect = lambda: active.append(True) or conn
            conn.__exit__.side_effect = lambda *args: active.pop() and None
        conn.execute.return_value.fetchone.return_value = (0,)
        return conn

    def _store(self, *, active=None, wrong=False, fail=False):
        from unittest.mock import MagicMock
        import lp_report_archive
        store = MagicMock(unsafe=True)  # ArchiveStore.assert_private is a real method name
        def put(run_id, report):
            if active is not None:
                self.assertFalse(active, 'Storage upload must not hold a database connection')
            if fail:
                raise lp_report_archive.ArchiveError('archive storage request failed')
            _, metadata, _ = lp_report_archive._prepare_chunks({**report, 'changed': True} if wrong else report)
            return lp_report_archive.make_stub(run_id, metadata)
        store.put_verified.side_effect = put
        return store

    def _publish(self, report, store, conn, env=None, state=None):
        from publish_lp_programs import publish_prepared
        with patch.dict('os.environ', env if env is not None else self.ENV, clear=False), \
             patch('lp_report_archive.ArchiveStore', return_value=store), \
             patch('publish_lp_programs.connect', return_value=conn), \
             patch('publish_lp_programs.publication_revision', return_value='same'), \
             patch('publish_lp_programs.store_documents', return_value=1), \
             patch('publish_lp_programs.store_public_state', side_effect=state), \
             patch('publish_lp_programs.publication_phase') as phases:
            run_id = publish_prepared(report, {}, {}, 'same', 'multi_lp', wrap_json=lambda x: x)
        return run_id, [c.args[0] for c in phases.call_args_list]

    def test_verified_archive_replaces_full_jsonb_with_small_locator(self):
        import lp_report_archive
        active = []
        conn, store = self._conn(active), self._store(active=active)
        report = {'notices': [{'body': '한글' * 200000, 'zero': 0}], 'checked_at': '2026-11-12'}
        run_id, phases = self._publish(report, store, conn)
        queries = [c.args[0] for c in conn.execute.call_args_list]
        self.assertFalse(any('lp_collection_report_parts' in q for q in queries))
        insert = [c for c in conn.execute.call_args_list if c.args[0].startswith('INSERT INTO lp_program_private.collection_runs')]
        self.assertEqual(len(insert), 1)
        stub = json.loads(insert[0].args[1][2])
        self.assertTrue(lp_report_archive.is_archive_stub(stub))
        self.assertEqual(lp_report_archive.validate_locator(stub, run_id)['raw_bytes'],
                         len(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()))
        self.assertLess(len(insert[0].args[1][2]), 4096)
        store.assert_private.assert_called_once_with(stub, 'public')
        self.assertIn('collection_report_archive', phases)
        self.assertNotIn('collection_report_archive_fallback', phases)

    def test_archive_failures_keep_complete_database_report(self):
        cases = {'upload': dict(fail=True), 'checksum': dict(wrong=True)}
        for name, options in cases.items():
            with self.subTest(case=name):
                conn, store = self._conn(), self._store(**options)
                report = {'notices': [{'body': 'x' * 2000000}]}
                _, phases = self._publish(report, store, conn)
                parts = [c.args[1][1] for c in conn.execute.call_args_list if 'INSERT INTO pg_temp.lp_collection_report_parts' in c.args[0]]
                self.assertEqual(json.loads(''.join(parts)), report)
                self.assertIn('collection_report_archive_fallback', phases)

    def test_privacy_probe_failure_keeps_complete_database_report(self):
        import lp_report_archive
        conn, store = self._conn(), self._store()
        store.assert_private.side_effect = lp_report_archive.ArchiveError('archive is not proven inaccessible to public readers')
        _, phases = self._publish({'notices': []}, store, conn)
        self.assertTrue(any('lp_collection_report_parts' in c.args[0] for c in conn.execute.call_args_list))
        self.assertIn('collection_report_archive_fallback', phases)

    def test_storage_budget_or_missing_keys_skip_upload(self):
        conn, store = self._conn(), self._store()
        conn.execute.return_value.fetchone.return_value = (899_999_999,)
        self._publish({'notices': [{'body': 'y' * 300000}]}, store, conn)
        store.put_verified.assert_not_called()
        conn, store = self._conn(), self._store()
        with patch.dict('os.environ', {}, clear=True):
            _, phases = self._publish({'notices': []}, store, conn, env={})
        store.put_verified.assert_not_called()
        self.assertIn('collection_report_archive_fallback', phases)
        self.assertIn('READ COMMITTED', conn.execute.call_args_list[0].args[0])

    def test_later_publication_failure_rolls_back_locator_with_public_state(self):
        conn, store = self._conn(), self._store()
        with self.assertRaisesRegex(RuntimeError, 'state write failed'):
            self._publish({'notices': []}, store, conn, state=RuntimeError('state write failed'))
        self.assertIs(conn.__exit__.call_args.args[0], RuntimeError)
        conn.commit.assert_not_called()


class PublicationRunnerArchivePhases(unittest.TestCase):
    def test_runner_keeps_archive_phase_counts(self):
        sys.path.insert(0, str(SRC.parents[2]))
        from services.lp.src import lp_publication_runner as runner
        line = json.dumps({'lp_phase': 'collection_report_archive', 'seconds': 12.5,
                           'report_bytes': 106609197, 'manifest_bytes': 6797712}).encode()
        self.assertEqual(runner._phase(line)['manifest_bytes'], 6797712)
        self.assertEqual(runner._phase(b'{"lp_phase":"collection_report_archive_fallback","seconds":1}')['lp_phase'],
                         'collection_report_archive_fallback')
        self.assertLessEqual(runner.MAX_TIMEOUT_SECONDS, 900)


class GpProfileContract(unittest.TestCase):
    """GP profile links are enrichment: a GP read failure must not stop LP publication."""
    def test_rows_become_id_to_name_map(self):
        from unittest.mock import MagicMock
        import publish_lp_programs as module
        conn = MagicMock()
        conn.__enter__.return_value = conn
        conn.execute.return_value.fetchall.return_value = [('138', '에스지프라이빗에쿼티'), (None, 'x'), ('2', None)]
        with patch('publish_lp_programs.connect', return_value=conn), patch('publish_lp_programs.publication_phase') as phase:
            self.assertEqual({'138': '에스지프라이빗에쿼티'}, module.load_gp_profiles())
        self.assertIn('READ ONLY', conn.execute.call_args_list[0].args[0])
        self.assertEqual('gp_profile_contract', phase.call_args.args[0])

    def test_contract_outage_returns_no_profiles(self):
        import publish_lp_programs as module
        with patch('publish_lp_programs.connect', side_effect=OSError('down')), \
             patch('publish_lp_programs.publication_phase') as phase:
            self.assertEqual({}, module.load_gp_profiles())
        self.assertEqual('gp_profile_contract_unavailable', phase.call_args.args[0])

    def test_outage_keeps_the_last_good_gp_contract(self):
        import publish_lp_programs as module
        current = {'gp_profile_contract': {'profiles': {'138': '에스지프라이빗에쿼티'}}}
        with patch('publish_lp_programs.publication_phase') as phase:
            self.assertEqual({'138': '에스지프라이빗에쿼티'}, module.gp_profiles_or_previous({}, current))
        self.assertEqual('gp_profile_contract_previous', phase.call_args.args[0])
        self.assertEqual({'2': 'MBK'}, module.gp_profiles_or_previous({'2': 'MBK'}, current))
        with patch('publish_lp_programs.publication_phase'):
            self.assertEqual({}, module.gp_profiles_or_previous({}, {}))
