"""Read-only rolling-year official listing inventory, never publication approval.

Keep every fetched listing, including pages with no selected detail. Observed
query boundaries and archive/public matches are evidence, not market recall.
"""
from __future__ import annotations
import argparse
from collections import Counter, deque
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

try:
    from . import collect_lp_institution_boards as boards
    from .audit_lp_discovery_coverage import extract_known, title_scope
    from .lp_board_adapters_pensions import _Document
    from .lp_notice_triage import notice_stage
    from .kgrowth_listing import parse_listing as growth_rows
    from .ktcu_listing import parse_rows as ktcu_rows, last_page as ktcu_last_page
except ImportError:
    import collect_lp_institution_boards as boards
    from audit_lp_discovery_coverage import extract_known, title_scope
    from lp_board_adapters_pensions import _Document
    from lp_notice_triage import notice_stage
    from kgrowth_listing import parse_listing as growth_rows
    from ktcu_listing import parse_rows as ktcu_rows, last_page as ktcu_last_page

ROOT = Path(__file__).resolve().parents[3]
CORE = {
    'kgrowth': 'https://www.kgrowth.or.kr/notice.asp?str_type=1&tab=1',
    'ktcu': 'https://www.ktcu.or.kr/PPW-CSB-000101',
    'koreapost': 'https://www.kpasset.go.kr/board.es?mid=a10510000000&bid=0041',
    'kexim': 'https://www.koreaexim.go.kr/HPHKBI039M01',
}
HOSTS = {'kgrowth':'kgrowth.or.kr','ktcu':'ktcu.or.kr','koreapost':'kpasset.go.kr',
         'kexim':'koreaexim.go.kr','nps':'fund.nps.or.kr','cwma':'cw.or.kr','nh_central':'nonghyup.com','suhyup':'suhyup.co.kr','poba':'poba.or.kr','pmaa':'pmaa.or.kr',
         'tp':'tp.or.kr','cu':'cu.co.kr','kfcc':'kfcc.co.kr','kdb':'kdb.co.kr','ibk':'ibk.co.kr', 'pck_pension':'pension.or.kr', 'sema':'sema.or.kr', 'geps':'geps.or.kr', 'kamco':'kamco.or.kr', 'kbiz':'kbiz.or.kr', 'mmaa':'mmaa.or.kr', 'kfinco':'kfinco.co.kr', 'moel_eif':'moel.go.kr', 'moel_iaci':'moel.go.kr'}


def window(as_of):
    end = date.fromisoformat(as_of)
    return (end-timedelta(days=364)).isoformat(), end.isoformat()


