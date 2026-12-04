'use strict';
const {test, beforeEach, afterEach} = require('node:test');
const assert = require('node:assert/strict');
const handler = require('../api/fetch');
const ROOT = 'https://www.sema.or.kr/sema/bbs/B0000022/list.do?menuNo=200017&optn1=S&searchCnd=1';
const listing = (word, page = 1) => ROOT + '&searchWrd=' + encodeURIComponent(word) + '&pageIndex=' + page;
const DETAIL = 'https://www.sema.or.kr/sema/bbs/B0000022/view.do?nttId=36040&menuNo=200017&searchWrd=%ED%8E%80%EB%93%9C&searchCnd=1&optn1=S&pageIndex=2';
const SHORT = 'https://www.sema.or.kr/sema/bbs/B0000022/view.do?nttId=36040&menuNo=200017';
const FILE = 'https://www.sema.or.kr/sema/cmmn/file/fileDown.do?menuNo=200017&atchFileId=00000000000000000000000000006689&fileSn=1';
let originalFetch, originalEnv, calls;
beforeEach(() => {
  originalFetch = global.fetch; originalEnv = {...process.env};
  process.env.LP_SOURCE_WORKER_TOKEN = 'test-only-not-a-real-secret'; process.env.VERCEL_REGION = 'icn1';
  calls = []; global.fetch = async (...args) => { calls.push(args); return new Response('official SEMA'); };
});
afterEach(() => { global.fetch = originalFetch; process.env = originalEnv; });
async function invoke(body) {
  const res = {headers: {}, setHeader(k, v) { this.headers[k] = v; }, end(b) { this.body = b; }};
  await handler({method: 'POST', headers: {authorization: `Bearer ${process.env.LP_SOURCE_WORKER_TOKEN}`}, body}, res);
  return res;
}

test('SEMA board listing, detail and file routes pass with redirect refusal', async () => {
  const cases = [[listing('블라인드'), ROOT], [listing('', 1), ROOT], [listing('운용사', 999), ROOT],
    [DETAIL, listing('펀드', 2)], [SHORT, undefined], [FILE, DETAIL]];
  for (const [url, referer] of cases) {
    const res = await invoke(referer ? {url, referer} : {url});
    assert.equal(res.statusCode, 200, url);
  }
  assert.equal(calls.length, cases.length);
  for (const [url, options] of calls) {
    assert.equal(new URL(url).hostname, 'www.sema.or.kr'); assert.equal(options.redirect, 'error');
  }
});

test('SEMA rejects other boards, searches, pages and unsafe URLs before network', async () => {
  const invalid = [ROOT, listing('임의'), listing('블라인드', 0), listing('블라인드', 1000), listing('블라인드', '02'),
    listing('블라인드').replace('B0000022', 'B0000024'), listing('블라인드').replace('menuNo=200017', 'menuNo=200018'),
    listing('블라인드').replace('optn1=S', 'optn1=A'), listing('블라인드') + '&extra=1', listing('블라인드') + '&pageIndex=1',
    listing('블라인드').replace('https:', 'http:'), listing('블라인드').replace('www.sema.or.kr', 'www.sema.or.kr:444'),
    listing('블라인드') + '#x', listing('블라인드').replace('/sema/bbs/', '/sema/%62bs/'),
    listing('블라인드').replace('/sema/bbs/', '/sema/../sema/bbs/'), 'https://www.sema.or.kr/',
    SHORT.replace('36040', 'x1'), SHORT + '&searchWrd=', FILE.replace('fileSn=1', 'fileSn=1a'),
    FILE.replace('menuNo=200017&', ''), FILE + '&extra=1', 'https://maintenance.kisti.re.kr/sema_work_261201.html'];
  for (const url of invalid) assert.equal((await invoke({url})).statusCode, 400, url);
  for (const referer of [FILE, 'https://www.kfcc.co.kr/mgNotice/mgNoticeList.do', ROOT + '&extra=1'])
    assert.equal((await invoke({url: DETAIL, referer})).statusCode, 400, referer);
  assert.equal(calls.length, 0);
});
