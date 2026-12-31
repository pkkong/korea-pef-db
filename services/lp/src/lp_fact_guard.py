"""Keep a published program's facts when a new run would make them disappear without a source.

A run re-projects published programs from the originals it can read that day.
When a source is blocked, a rule is missing from the running code, or an
original cannot be read, the new projection can lose a deadline, an amount, an
official result or a selected manager that was published before, without any
reviewed reason. Counting programs does not see this (12/28: 17 programs lost
such facts while the count stayed 130).

The comparison is made per group of facts that must agree with each other:

* ``outcome``: selected managers, result notices, status (a result, its managers and
  the status describe one outcome and are kept or replaced together);
* ``schedule``: the deadline and the announcement/application stages;
* ``amount``: the amounts, their label, segments and funding plan.

A group *loses* a fact when a value becomes empty, a manager drops out or a result
notice drops out. A deadline that keeps its day but drops the time it showed (2026-07-31 15:00
read as 2026-07-31) also loses a fact, ``deadline_time``. A changed value is not a loss. For a group that loses a fact, the
new run's values stand only when a new official original attached to the program in
this run backs the loss:

1. a new value was read from it: the group's values in this run cite it (a manager,
   a result or a deadline stage taken from that original);
2. for the outcome only: it plainly says the selection or the call ends. Its title or
   type names a cancellation, failed call, withdrawal or reversal (취소, 유찰, 무산,
   철회, 번복), not in a negation before or after the word ('미취소', '비취소',
   '취소하지 않음', '취소 없음') and not as a mere question ('취소 여부', '취소 검토').
   A cancellation never empties the amount or the schedule: the amount and the dates
   of the original call are facts of that call (state ``cancel_kept``, values kept).

A deadline whose time alone dropped never stands without a judgment: a date-only reading of
the same day says less, not something new. It keeps its previous day and time (``no_source``
without a new original, else ``unclear``).

A reviewed correction of a program's offering (``data/lp_program_term_reviews.json``,
lp_program_term_reviews) may take a figure away, e.g. a minimum fund size misread as the per-fund
commitment (과기공 2025 상반기). That loss stands only for the figures the review replaces, and
only while the program shows exactly the reviewed offering; any other loss in the group is
compared as above.

A deadline is the one value that may go empty without a value read for it: when a new
recruitment notice is attached (cited as the announcement or application stage, of
type 모집 공고, or titled 재공고, 재모집, 추가 모집) and no deadline was read from it, the old deadline is
not shown as the new call's deadline. It is emptied and listed (state ``emptied``).

Otherwise the group keeps its previously published values:

* no new original: state ``no_source``;
* a new original whose title only names the subject (마감 연장, 금액 정정, 선정 결과 ...)
   or whose ending word is negated or uncertain, while no new value was read from it:
   state ``unclear``. Words alone do not let a value go empty (12/29: values vanished
   while the notice was there).

``unclear`` and ``emptied`` are the morning's '판단 필요' list; all states are listed
every run. ``fact_check`` on the program is internal: the public build strips it and
never shows these states.

Only the losing group is put back; other groups keep this run's values. Withdrawn
programs are not compared: a reviewed withdrawal is the one way to take a program
out. A whole program that drops out is caught by the stored-state check, not here.

Each kept group carries the day it was first kept ('since'), carried over from the
previous stored copy, so a program left '확인 필요' for days stands out. Kept groups
are also written on the stored program (``fact_check``) for internal checks only.
"""
from __future__ import annotations

import copy
import re
from datetime import date

RESULT_TYPES = ('선정 결과', '최종 선정', '우선협상대상자', '1차 심사 결과', '접수 결과')
REASONS = {
    'no_source': '확인 필요: 직전 공개 값이 새 원문 없이 이번 수집에서 사라져 직전 값을 유지함',
    'unclear': '확인 필요: 새 원문이 붙었으나 그 원문에서 새 값을 읽지 못해 직전 값을 유지함',
    'emptied': '판단 필요: 새 모집 공고에서 마감을 읽지 못해 옛 마감을 새 모집의 마감으로 보이지 않도록 비움',
    'cancel_kept': '취소 원문: 결과만 비우고 원래 공고의 금액과 일정은 직전 값을 유지함',
}
JUDGE_STATES = ('unclear', 'emptied')
REASON = REASONS['no_source']
AMOUNT_FIELDS = ('commitment_amount_krw', 'total_commitment_amount_krw', 'per_fund_amount_krw',
                 'commitment_label', 'segments', 'funding_plan')