def notice_key(institution, url):
    """Use validated official route/identifier; ignore pagination presentation."""
    p = urlsplit(url)
    if (p.scheme != 'https' or p.hostname not in {HOSTS.get(institution), 'www.'+HOSTS.get(institution,'')}
            or p.username or p.password or p.port not in {None,443}):
        raise ValueError('official notice identity host mismatch')
    q = parse_qs(p.query, keep_blank_values=True)
    if institution=='nh_central':
        board,query=boards.nh.validate(url,{'institution_id':institution},True)
        return 'nh_central:'+board+':'+query['blbdSqno']
    if institution=='suhyup':
        identifier,_=boards.suhyup.validate(url,{'institution_id':institution},True)
        return 'suhyup:'+identifier
    if institution == 'cwma':
        query = boards.cwma.validate(url,{'institution_id':'cwma','listing_url':boards.cwma.BASE+'/board.do'},True)
        return 'cwma:'+query['boardNo']
    if institution == 'nps':
        query = boards.nps.validate(url,{'institution_id':'nps','listing_url':boards.nps.BASE+boards.nps.LIST},True)
        return 'nps:'+query['hmpgBbsCd']+':'+query['pstId']
    if institution == 'pck_pension':
        canonical = boards.pck.canonical_notice(url)
        return institution + ':' + parse_qs(urlsplit(canonical).query)['seq'][0]
    if institution == 'geps':
        pp,_ = boards.geps.validate(url, {'institution_id':'geps','listing_url':boards.geps.BASE+boards.geps.PATH}, True)
        return institution + ':' + pp.path.rsplit('/',1)[1]
    if institution == 'kfinco':
        return institution + ':' + boards.kfinco._public_identifier(url)
    if institution == 'sema':
        query = boards.sema._url(url, boards.sema.BOARD + 'view.do')
        ident = query.get('nttId', [''])[0]
        if not ident.isdigit():
            raise ValueError('invalid SEMA notice identifier')
        return institution + ':' + ident
    query_routes = {'kgrowth':('/notice_view.asp','idx'), 'koreapost':('/board.es','list_no'),
                    'poba':('/bbs/selectNttDetail','sechBbstSeq'),
                    'pmaa':('/www/1461128463820/bbs.do','bbsIdx'),
                    'tp':('/tp-kr/bbs/i-151/detail.do','ntt_sn'),
                    'cu':('/cu/na/ntt/selectNttInfo.do','nttSn'),
                    'kfcc':('/mgNotice/mgNoticeDetail.do','no'),
                    'ibk':('/cyber/noticeDetailCyber.ibk','srno'),
                    'kamco':('/portal/bbs/view.do','bIdx'),
                    'kbiz':('/ko/contents/bbs/view.do','seq'),
                    'mmaa':('/web/contents/notice.do','id'),
                    'moel_eif':('/info/astmgmt/employ/imchaeBbsView.do','bbs_seq'),
                    'moel_iaci':('/info/astmgmt/employ/imchaeBbsView.do','bbs_seq')}
    if institution in {'ktcu','kexim'}:
        prefix='/PPW-CSB-000101/' if institution=='ktcu' else '/HPHKBI039M01/'
        ident=p.path[len(prefix):] if p.path.startswith(prefix) else ''
    elif institution=='kdb':
        if p.path!='/BOUBUF02N00.act' or len(q.get('_PARM_DATA',[]))!=1:
            raise ValueError('invalid KDB notice identity')
        payload=json.loads(q['_PARM_DATA'][0])
        # The press-release board (SMR024) is read only by the 2020+ history walk; its
        # keys stay apart from the notice board so they never match a public notice.
        if payload.get('ITR_BLB_ID')=='SMR024' and payload.get('FIRST_MENU_ID')=='CHBIPR25N00':
            institution='kdb_press'
        elif payload.get('ITR_BLB_ID')!='STD119' or payload.get('FIRST_MENU_ID','CHBIPR23N00')!='CHBIPR23N00':raise ValueError('KDB board mismatch')
        ident=payload.get('ITR_NAC_ID_MNG_SNO','')
    else:
        route,field=query_routes.get(institution,('',''))
        if p.path!=route or len(q.get(field,[]))!=1:raise ValueError('invalid official notice route')
        if institution=='koreapost' and q.get('bid')!=['0041']:raise ValueError('Korea Post board mismatch')
        if institution=='ibk' and q.get('pageId')!=['IR03010400']:raise ValueError('IBK board mismatch')
        if institution=='kamco' and (q.get('ptIdx')!=['380'] or q.get('mId')!=['0701010000']):raise ValueError('KAMCO board mismatch')
        if institution=='kbiz' and q.get('mnSeq')!=['211']:raise ValueError('KBIZ board mismatch')
        if institution=='mmaa' and q.get('schM')!=['view']:raise ValueError('MMAA detail mismatch')
        expected={'poba':{'sechBbsSeq':'10'},'cu':{'bbsId':'1020','mi':'100007'},
                  'kgrowth':{'str_type':'1','tab':'1'},'pmaa':{'type':'view'}}
        for board_field,value in expected.get(institution,{}).items():
            if board_field in q and q[board_field]!=[value]:raise ValueError('official notice board mismatch')
        ident=q[field][0]
    if not isinstance(ident,str) or not ident.isdigit():raise ValueError('invalid official notice identifier')
    return institution+':'+ident


def _date(text):
    values={date(*map(int,m)).isoformat() for m in re.findall(r'(?<!\d)(20\d{2})[.\-/]\s*(\d{1,2})[.\-/]\s*(\d{1,2})(?!\d)',text)}
    if len(values)!=1:raise ValueError('missing or conflicting listing date')
    return values.pop()


