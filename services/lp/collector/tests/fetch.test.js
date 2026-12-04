'use strict';
const {test, beforeEach, afterEach} = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const {Readable} = require('node:stream');
const handler = require('../api/fetch');
const health = require('../api/health');
const LIST = 'https://www.kfcc.co.kr/mgNotice/mgNoticeList.do?schType=subject&schValue=PEF&pageNo=1';
const DETAIL = 'https://www.kfcc.co.kr/mgNotice/mgNoticeDetail.do?no=12345';
const FILE = 'https://www.kfcc.co.kr/upload/neoboard/A01/2026_%EA%B3%B5%EA%B3%A0%EB%AC%B8.pdf';
let originalFetch, originalEnv, calls;
beforeEach(() => {
  originalFetch = global.fetch;
  originalEnv = {...process.env};
  process.env.LP_SOURCE_WORKER_TOKEN = 'test-only-not-a-real-secret';
  process.env.VERCEL_REGION = 'icn1';
  process.env.SERVICE_RELEASE = 'test-release';
  calls = [];
  global.fetch = async (...args) => { calls.push(args); return new Response('official bytes'); };
});
afterEach(() => { global.fetch = originalFetch; process.env = originalEnv; });
function response() {
  return {headers: {}, setHeader(key, value) { this.headers[key] = value; }, end(body) { this.body = body; }};
}
async function invoke(body = {url: LIST}, options = {}) {
  const req = {method: 'POST', headers: {authorization: `Bearer ${process.env.LP_SOURCE_WORKER_TOKEN}`}, body, ...options};
  const res = response();
  await handler(req, res);
  return res;
}

test('missing, empty, incorrect and malformed authentication never reaches network', async () => {
  for (const headers of [{}, {authorization: ''}, {authorization: 'Bearer '}, {authorization: 'Bearer wrong'}, {authorization: ['Bearer wrong']}]) {
    assert.equal((await invoke({url: LIST}, {headers})).statusCode, 401);
  }
  delete process.env.LP_SOURCE_WORKER_TOKEN;
  assert.equal((await invoke({url: LIST})).statusCode, 401);
  assert.equal(calls.length, 0);
});

test('only authenticated POST is accepted', async () => {
  for (const method of ['GET', 'PUT', 'DELETE']) {
    const res = await invoke({url: LIST}, {method});
    assert.equal(res.statusCode, 405);
    assert.equal(res.headers.Allow, 'POST');
  }
  assert.equal(calls.length, 0);
});

test('listing, detail and PDF preserve binary bytes and verified hash', async () => {
  const bytes = Buffer.from([0x25, 0x50, 0x44, 0x46, 0, 255, 128, 10]);
  global.fetch = async (...args) => { calls.push(args); return new Response(bytes); };
  for (const url of [LIST, DETAIL, FILE]) {
    const res = await invoke({url, referer: LIST});
    assert.equal(res.statusCode, 200);
    assert.deepEqual(res.body, bytes);
    assert.equal(res.headers['Content-Type'], 'application/octet-stream');
    assert.equal(res.headers['Cache-Control'], 'no-store');
    assert.equal(res.headers['X-LP-Source-Region'], 'icn1');
    assert.equal(res.headers['X-LP-Upstream-SHA256'], crypto.createHash('sha256').update(bytes).digest('hex'));
  }
  assert.equal(calls.length, 3);
  assert.equal(calls[0][1].redirect, 'error');
  assert.equal(calls[0][1].headers.Referer, LIST);
  assert.equal(calls[0][1].signal.aborted, false);
});

test('foreign, private, HTTP, credential, port and fragment URLs are denied', async () => {
  for (const url of ['http://www.kfcc.co.kr/mgNotice/mgNoticeDetail.do?no=1',
    'https://127.0.0.1/mgNotice/mgNoticeDetail.do?no=1', 'https://www.kfcc.co.kr.evil.example/a',
    'https://user:pass@www.kfcc.co.kr/mgNotice/mgNoticeDetail.do?no=1',
    'https://www.kfcc.co.kr:444/mgNotice/mgNoticeDetail.do?no=1', `${DETAIL}#section`,
    'https://www.kfcc.co.kr./mgNotice/mgNoticeDetail.do?no=1', 'https://www.kfcc.co.kr\\@evil.example/a']) {
    assert.equal((await invoke({url})).statusCode, 400, url);
  }
  assert.equal(calls.length, 0);
});