GROUPS = {
    'outcome': ('selected_gps', 'status', 'status_as_of'),
    # Put back together: a restored time needs its precision.
    'schedule': ('deadline', 'deadline_precision'),
    'amount': AMOUNT_FIELDS,
}
GROUP_STAGES = {'outcome': ('selection', 'preferred'), 'schedule': ('announcement', 'application', 'deadline')}
# An original that says a value ends, read from its title and type only: bodies and
# attachments repeat boilerplate (선정 취소 기준, 연장 가능 ...) in every call.
ENDING_WORDS = re.compile(r'취소|유찰|무산|철회|번복')
NEGATION = re.compile(r'^\s*(?:\S{0,3}\s*)?(?:하지|되지|하지는|되지는)\s*않|^\s*(?:\S{0,3}\s*)?(?:없|아님|아니|불가)')
# A negating prefix on the word itself ('미취소', '비취소', '불철회'), at the start of a word.
NEGATING_PREFIX = re.compile(r'(?:^|[^가-힣])[미비불무]\s?$')
# Words after the ending word that make it a question or a rule rather than an ending.
UNCERTAIN = re.compile(r'^\s*(?:\S{0,2}\s*)?(?:여부|검토|예정|가능|요청|신청|기준|절차|규정|조건|사유|우려|논의)')
REISSUE_WORDS = re.compile(r'재\s?공고|재\s?공모|재\s?모집|추가\s?모집|추가\s?공고|수시\s?모집')


def _empty(value):
    return value is None or value == '' or value == [] or value == {}


def _managers(program):
    return {str(g.get('name') if isinstance(g, dict) else g).strip()
            for g in program.get('selected_gps') or [] if (g.get('name') if isinstance(g, dict) else g)}


def _results(program):
    return {(e.get('type'), e.get('url')) for e in program.get('events') or []
            if e.get('type') in RESULT_TYPES and e.get('url')}


def _time_dropped(previous, current):
    """The same deadline day without the time the previous version showed."""
    before, after = previous.get('deadline'), current.get('deadline')
    return (isinstance(before, str) and isinstance(after, str) and 'T' in before and 'T' not in after
            and before[:10] == after[:10])


def lost_by_group(previous, current):
    """{group: [lost fact names]} for the facts `previous` had and `current` no longer has."""
    lost = {}
    for group, fields in (('schedule', ('deadline',)), ('amount', AMOUNT_FIELDS)):
        names = [f for f in fields if not _empty(previous.get(f)) and _empty(current.get(f))]
        if group == 'schedule' and _time_dropped(previous, current):
            names.append('deadline_time')
        if names:
            lost[group] = names
    outcome = []
    if _managers(previous) - _managers(current):
        outcome.append('selected_gps')
    if _results(previous) - _results(current):
        outcome.append('result_events')
    if outcome:
        lost['outcome'] = outcome
    return lost


def lost_facts(previous, current):
    return [name for names in lost_by_group(previous, current).values() for name in names]


def _urls(program):
    urls = {e.get('url') for e in program.get('events') or [] if e.get('url')}
    urls |= {g.get('source_url') for g in program.get('selected_gps') or [] if isinstance(g, dict) and g.get('source_url')}
    urls |= {s.get('source_url') for s in program.get('schedule_stages') or [] if isinstance(s, dict) and s.get('source_url')}
    return urls


def _cited(program, group):
    """Originals this run's values for `group` were read from (a result notice listed as an event
    is not a roster read from it)."""
    if group == 'outcome':
        cited = {g.get('source_url') for g in program.get('selected_gps') or [] if isinstance(g, dict)}
    else:
        cited = set()
    cited |= {s.get('source_url') for s in program.get('schedule_stages') or []
              if isinstance(s, dict) and s.get('stage') in GROUP_STAGES.get(group, ())}
    return {url for url in cited if url}


def ends(text):
    """True when `text` (a title or type) says something ends: an ending word that is not
    negated before or after it and not a question or a rule ('취소 여부', '취소 기준')."""
    text = text or ''
    for m in ENDING_WORDS.finditer(text):
        before, after = text[max(0, m.start() - 3):m.start()], text[m.end():m.end() + 12]
        if NEGATING_PREFIX.search(before) or NEGATION.search(after) or UNCERTAIN.search(after):
            continue
        return True
    return False