def core_rows(institution, html, url):
    if institution == 'kgrowth':
        return [{**row, 'source_id': notice_key(institution, row['url'])} for row in growth_rows(html, url)]
    if institution == 'ktcu':
        return ktcu_rows(html,url)
    if '</html>' not in html.lower():raise ValueError('incomplete official listing')
    root=_Document(html).root
    nodes=root.nodes('li') if institution=='ktcu' else root.nodes('div','notice-list-item') if institution=='kexim' else root.nodes('tr')
    rows=[]
    if institution=='koreapost':
        q=parse_qs(urlsplit(url).query)
        for key in ('keySDate','keyEDate'):
            inputs=[n.attrs.get('value') for n in root.nodes('input') if n.attrs.get('name',n.attrs.get('id'))==key]
            if q.get(key) and (len(q[key])!=1 or not inputs or any(value!=q[key][0] for value in inputs)):
                raise ValueError('Korea Post date filter not echoed')
    for node in nodes:
        anchor=None;target=None
        for a in node.nodes('a'):
            href=a.attrs.get('href','')
            if institution=='ktcu':
                m=re.fullmatch(r"javascript:fn_view\('(\d+)'\);?",href)
                if m:target='https://www.ktcu.or.kr/PPW-CSB-000101/'+m[1]
            else:
                candidate=urljoin(url,href)
                try:notice_key(institution,candidate);target=candidate
                except (ValueError,KeyError,TypeError):continue
            if target:anchor=a;break
        if anchor is None:continue
        stamp=_date(node.clean())
        title=anchor.attrs.get('title') or anchor.clean()
        if not title:raise ValueError('missing listing title')
        num=next((n.clean() for n in node.nodes('span','num')), '')
        pinned=(not num.isdigit()) if institution=='ktcu' else (institution=='kexim' and any(n.attrs.get('alt')=='공지' for n in node.nodes('img')))
        rows.append({'source_id':notice_key(institution,target),'title':title,'date':stamp,'url':target,'pinned':pinned})
    if not rows:
        if institution=='ktcu':containers=[n for n in root.nodes('ul') if n.attrs.get('id')=='ulList']
        elif institution=='kexim':containers=list(root.nodes('div','notice-list'))
        else:
            containers=[n for n in root.nodes('table') if {'제목','첨부'}.issubset({h.clean() for h in n.nodes('th')})]
        empty_pattern=r'(?:등록된|검색된|조회된)\s*(?:게시물|게시글|자료|내용|결과)(?:이|가)?\s*없'
        if not containers or not all(re.search(empty_pattern,n.clean()) for n in containers):
            raise ValueError('not a confirmed empty official listing')
    return rows


def _query(url, values):
    p=urlsplit(url);q=dict(parse_qsl(p.query,keep_blank_values=True));q.update(values)
    return urlunsplit(p._replace(query=urlencode(q)))


def core_last_page(institution, html, url):
    if institution=='koreapost':
        try:from .collect_koreapost_program import _listing_last_page
        except ImportError:from collect_koreapost_program import _listing_last_page
        return _listing_last_page(html,url)
    if institution=='ktcu':return ktcu_last_page(html,url)
    return None


def streams(institution, config, start, end):
    if institution in CORE:
        return ['PEF','블라인드'] if institution=='ktcu' else ['']
    return config.get('searches',config.get('search_terms',[]))



def query_plan(institution, config, start, end, *, independent=False, max_pages=20):
    """Use an audit policy separate from the production title allowlist."""
    if institution=='nh_central':
        plans=([{'term':'','kind':'latest_board_probe','limit':1}]+[
            {'term':term,'kind':'independent_title_query','limit':max_pages} for term in ('운용사','펀드','출자')]
            if independent else [{'term':term,'kind':'configured','limit':max_pages} for term in streams(institution,config,start,end)])
        return [{**plan,'listing_url':base} for base in config.get('listing_urls',[config['listing_url']]) for plan in plans]
    if not independent:
        return [{'term':term,'kind':'configured','limit':max_pages}
                for term in streams(institution,config,start,end)]
    if institution in CORE or institution in {'moel_eif','moel_iaci','nps','cwma'}:
        return [{'term':'','kind':'board_listing','limit':max_pages}]
    if institution == 'kfinco':
        # This public transport has only one observed, allowlisted API query.
        # Do not widen it or call its restricted rows to claim independent recall.
        return [{'term':term,'kind':'restricted_public_api','limit':config['pages']}
                for term in streams(institution,config,start,end)]
    if institution in {'kdb','ibk','kfcc'}:
        return [{'term':term,'kind':'independent_title_query','limit':max_pages}
                for term in ('운용사','펀드','출자')]
    return ([{'term':'','kind':'latest_board_probe','limit':1}]
            + [{'term':term,'kind':'independent_title_query','limit':max_pages}
               for term in ('운용사','펀드','출자')])

