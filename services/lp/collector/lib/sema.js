'use strict';
// SEMA notice board B0000022 (menu 200017): listing, detail and attachment routes only.
// 12/4 user decision (B-8a): used when GitHub runners get the SEMA overseas-access block.
const fail = (code) => Object.assign(new Error(code), {status: 400, code});
const BOARD = '/sema/bbs/B0000022/';
const SEARCHES = new Set(['블라인드', '위탁운용사', '출자', '운용사', '펀드', '']);
const SEARCH = {menuNo: '200017', optn1: 'S', searchCnd: '1'};

function officialUrl(value, referer = false) {
  if (typeof value !== 'string' || value.length > 4096 || /[\x00-\x20\x7f\\#]/.test(value) ||
      !/^https:\/\/www\.sema\.or\.kr(?::443)?\//.test(value)) throw fail('invalid_source_url');
  const url = new URL(value);
  const path = value.replace(/^https:\/\/www\.sema\.or\.kr(?::443)?/, '').split('?')[0];
  if (url.hostname !== 'www.sema.or.kr' || url.username || url.password || url.hash ||
      (url.port && url.port !== '443') || path !== url.pathname || path.includes('%')) throw fail('invalid_source_path');
  const entries = [...url.searchParams.entries()];
  const q = Object.fromEntries(entries);
  if (new Set(entries.map(([key]) => key)).size !== entries.length || q.menuNo !== '200017') throw fail('invalid_source_query');
  const keys = Object.keys(q).sort().join(',');
  const fixed = () => Object.entries(SEARCH).every(([key, v]) => q[key] === v);
  const page = /^[1-9][0-9]{0,2}$/.test(q.pageIndex || '');
  if (path === BOARD + 'list.do') {
    if (referer && keys === 'menuNo,optn1,searchCnd' && fixed()) return url.href;
    if (keys !== 'menuNo,optn1,pageIndex,searchCnd,searchWrd' || !fixed() || !SEARCHES.has(q.searchWrd) || !page) throw fail('invalid_source_query');
  } else if (path === BOARD + 'view.do') {
    if (!/^[0-9]{1,12}$/.test(q.nttId || '')) throw fail('invalid_source_query');
    if (keys === 'menuNo,nttId') return url.href;
    if (keys !== 'menuNo,nttId,optn1,pageIndex,searchCnd,searchWrd' || !fixed() || !SEARCHES.has(q.searchWrd) || !page) throw fail('invalid_source_query');
  } else if (!referer && path === '/sema/cmmn/file/fileDown.do') {
    if (keys !== 'atchFileId,fileSn,menuNo' || !/^[A-Za-z0-9_-]{1,128}$/.test(q.atchFileId) || !/^[0-9]{1,4}$/.test(q.fileSn)) throw fail('invalid_source_query');
  } else throw fail('invalid_source_path');
  return url.href;
}
module.exports = {officialUrl};