test('unobserved routes, dot segments and encoded or double-encoded traversal are denied', async () => {
  for (const path of ['/admin', '/mgNotice/../mgNotice/mgNoticeDetail.do?no=1',
    '/upload/neoboard/A01/../secret.pdf', '/upload/neoboard/A01/%2e%2e%2fsecret.pdf',
    '/upload/neoboard/A01/%252e%252e%252fsecret.pdf', '/upload/neoboard/A01/a%2fb.pdf',
    '/upload/neoboard/A01/a%255cb.pdf', '/upload/neoboard/A02/file.pdf',
    '/upload/neoboard/A01/.hidden', '/upload/neoboard/A01/%zz.pdf']) {
    assert.equal((await invoke({url: `https://www.kfcc.co.kr${path}`})).statusCode, 400, path);
  }
  assert.equal(calls.length, 0);
});

test('strict query keys, unique keys, numeric IDs and bounded search text', async () => {
  for (const url of [DETAIL + '&extra=1', DETAIL + '&no=2', DETAIL.replace('12345', '-1'),
    DETAIL.replace('12345', '1x'), LIST.replace('subject', 'body'), LIST.replace('PEF', ''),
    LIST.replace('PEF', 'x'.repeat(51)), LIST.replace('pageNo=1', 'pageNo=a'),
    LIST + '&redirect=https://evil.example', FILE + '?download=1']) {
    assert.equal((await invoke({url})).statusCode, 400, url);
  }
  assert.equal(calls.length, 0);
});

test('referer is restricted to official MG routes and never forwarded otherwise', async () => {
  for (const referer of ['https://evil.example/', FILE, 'http://www.kfcc.co.kr/mgNotice/mgNoticeList.do', null]) {
    assert.equal((await invoke({url: DETAIL, referer})).statusCode, 400);
  }
  assert.equal(calls.length, 0);
  assert.equal((await invoke({url: DETAIL, referer: 'https://www.kfcc.co.kr/mgNotice/mgNoticeList.do'})).statusCode, 200);
});

test('malformed JSON, unknown body keys, arrays and missing URL are rejected', async () => {
  for (const body of ['{', '', 'null', '[]', {}, [], null, {url: LIST, token: 'x'}, {url: 1}]) {
    assert.equal((await invoke(body)).statusCode, 400);
  }
  assert.equal(calls.length, 0);
});

test('Vercel parsed objects, string and Buffer bodies behave identically', async () => {
  for (const body of [{url: LIST}, JSON.stringify({url: LIST}), Buffer.from(JSON.stringify({url: LIST}))]) {
    assert.equal((await invoke(body)).statusCode, 200);
  }
});

test('request stream parses incrementally and enforces the 8 KiB bound', async () => {
  const req = Readable.from([Buffer.from('{"url":"'), Buffer.from(LIST), Buffer.from('"}')]);
  req.method = 'POST'; req.headers = {authorization: `Bearer ${process.env.LP_SOURCE_WORKER_TOKEN}`};
  const res = response(); await handler(req, res); assert.equal(res.statusCode, 200);
  const oversized = Readable.from([Buffer.alloc(handler.REQUEST_LIMIT + 1, 32)]);
  oversized.method = 'POST'; oversized.headers = req.headers;
  const rejected = response(); await handler(oversized, rejected); assert.equal(rejected.statusCode, 413);
  for (const body of [' '.repeat(handler.REQUEST_LIMIT + 1), {url: LIST, x: 'x'.repeat(handler.REQUEST_LIMIT)}]) {
    assert.equal((await invoke(body)).statusCode, 413);
  }
  assert.equal(calls.length, 1);
});