def page_url(institution, config, term, page, start, end, *, listing_url=None):
    if listing_url is not None:
        if institution!='nh_central':raise ValueError('unsupported multi-board inventory')
        boards.nh.validate(listing_url,config)
        config={**config,'listing_url':listing_url}
    if institution=='kgrowth':return _query(CORE[institution],{'page':page})
    if institution=='ktcu':return _query(CORE[institution],{'srchKey':'sj','srchText':term,'curPage':page})
    if institution=='koreapost':return _query(CORE[institution],{'keySDate':start,'keyEDate':end,'nPage':page})
    if institution=='kexim':return _query(CORE[institution],{'curPage':page})
    if institution in {'kdb','ibk'}:
        request=boards.banks.listing_requests({**config,'pages':1,'search_terms':[term]})[0]['url']
        if institution=='ibk':return _query(request,{'pageNum':page})
        p=urlsplit(request);payload=json.loads(parse_qs(p.query)['_JSON_'][0]);payload['HEADER_STD_WEB']['REQ_PAGE_NO']=page
        return _query(request,{'_JSON_':json.dumps(payload,ensure_ascii=False)})
    values={config['search_param']:term,config['page_param']:page}
    if institution=='nh_central':values['searchCnd']='1' if term else '0'
    return _query(config['listing_url'],values)


def kexim_fetcher():
    try:from .collect_kexim_programs import _official_fetch
    except ImportError:from collect_kexim_programs import _official_fetch
    cookies={}
    return lambda url:_official_fetch(url,cookies)


def known_keys(documents):
    result=set()
    for document in documents:
        for institution,_,url in extract_known(document):
            if url:
                try:result.add(notice_key(institution,url))
                except (ValueError,TypeError,KeyError):pass
    return result