def _titles(url, program, source_text):
    titles = [str(e.get(k) or '') for e in program.get('events') or [] if e.get('url') == url
              for k in ('type', 'title')]
    titles.append(source_text(url) or '' if source_text else '')
    return titles


def _backs(group, url, program, source_text):
    """'read' when this run's values for `group` come from `url`, 'ends' when its title says
    the value ends, else None."""
    if url in _cited(program, group):
        return 'read'
    return 'ends' if any(ends(t) for t in _titles(url, program, source_text)) else None


def _deadline_read(url, program):
    return any(isinstance(s, dict) and s.get('stage') == 'deadline' and s.get('source_url') == url
               for s in program.get('schedule_stages') or [])


def _new_call(url, program, source_text):
    """A new recruitment notice: cited as this run's announcement or application stage, or titled
    as a reissue or an added call."""
    cited = any(isinstance(s, dict) and s.get('stage') in ('announcement', 'application') and s.get('source_url') == url
                for s in program.get('schedule_stages') or [])
    typed = any(e.get('url') == url and e.get('type') == '모집 공고' for e in program.get('events') or [])
    return cited or typed or any(REISSUE_WORDS.search(t) for t in _titles(url, program, source_text))


def _decide(group, lost, new_sources, program, source_text):
    """None when this run's values stand; else the state of the group."""
    if not new_sources:
        return 'no_source'
    if group == 'outcome':
        if any(_backs(group, url, program, source_text) for url in new_sources):
            return None
        return 'unclear'
    if group == 'schedule':
        if lost == ['deadline_time']:
            return 'unclear'
        if any(_deadline_read(url, program) for url in new_sources):
            return None
        if 'deadline' in lost and any(_new_call(url, program, source_text) for url in new_sources):
            return 'emptied'
    if any(ends(t) for url in new_sources for t in _titles(url, program, source_text)):
        return 'cancel_kept'
    return 'unclear'


def _restore(group, previous, program):
    """Put back `group`'s previously published values on `program` (in place)."""
    for field in GROUPS[group]:
        if field in previous:
            program[field] = copy.deepcopy(previous[field])
        else:
            program.pop(field, None)
    if group == 'outcome':
        have = {e.get('url') for e in program.get('events') or []}
        back = [copy.deepcopy(e) for e in previous.get('events') or []
                if e.get('type') in RESULT_TYPES and e.get('url') not in have]
        if back:
            program['events'] = sorted((program.get('events') or []) + back,
                                       key=lambda e: (str(e.get('date') or ''), str(e.get('url') or '')))
    stages = GROUP_STAGES.get(group)
    if stages and (previous.get('schedule_stages') or program.get('schedule_stages')):
        program['schedule_stages'] = sorted(
            [s for s in program.get('schedule_stages') or [] if s.get('stage') not in stages]
            + [copy.deepcopy(s) for s in previous.get('schedule_stages') or [] if s.get('stage') in stages],
            key=lambda s: str(s.get('date') or ''))


def _reviewed(program, lost, review):
    """True when a reviewed offering takes exactly these figures away and the program shows it."""
    return bool(review) and set(lost) <= set(review['removed']) and all(
        program.get(field) == value for field, value in review['values'].items())