test('source size is enforced on actual decoded bytes and stream is canceled', async () => {
  let canceled = false;
  global.fetch = async () => new Response(new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array(handler.SOURCE_LIMIT)); controller.enqueue(new Uint8Array(1)); },
    cancel() { canceled = true; }
  }), {headers: {'content-length': '1', 'content-encoding': 'gzip'}});
  const res = await invoke();
  assert.equal(res.statusCode, 413);
  assert.equal(canceled, true);
  assert.equal(JSON.parse(res.body).error, 'source_too_large');
});

test('every non-200 upstream status is rejected without copying its body', async () => {
  for (const status of [201, 206, 302, 400, 401, 403, 404, 500]) {
    global.fetch = async () => new Response('private upstream body', {status});
    const res = await invoke();
    assert.equal(res.statusCode, 502);
    assert.equal(res.body.includes('private upstream body'), false);
    assert.equal(res.headers['X-LP-Upstream-SHA256'], undefined);
  }
});

test('redirect exceptions and source errors return generic 502 without details', async () => {
  for (const error of [new TypeError('redirect blocked private details'), new Error('secret detail'), Object.assign(new Error('timeout'), {name: 'AbortError'})]) {
    global.fetch = async () => { throw error; };
    const res = await invoke();
    assert.equal(res.statusCode, 502);
    assert.deepEqual(JSON.parse(res.body), {error: 'source_fetch_failed'});
  }
});

test('20 second abort covers source fetching and body reading', async () => {
  const originalSet = global.setTimeout, originalClear = global.clearTimeout;
  let delay, aborted = false, cleared = false;
  global.setTimeout = (fn, ms) => { delay = ms; queueMicrotask(fn); return 1; };
  global.clearTimeout = () => { cleared = true; };
  global.fetch = async (url, options) => new Promise((resolve, reject) => {
    options.signal.addEventListener('abort', () => { aborted = true; reject(Object.assign(new Error(), {name: 'AbortError'})); });
  });
  try {
    assert.equal((await invoke()).statusCode, 502);
    assert.equal(delay, 20000); assert.equal(aborted, true); assert.equal(cleared, true);
  } finally { global.setTimeout = originalSet; global.clearTimeout = originalClear; }
});

test('health exposes only service, region and release without fetching or secrets', () => {
  const res = response(); health({}, res);
  assert.equal(res.statusCode, 200);
  assert.deepEqual(JSON.parse(res.body), {service: 'lp-source-worker', region: 'icn1', release: 'test-release'});
  assert.equal(res.body.includes(process.env.LP_SOURCE_WORKER_TOKEN), false);
  assert.equal(res.headers['Cache-Control'], 'no-store');
  assert.equal(calls.length, 0);
});

test('configured listing-base referer is allowed without inventing search parameters', async () => {
  const res = await invoke({url:LIST, referer:'https://www.kfcc.co.kr/mgNotice/mgNoticeList.do?schType=subject'});
  assert.equal(res.statusCode,200);
  assert.equal(calls.length,1);
});

const CU_BASE='https://www.cu.co.kr/cu/na/ntt/selectNttList.do?bbsId=1020&mi=100007&searchType=sj&listCo=50';
const CU_LIST=CU_BASE+'&searchValue='+encodeURIComponent('블라인드')+'&currPage=1';
const CU_DETAIL='https://www.cu.co.kr/cu/na/ntt/selectNttInfo.do?nttSn=987654321&mi=100007';
const CU_FILE='https://www.cu.co.kr/common/nttFileDownload.do?fileKey=0123456789abcdef0123456789ABCDEF';

test('CU official listing, observed detail and opaque attachment key preserve exact bytes',async()=>{
  const bytes=Buffer.from([0x25,0x50,0x44,0x46,0,255]);
  global.fetch=async(...args)=>{calls.push(args);return new Response(bytes);};
  for(const [url,referer] of [[CU_LIST,CU_BASE],[CU_DETAIL,CU_BASE],[CU_FILE,CU_DETAIL]]){
    const res=await invoke({url,referer});assert.equal(res.statusCode,200);assert.deepEqual(res.body,bytes);
    assert.equal(res.headers['X-LP-Upstream-SHA256'],crypto.createHash('sha256').update(bytes).digest('hex'));
  }
  for(const [url,options] of calls){
    assert.equal(new URL(url).hostname,'www.cu.co.kr');assert.equal(options.redirect,'error');
    assert.equal(options.headers.Authorization,undefined);assert.equal(options.headers['Accept-Encoding'],'identity');
    assert.equal(options.dispatcher,undefined);assert.equal(options.agent,undefined);
  }
});