def audit(baseline, archived=(), *, as_of=None, max_pages=20, page_budget=100,
          configs=None, scope=None, fetch_factory=None, independent=False, start=None, keep_html=False):
    """Recent-365-day audit, or with `start` a fixed-start history probe.

    History mode (user decision 2026-11-14: every PE notice since 2020-01-01) keeps the
    same parsers and boundaries but allows deeper paging and keeps only list rows,
    not page HTML, in the report.
    """
    as_of=as_of or datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat()
    history=start is not None
    if history:
        start,end=date.fromisoformat(start).isoformat(),date.fromisoformat(as_of).isoformat()
        if not '2015-01-01'<=start<end:raise ValueError('history start invalid')
    else:start,end=window(as_of)
    page_cap,budget_cap,byte_cap=(150,4000,512*1024*1024) if history else (20,200,32*1024*1024)
    if not 1<=max_pages<=page_cap or not 1<=page_budget<=budget_cap:raise ValueError('inventory safety budget invalid')
    # Pending institutions are read-only screening targets, not daily publication.
    configs=boards.load_configs(include_pending=True) if configs is None else configs
    scope=json.loads((ROOT/'data/lp_blind_contest_scope.json').read_text()) if scope is None else scope
    public=known_keys([{'programs':baseline.get('programs',[])}]);stored=known_keys([baseline,*archived])
    report={'as_of':as_of,'window':{'start':start,'end':end,'days':(date.fromisoformat(end)-date.fromisoformat(start)).days+1,'history':history},'purpose':'Read-only official discovery audit; no publication or market recall claim',
            'query_policy':'independent_v1' if independent else 'configured',
            'market_recall':None,'institutions':[],'receipts':[],'holds':[]}
    names={}
    for path in (ROOT/'data').glob('lp_blind_contest_screening_*.json'):
        names.update({n['institution_id']:n['name'] for n in json.loads(path.read_text()).get('institutions',[])})
    targets=list(dict.fromkeys(scope['confirmed_institution_ids']+scope['priority_verification_ids']))
    contexts={};queue=deque();cache={};body_bytes=0
    for institution in targets:
        config=configs.get(institution) or ({'institution_id':institution,'listing_url':CORE[institution]} if institution in CORE else None)
        query_scope=('restricted_public_api' if independent and institution=='kfinco' else
                     'independent_title_queries' if independent and institution in {'kdb','ibk','kfcc'} else
                     'independent_title_queries_with_latest_probe' if independent and institution not in CORE and institution not in {'moel_eif','moel_iaci','nps','cwma'} else
                     'board_listing' if institution in {'kgrowth','koreapost','kexim'} or independent else 'configured_title_queries')
        entry={'institution_id':institution,'name':names.get(institution,institution),'role':'confirmed' if institution in scope['confirmed_institution_ids'] else 'verification',
               'status':'inventory_not_connected','query_scope':query_scope,
               'independent_query_available':independent and institution!='kfinco' and config is not None,
               'queries':[],'rows':[],'counts':None,'market_recall':None}
        report['institutions'].append(entry)
        if config is None:continue
        if fetch_factory:fetch=fetch_factory(institution,config)
        elif institution=='kexim':fetch=kexim_fetcher()
        else:
            session=boards.Session(config)
            fetch=lambda url,s=session,c=config:s(url,c['listing_url'])
        contexts[institution]={'config':config,'entry':entry,'fetch':fetch,'observed':{},'failed':False}
        for plan in query_plan(institution,config,start,end,independent=independent,max_pages=max_pages):
            query={'term':plan['term'],'kind':plan['kind'],'limit':plan['limit'],'pages':[],
                   'boundary':'global_page_budget','minimum_date':None,'maximum_date':None}
            if 'listing_url' in plan:query['listing_url']=plan['listing_url']
            entry['queries'].append(query)
            queue.append((institution,query,1,set()))
    initial={institution:deque() for institution in contexts}
    for request in queue:initial[request[0]].append(request)
    queue.clear()
    while any(initial.values()):
        for pending in initial.values():
            if pending:queue.append(pending.popleft())
    # Breadth-first requests give every connected institution a first page
    # before any broad query consumes the remaining budget on its history.
    requests=0
    while queue and requests<page_budget:
        institution,query,page,seen=queue.popleft();ctx=contexts[institution];config=ctx['config']
        url=config['listing_url'];requests+=1
        try:
            extra={'listing_url':query['listing_url']} if 'listing_url' in query else {}
            url=page_url(institution,config,query['term'],page,start,end,**extra)
            if url not in cache:
                raw=ctx['fetch'](url);body_bytes+=len(raw)
                if body_bytes>byte_cap:raise ValueError('inventory total body budget exceeded')
                cache[url]=raw
            raw=cache[url]
            html=raw.decode('utf-8') if institution=='kdb' or config.get('response_format')=='json' else boards.decode_html(raw)
            receipt_html=html
            if institution=='kfinco':
                # Never retain restricted title/body/files in an audit artifact.
                receipt_html=boards.kfinco.listing_receipt(html,url,config)
            receipt={'institution_id':institution,'term':query['term'],'kind':query['kind'],'page':page,'url':url,'html':receipt_html,
                     'sha256':hashlib.sha256(receipt_html.encode()).hexdigest(),'row_count':None}
            if institution=='kfinco':receipt['response_sha256']=hashlib.sha256(raw).hexdigest()
            if history and not keep_html:receipt['html']=None  # rows are kept below; page HTML would be hundreds of MB
            report['receipts'].append(receipt);query['pages'].append(len(report['receipts'])-1)
            rows=core_rows(institution,html,url) if institution in CORE else boards.adapter(config).parse_listing(html,url,config)
            receipt['row_count']=len(rows)
            ids={notice_key(institution,row['url']) for row in rows}
            if rows and not ids-seen:query['boundary']='repeated_page';continue
            seen.update(ids)
            for row in rows:
                stamp=date.fromisoformat(row['date']).isoformat()
                query['minimum_date']=min(query['minimum_date'] or stamp,stamp)
                query['maximum_date']=max(query['maximum_date'] or stamp,stamp)
                if start<=stamp<=end and ('institution_id' not in row or row['institution_id']==institution):
                    key=notice_key(institution,row['url']);item={**row,'source_id':key}
                    old=ctx['observed'].get(key)
                    if old and any(old[k]!=item[k] for k in ('title','date')):raise ValueError('conflicting official listing metadata')
                    item['observed_in_queries']=(old or {}).get('observed_in_queries',[])+[{'term':query['term'],'kind':query['kind']}]
                    item['receipt_index']=(old or {}).get('receipt_index',len(report['receipts'])-1)
                    ctx['observed'][key]=item
            regular=[row for row in rows if not row.get('pinned')]
            if not rows:query['boundary']='confirmed_empty'
            elif institution in CORE and (last:=core_last_page(institution,html,url)) is not None and page==last:
                query['boundary']='observed_final_page'
            elif institution not in CORE and hasattr(boards.adapter(config),'last_page') and page==boards.adapter(config).last_page(html,url,config):
                query['boundary']='observed_final_page'
            elif institution=='ibk' and (last:=boards.banks.ibk_last_page(html,url,config)) is not None and page==last:
                query['boundary']='observed_final_page'
            elif regular and all(row['date']<start for row in regular):query['boundary']='observed_older_page'
            elif query['kind']=='latest_board_probe':query['boundary']='latest_board_probe'
            elif page>=query['limit']:query['boundary']='page_limit'
            else:
                query['boundary']='global_page_budget'
                queue.append((institution,query,page+1,seen))
        except Exception as error:
            query['boundary']='source_error';ctx['failed']=True
            report['holds'].append({'institution_id':institution,'url':url,'error':str(error)})
        if body_bytes>byte_cap:break
        if history:cache.pop(url,None)
    for institution,ctx in contexts.items():
        entry=ctx['entry'];observed=ctx['observed']
        for key,row in observed.items():
            scope_label,_=title_scope(row['title']);stage=notice_stage(row['title'])
            relevant=bool(re.search(r'펀드|출자|블라인드|운용사|사모|(?<![A-Za-z])PEF?(?![A-Za-z])',row['title'],re.I))
            disposition='public_linked' if key in public else 'archived_unpublished' if key in stored else 'not_in_archive'
            entry['rows'].append({k:row[k] for k in ('source_id','date','title','url','observed_in_queries','receipt_index')}|{'title_scope':scope_label,'stage':stage,'relevant':relevant,'disposition':disposition})
        entry['rows'].sort(key=lambda r:(r['date'],r['source_id']),reverse=True)
        limited=any(q['boundary'] in {'page_limit','repeated_page','global_page_budget'} for q in entry['queries'])
        entry['status']='source_error' if ctx['failed'] else 'query_limit' if limited or not entry['queries'] else 'observed_query_boundary'
        entry['counts']={'observed_recent_rows':len(observed),'relevant_rows':sum(r['relevant'] for r in entry['rows']),
                         'unarchived_relevant':sum(r['relevant'] and r['disposition']=='not_in_archive' for r in entry['rows']),
                         'explicit_pe_blind_unarchived':sum(r['relevant'] and r['disposition']=='not_in_archive' and r['title_scope']=='pe_blind_title' for r in entry['rows']),
                         'by_disposition':dict(Counter(r['disposition'] for r in entry['rows']))}
        if not any(report['receipts'][i]['row_count'] is not None for q in entry['queries'] for i in q['pages']):entry['counts']=None
    report['summary']={'institutions':len(targets),'audited':sum(e['counts'] is not None for e in report['institutions']),
                       'unconnected':sum(e['status']=='inventory_not_connected' for e in report['institutions']),
                       'unmeasured':sum(e['counts'] is None for e in report['institutions']),'pages':len(report['receipts']),
                       'requests':requests,'source_errors':len(report['holds']),
                       'limited_institutions':[e['institution_id'] for e in report['institutions'] if e['status']=='query_limit'],
                       'independent_unavailable':[e['institution_id'] for e in report['institutions'] if independent and not e['independent_query_available']],
                       'unarchived_relevant':sum((e['counts'] or {}).get('unarchived_relevant',0) for e in report['institutions'])}
    candidates=[r for e in report['institutions'] for r in e['rows'] if r['relevant'] and r['disposition']=='not_in_archive']
    report['summary']['unarchived_by_title_scope']=dict(Counter(r['title_scope'] for r in candidates))
    return report