def keep_previous(previous_programs, programs, withdrawn=(), previous_kept=(), today=None, source_text=None,
                  reviewed=None):
    """Return (programs, kept): a group that would lose facts without a new original speaking to it
    keeps its previously published values.

    `reviewed` maps a program id to a reviewed offering {'removed': fields, 'values': {field: value}}
    (lp_program_term_reviews.amount_reviews); its amount loss stands as described above.

    `kept` lists {'program_id', 'group', 'lost', 'state', 'reason', 'since'} (+ 'sources' when
    unclear) for the summary and the program holds. `source_text(url)` returns a short text of a
    notice read in this run (title and opening), or ''.
    """
    before = {p['id']: p for p in previous_programs or [] if isinstance(p, dict) and p.get('id')}
    started = {}
    for entry in previous_kept or []:
        if isinstance(entry, dict):
            started.setdefault((entry.get('program_id'), entry.get('group')), entry.get('since'))
            started.setdefault((entry.get('program_id'), None), entry.get('since'))
    withdrawn = set(withdrawn)
    result, kept = [], []
    for program in programs:
        previous = before.get(program['id'])
        lost = lost_by_group(previous, program) if previous and program['id'] not in withdrawn else {}
        if not lost:
            if 'fact_check' in program:
                program = {k: v for k, v in program.items() if k != 'fact_check'}
            result.append(program)
            continue
        new_sources = sorted(_urls(program) - _urls(previous))
        program, checks = copy.deepcopy(program), []
        for group in ('outcome', 'schedule', 'amount'):
            if group not in lost:
                continue
            if group == 'amount' and _reviewed(program, lost[group], (reviewed or {}).get(program['id'])):
                continue  # a reviewed correction replaced the figure
            state = _decide(group, lost[group], new_sources, program, source_text)
            if state is None:
                continue  # a new value read from a new original, or one saying the outcome ends
            if state != 'emptied':
                _restore(group, previous, program)
            since = started.get((program['id'], group)) or started.get((program['id'], None)) or today
            entry = {'program_id': program['id'], 'group': group, 'lost': lost[group], 'state': state,
                     'reason': REASONS[state], 'since': since}
            if state in ('unclear', 'emptied', 'cancel_kept'):
                entry['sources'] = new_sources
            kept.append(entry)
            checks.append({k: entry[k] for k in ('group', 'lost', 'state', 'since')})
        if checks:
            program['fact_check'] = checks
        else:
            program.pop('fact_check', None)
        result.append(program)
    return result, kept


def notice_text_index(*notice_lists):
    """url -> title and type of the notices read in this run (no bodies or attachments)."""
    index = {}
    for notices in notice_lists:
        for notice in notices or []:
            if isinstance(notice, dict) and notice.get('url'):
                text = ' '.join(str(notice.get(k) or '') for k in ('title', 'event_type', 'type')).strip()
                index[notice['url']] = (index.get(notice['url'], '') + ' ' + text).strip()
    return index.get


def summary_markdown(kept):
    """The run summary's morning list: '판단 필요' (a new original named the subject but no new
    value was read, or an old deadline emptied for a new call) first, then the values kept on a
    cancellation and those kept without an original. Program ids, field groups, dates and counts only."""
    judge = [k for k in kept or [] if k.get('state') in JUDGE_STATES]
    cancel = [k for k in kept or [] if k.get('state') == 'cancel_kept']
    other = [k for k in kept or [] if k.get('state') not in JUDGE_STATES + ('cancel_kept',)]
    lines = [f'### LP 판단 필요 {len(judge)}건', '']
    if judge:
        lines += ['| 사업 | 묶음 | 값 | 처리 | 시작 | 새 원문 |', '|---|---|---|---|---|---|']
        lines += [f"| {k.get('program_id')} | {k.get('group')} | {', '.join(k.get('lost', []))} "
                  f"| {'옛 마감 비움' if k.get('state') == 'emptied' else '직전 값 유지'} | {k.get('since')} "
                  f"| {len(k.get('sources') or [])}건 |"
                  for k in sorted(judge, key=lambda k: (str(k.get('since')), str(k.get('program_id'))))]
    else:
        lines.append('없음')
    names = lambda items: ' (' + ', '.join(sorted({str(k.get('program_id')) for k in items})) + ')' if items else ''
    lines += ['', f'취소 원문, 금액·일정은 직전 값 유지: {len(cancel)}건' + names(cancel),
              f'원문 없이 직전 값 유지: {len(other)}건' + names(other), '']
    return '\n'.join(lines)


def kept_lines(kept, today):
    """Warning lines for the stored-state check, longest-kept first; from the second day the
    title says how many days the program has stayed '확인 필요'."""
    def days(entry):
        try:
            return (date.fromisoformat(str(today)[:10]) - date.fromisoformat(str(entry.get('since'))[:10])).days + 1
        except ValueError:
            return 1
    lines = []
    for entry in sorted(kept or [], key=lambda k: (-days(k), str(k.get('program_id')), str(k.get('group')))):
        n = days(entry)
        what = '옛 마감 비움' if entry.get('state') == 'emptied' else '직전 값 유지'
        title = f'LP 확인 필요 {n}일째 ({what})' if n > 1 else f'LP 확인 필요 ({what})'
        note = ' 새 원문 판단 필요' if entry.get('state') in JUDGE_STATES else ''
        lines.append(f"::warning title={title}::{entry.get('program_id')}: {', '.join(entry.get('lost', []))}{note}"
                     + (f" ({entry['since']}부터)" if n > 1 else ''))
    return lines