test('CU independent audit terms and first-page probe preserve strict bounds',async()=>{
  for(const term of ['운용사','펀드','출자','']) {
    const res=await invoke({url:CU_BASE+'&searchValue='+encodeURIComponent(term)+'&currPage=1',referer:CU_BASE});
    assert.equal(res.statusCode,200);
  }
  assert.equal(calls.length,4);
  for(const [term,page] of [['','2'],['임의검색','1']]) {
    const res=await invoke({url:CU_BASE+'&searchValue='+encodeURIComponent(term)+'&currPage='+page});
    assert.equal(res.statusCode,400);
  }
  assert.equal(calls.length,4);
});

test('CU rejects foreign hosts, unconfigured boards, malformed queries, traversal and invalid file keys',async()=>{
  const invalid=[CU_LIST.replace('https:','http:'),CU_LIST.replace('www.cu.co.kr','127.0.0.1'),
    CU_LIST.replace('www.cu.co.kr','www.cu.co.kr.evil.example'),CU_LIST.replace('www.cu.co.kr','u:p@www.cu.co.kr'),
    CU_LIST.replace('www.cu.co.kr','www.cu.co.kr:444'),CU_LIST+'#section',CU_LIST.replace('bbsId=1020','bbsId=1021'),
    CU_LIST.replace('mi=100007','mi=100008'),CU_LIST.replace('searchType=sj','searchType=body'),
    CU_LIST.replace('listCo=50','listCo=100'),CU_LIST.replace('currPage=1','currPage=0'),CU_LIST.replace('currPage=1','currPage=1001'),
    CU_LIST+'&currPage=2',CU_LIST+'&extra=1',CU_BASE,CU_LIST.replace('searchValue=','unknown='),
    CU_DETAIL.replace('987654321','1x'),CU_DETAIL+'&mi=100008',CU_DETAIL+'&redirect=https://evil.example',
    CU_DETAIL.replace('/cu/na/','/cu/../cu/na/'),CU_DETAIL.replace('/cu/na/','/cu/%2e%2e/cu/na/'),
    CU_DETAIL.replace('/cu/na/','/cu/%252e%252e/cu/na/'),CU_FILE+'&extra=1',CU_FILE+'&fileKey=x',
    CU_FILE.replace('0123456789abcdef0123456789ABCDEF','../secret'),CU_FILE.replace('0123456789abcdef0123456789ABCDEF','a'.repeat(31))];
  for(const url of invalid)assert.equal((await invoke({url})).statusCode,400,url);
  assert.equal(calls.length,0);
});

test('CU rejects attachment referers and cross-institution referers before fetching',async()=>{
  for(const referer of [CU_FILE,LIST,'https://evil.example/'])assert.equal((await invoke({url:CU_LIST,referer})).statusCode,400);
  assert.equal((await invoke({url:LIST,referer:CU_BASE})).statusCode,400);assert.equal(calls.length,0);
});

test('CU upstream TLS failure, non-200 response and oversize data retain failure signals',async()=>{
  global.fetch=async()=>{throw Error('certificate verification failed private detail');};
  let res=await invoke({url:CU_LIST});assert.equal(res.statusCode,502);assert.equal(res.body.includes('private detail'),false);
  global.fetch=async()=>new Response('private error body',{status:302});
  res=await invoke({url:CU_LIST});assert.equal(res.statusCode,502);assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
  global.fetch=async()=>new Response(Buffer.alloc(handler.SOURCE_LIMIT+1));
  res=await invoke({url:CU_FILE});assert.equal(res.statusCode,413);assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
});

const KOFIA_ROOT='https://www.kofia.or.kr/brd/m_17/list.do';
const kofiaPage=page=>KOFIA_ROOT+`?page=${page}&srchFr=&srchTo=&srchWord=&srchTp=&multi_itm_seq=0&itm_seq_1=0&itm_seq_2=0&company_cd=&company_nm=`;