def markdown(report):
    lines=['# 최근 365일 공식 공고 대조',f"기간: {report['window']['start']} ~ {report['window']['end']}",'',
           '공식 목록에서 관측한 자료를 보관 자료·공개 원문 링크와 비교했습니다. 검색어·페이지 상한·미연결 기관과 범위 미확인 자료가 있어 전체 시장 수집률은 계산하지 않습니다. 누락 후보를 자동 공개하지 않습니다.','',
           '자료 수는 사업 수가 아닙니다. 서로 다른 기관의 공동사업 공고도 이 목록에서는 각 공식 문서로 구분합니다.','',
           '| 기관 | 검색 범위 | 탐색 상태 | 기간 내 목록 | 보관에 없는 관련 자료 |','| --- | --- | --- | ---: | ---: |']
    labels={'inventory_not_connected':'공식 목록 대조 미연결','observed_query_boundary':'조회 경계 확인','query_limit':'조회 한도/반복 확인 필요','source_error':'접속/판독 오류'}
    for e in report['institutions']:
        c=e['counts'];search={'board_listing':'게시판 목록','independent_title_queries':'독립 일반검색','independent_title_queries_with_latest_probe':'독립 일반검색·최신 목록','restricted_public_api':'제한된 공개 API'}.get(e['query_scope'],'설정 검색어')
        lines.append(f"| {e['name']} | {search} | {labels[e['status']]} | {c['observed_recent_rows'] if c else '미측정'} | {c['unarchived_relevant'] if c else '미측정'} |")
    scopes=report['summary']['unarchived_by_title_scope']
    lines+=['','## 원문 판독 대상',
            f"보관에 없는 제목 후보: PE 블라인드 명시 {scopes.get('pe_blind_title',0)}건, 범위 미확인 {scopes.get('scope_unconfirmed',0)}건, PE/VC 혼합 {scopes.get('mixed_pe_vc',0)}건. 제목상 범위 외 {scopes.get('outside_policy',0)}건과 VC {scopes.get('vc_explicit',0)}건은 아래에서 제외했습니다. 전체 목록은 JSON에 보존합니다.",
            '국내 PE 블라인드 모집 여부·재공고·후속 단계는 공식 본문 확인이 필요하며 확정 누락 사업 수가 아닙니다.','']
    for e in report['institutions']:
        for r in e['rows']:
            if r['relevant'] and r['disposition']=='not_in_archive' and r['title_scope'] not in {'outside_policy','vc_explicit'}:
                title=r['title'].replace('[','(').replace(']',')').replace('|',' ')
                lines.append(f"- {e['name']} · {r['date']} · {r['stage']} · [{title}]({r['url']})")
    if report['holds']:lines+=['','접속/판독 실패가 있는 기관은 0건으로 해석하지 않습니다.']
    return '\n'.join(lines)+'\n'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline',type=Path,required=True)
    parser.add_argument('--archive',type=Path,action='append',default=[])
    parser.add_argument('--as-of')
    parser.add_argument('--max-pages',type=int,default=20)
    parser.add_argument('--independent',action='store_true',help='Compare broad queries independently of collector search terms')
    parser.add_argument('--page-budget',type=int,default=100)
    parser.add_argument('--start',help='Fixed history start (YYYY-MM-DD); omit for the recent 365-day audit')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--markdown',type=Path,required=True)
    args=parser.parse_args()
    report=audit(json.loads(args.baseline.read_text()),[json.loads(p.read_text()) for p in args.archive],as_of=args.as_of,max_pages=args.max_pages,page_budget=args.page_budget,independent=args.independent,start=args.start)
    args.output.parent.mkdir(parents=True,exist_ok=True);args.markdown.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');args.markdown.write_text(markdown(report))
    print(json.dumps(report['summary'],ensure_ascii=False))


if __name__=='__main__':main()
