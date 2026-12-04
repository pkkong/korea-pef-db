'use strict';
const fail = (code) => Object.assign(new Error(code), {status: 400, code});
// KOFIA boards m_17 (notices) and m_212 (PE recruitment reposts): the public,
// unfiltered listing and its first three pages, notice details and attachments.
// 12/4 user decision (B-8b): GitHub runners time out on KOFIA since 11/27.
const BOARDS = new Set(['m_17', 'm_212']);
const LISTING = {srchFr: '', srchTo: '', srchWord: '', srchTp: '',
  multi_itm_seq: '0', itm_seq_1: '0', itm_seq_2: '0', company_cd: '', company_nm: ''};
const listingFixed = q => Object.entries(LISTING).every(([key, value]) => q[key] === value);
const sameKeys = (q, keys) => Object.keys(q).sort().join(',') === [...keys].sort().join(',');

function officialUrl(value, referer = false) {
  if (typeof value !== 'string' || value.length > 4096 || /[\x00-\x20\x7f\\#]/.test(value) ||
      !/^https:\/\/www\.kofia\.or\.kr(?::443)?\//.test(value)) throw fail('invalid_source_url');
  const url = new URL(value);
  const path = value.replace(/^https:\/\/www\.kofia\.or\.kr(?::443)?/, '').split('?')[0];
  const match = /^\/brd\/(m_[0-9]+)\/(list|view|down)\.do$/.exec(path);
  if (url.hostname !== 'www.kofia.or.kr' || url.username || url.password || url.hash ||
      (url.port && url.port !== '443') || path !== url.pathname || !match || !BOARDS.has(match[1])) throw fail('invalid_source_url');
  const entries = [...url.searchParams.entries()];
  if (new Set(entries.map(([key]) => key)).size !== entries.length) throw fail('invalid_source_query');
  const q = Object.fromEntries(entries);
  const page = /^[1-3]$/.test(q.page || '');
  const seq = /^[0-9]{1,12}$/.test(q.seq || '');
  if (match[2] === 'list') {
    if (!entries.length) return url.href;
    if (!sameKeys(q, [...Object.keys(LISTING), 'page']) || !listingFixed(q) || !page) throw fail('invalid_source_query');
  } else if (match[2] === 'view') {
    const keys = Object.keys(LISTING).concat('seq');
    if (!seq || !(sameKeys(q, ['seq']) || (sameKeys(q, keys) && listingFixed(q)) ||
        (sameKeys(q, keys.concat('page')) && listingFixed(q) && page))) throw fail('invalid_source_query');
  } else if (referer || !seq || !(sameKeys(q, ['seq']) ||
      (sameKeys(q, ['seq', 'file_seq']) && /^[0-9]{1,4}$/.test(q.file_seq)) ||
      // Observed in Seoul on 12/5: down.do?brd_id=www_member_notice&seq=418&data_tp=A&file_seq=1
      (sameKeys(q, ['brd_id', 'seq', 'data_tp', 'file_seq']) && /^[0-9]{1,4}$/.test(q.file_seq) &&
       /^[A-Za-z0-9_]{1,40}$/.test(q.brd_id) && /^[A-Z]$/.test(q.data_tp)))) throw fail('invalid_source_query');
  return url.href;
}
module.exports = {officialUrl};