test('KOFIA17 permits only root and observed first three unfiltered pages with verified bytes',async()=>{
  const bytes=Buffer.from('<html><body>공식 목록</body></html>');
  global.fetch=async(...args)=>{calls.push(args);return new Response(bytes);};
  for(const url of [KOFIA_ROOT,...[1,2,3].map(kofiaPage)]){
    const res=await invoke({url,referer:KOFIA_ROOT});
    assert.equal(res.statusCode,200);assert.deepEqual(res.body,bytes);
    assert.equal(res.headers['X-LP-Upstream-SHA256'],crypto.createHash('sha256').update(bytes).digest('hex'));
  }
  assert.equal(calls.length,4);
  for(const [url,options] of calls){
    assert.equal(new URL(url).hostname,'www.kofia.or.kr');
    assert.equal(options.method,'GET');assert.equal(options.redirect,'error');
    assert.deepEqual(options.headers,{'User-Agent':'Mozilla/5.0','Accept-Encoding':'identity',Referer:KOFIA_ROOT});
    assert.equal(JSON.stringify(options.headers).includes(process.env.LP_SOURCE_WORKER_TOKEN),false);
    assert.equal(options.agent,undefined);assert.equal(options.dispatcher,undefined);
  }
});

test('KOFIA17 rejects other routes, every unexpected search field and unsafe URL before network',async()=>{
  const page=kofiaPage(2);
  const invalid=[KOFIA_ROOT.replace('https:','http:'),KOFIA_ROOT.replace('www.kofia.or.kr','127.0.0.1'),
    KOFIA_ROOT.replace('www.kofia.or.kr','www.kofia.or.kr.evil.example'),
    KOFIA_ROOT.replace('www.kofia.or.kr','u:p@www.kofia.or.kr'),
    KOFIA_ROOT.replace('www.kofia.or.kr','www.kofia.or.kr:444'),KOFIA_ROOT+'#fragment',
    KOFIA_ROOT.replace('m_17','m_95'),KOFIA_ROOT.replace('list.do','view.do?seq=12a'),
    KOFIA_ROOT.replace('list.do','download.do?file=1'),
    KOFIA_ROOT.replace('/brd/','/brd/../brd/'),KOFIA_ROOT.replace('/brd/','/%62rd/'),
    KOFIA_ROOT.replace('/brd/','/brd/%2e%2e/brd/'),KOFIA_ROOT.replace('/brd/','/brd/%252e%252e/brd/'),
    KOFIA_ROOT+'?page=1',page+'&page=1',page+'&%70age=1',page+'&extra=',
    ...['0','4','-1','02','2.0','2%00'].map(p=>kofiaPage(p))];
  for(const key of ['srchFr','srchTo','srchWord','srchTp','company_cd','company_nm'])
    invalid.push(page.replace(key+'=',key+'=arbitrary'));
  for(const key of ['multi_itm_seq','itm_seq_1','itm_seq_2'])invalid.push(page.replace(key+'=0',key+'=1'));
  for(const url of invalid)assert.equal((await invoke({url})).statusCode,400,url);
  for(const referer of [LIST,CU_BASE,'https://evil.example/',KOFIA_ROOT.replace('list.do','down.do?seq=1')])
    assert.equal((await invoke({url:page,referer})).statusCode,400);
  assert.equal(calls.length,0);
});

const KOFIA212='https://www.kofia.or.kr/brd/m_212/';
const LISTQ='company_cd=&company_nm=&itm_seq_1=0&itm_seq_2=0&multi_itm_seq=0';
const SRCH='srchFr=&srchTo=&srchTp=&srchWord=';

test('KOFIA B-8b permits m_212/m_17 listing, detail and attachment routes only',async()=>{
  const bytes=Buffer.from('<html>공식</html>');
  global.fetch=async(...args)=>{calls.push(args);return new Response(bytes);};
  const detail=KOFIA212+`view.do?${LISTQ}&seq=95&${SRCH}`;
  const valid=[[KOFIA212+'list.do'],[kofiaPage(2).replace('m_17','m_212'),KOFIA212+'list.do'],
    [KOFIA212+'view.do?seq=27'],[detail,KOFIA212+'list.do'],[detail+'&page=3'],
    [KOFIA_ROOT.replace('list.do','view.do?seq=2080')],
    [KOFIA212+'down.do?seq=27&file_seq=1',KOFIA212+'view.do?seq=27'],[KOFIA212+'down.do?seq=27',detail],
    [KOFIA212+'down.do?brd_id=www_member_notice&seq=418&data_tp=A&file_seq=1',detail]];
  for(const [url,referer] of valid)assert.equal((await invoke(referer?{url,referer}:{url})).statusCode,200,url);
  assert.equal(calls.length,valid.length);
  const invalid=[KOFIA212+'view.do',KOFIA212+'view.do?seq=',KOFIA212+'view.do?seq=1&seq=2',
    KOFIA212+'view.do?seq=1&srchWord=PE',detail.replace('srchWord=','srchWord=PE'),detail+'&page=4',
    detail.replace('multi_itm_seq=0','multi_itm_seq=1'),KOFIA212+'view.do?seq=1&extra=',
    KOFIA212+'down.do',KOFIA212+'down.do?seq=1&file_seq=x',KOFIA212+'down.do?brd_id=a%2Fb&seq=1&data_tp=A&file_seq=1',
    KOFIA212+'down.do?brd_id=a&seq=1&data_tp=AB&file_seq=1',KOFIA212+'down.do?brd_id=a&seq=1&file_seq=1',KOFIA212+'down.do?seq=1&file_seq=1&name=a',
    KOFIA212+'down.do?file_seq=1',KOFIA212+'write.do?seq=1',KOFIA212+'../m_95/view.do?seq=1',
    'https://www.kofia.or.kr/brd/m_95/view.do?seq=1','https://www.kofia.or.kr/brd/m_212/view.do?seq=1#x'];
  for(const url of invalid)assert.equal((await invoke({url})).statusCode,400,url);
  assert.equal((await invoke({url:KOFIA212+'view.do?seq=1',referer:KOFIA212+'down.do?seq=1'})).statusCode,400);
  assert.equal(calls.length,valid.length);
});

test('KOFIA17 authentication, partial HTTP and stream failures never return a valid hash',async()=>{
  assert.equal((await invoke({url:KOFIA_ROOT},{headers:{authorization:'Bearer wrong'}})).statusCode,401);
  assert.equal(calls.length,0);
  for(const status of [206,302,403,500]){
    global.fetch=async()=>new Response('private upstream error',{status});
    const res=await invoke({url:KOFIA_ROOT});assert.equal(res.statusCode,502);
    assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
    assert.equal(res.body.includes('private'),false);
  }
  global.fetch=async()=>new Response(new ReadableStream({start(controller){
    controller.enqueue(new TextEncoder().encode('<html>partial'));
    controller.error(Error('private stream failure'));
  }}));
  const res=await invoke({url:KOFIA_ROOT});assert.equal(res.statusCode,502);
  assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
  assert.deepEqual(JSON.parse(res.body),{error:'source_fetch_failed'});
});

test('KOFIA17 keeps decoded 3MiB limit and the 20 second abort',async()=>{
  global.fetch=async()=>new Response(Buffer.alloc(handler.SOURCE_LIMIT+1));
  let res=await invoke({url:kofiaPage(3)});assert.equal(res.statusCode,413);
  assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
  const originalSet=global.setTimeout,originalClear=global.clearTimeout;
  let delay,cleared=false;
  global.setTimeout=(fn,ms)=>{delay=ms;queueMicrotask(fn);return 1;};
  global.clearTimeout=()=>{cleared=true;};
  global.fetch=async(url,options)=>new Promise((resolve,reject)=>{
    options.signal.addEventListener('abort',()=>reject(Error('timeout private detail')));
  });
  try{
    res=await invoke({url:KOFIA_ROOT});assert.equal(res.statusCode,502);
    assert.equal(delay,20000);assert.equal(cleared,true);
    assert.equal(res.headers['X-LP-Upstream-SHA256'],undefined);
  }finally{global.setTimeout=originalSet;global.clearTimeout=originalClear;}
});
