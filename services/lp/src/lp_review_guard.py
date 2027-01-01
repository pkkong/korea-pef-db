"""Shared rules for reviewed values put on published programs (2027-01-01).

A review was made against one original notice. Two things can make it stale:

* The review no longer fits the program (another institution, or its original is no longer one of the
  program's notices). The review is left off that program only, the program is listed for a check, and
  every other program still publishes. A malformed review file still stops at load.
* A newer recruitment or correction notice was attached to the program after the reviewed original.
  A deadline or amount read from that notice (its recorded source is the notice's own URL) that
  differs from the review is shown as read, not overwritten, and listed for a check: a user must never
  see an old deadline after a correction. A deadline read with a time must match to the minute; one
  read as a day only keeps the reviewed time on the same day. When nothing was read, or the value's
  source is not the newer notice (an old misread value, or a source the program cannot tie to it, such
  as an attachment), the review stays and the program is listed. Without a newer notice the review
  wins as before (it protects against a misread value, e.g. 과기공 2025 상반기).
* Newer: a recruitment or correction notice (by its type; a result post is never one, whatever its
  title says) posted on a later day, or on the same day when it is a correction by type or by a
  correction word in its title.
"""
import re

NEWER_TYPES = {'모집 공고', '최초 모집 공고', '재공고', '공동 모집', '변경 공고', '정정 공고'}
CORRECTION_TYPES = {'재공고', '변경 공고', '정정 공고'}
NEWER_TITLE = re.compile(r'정정|변경|연장|재공고|재모집|추가\s*모집')


def _kind(event):
    """A notice type without spaces: '정정공고' and '정정 공고' are the same type (2027-01-01)."""
    return re.sub(r'\s+', '', str(event.get('type') or ''))


_TYPES = {t.replace(' ', '') for t in NEWER_TYPES}
_CORRECTIONS = {t.replace(' ', '') for t in CORRECTION_TYPES}


def hold(program_id, reason):
    return {'program_id': program_id, 'reason': '확인 필요: ' + reason}


def mismatch(program, institution_id, source_url):
    """Why a review no longer fits its program, or None."""
    if program['institution_id'] != institution_id:
        return 'institution differs'
    if source_url not in {e.get('url') for e in program.get('events') or []}:
        return 'reviewed original is not one of its notices'
    return None


def newer_notices(program, source_url):
    """Recruitment or correction notices attached after the reviewed original."""
    events = program.get('events') or []
    seen = [e.get('date') or '' for e in events if e.get('url') == source_url]
    if not seen:
        return []
    after = max(seen)

    def newer(e):
        kind = _kind(e)
        if kind not in _TYPES:
            return False
        day = e.get('date') or ''
        corrected = kind in _CORRECTIONS or bool(NEWER_TITLE.search(e.get('title') or ''))
        return day > after or day == after and corrected
    return [e for e in events if e.get('url') != source_url and newer(e)]


DEADLINE_EVIDENCE = ('deadline', 'deadline_day', 'deadline_time', '접수 마감')
AMOUNT_EVIDENCE = ('total', 'commitment', 'amount', '출자규모')


def sources(program, keys, direct=None):
    """URLs the reader recorded as the source of a value."""
    found = {program.get(direct)} if direct and program.get(direct) else set()
    evidence = program.get('extraction_evidence') or {}
    for key in keys:
        items = evidence.get(key) or []
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, dict) and item.get('source_url'):
                found.add(item['source_url'])
    return found


def same_deadline(read, reviewed):
    read = str(read)
    return read[:16] == reviewed[:16] if len(read) > 10 else read[:10] == reviewed[:10]


def decide(program, source_url, reviewed_at, reviewed, read, read_sources, same, what):
    """('review' | 'read', hold reason or None) for one reviewed value."""
    newer = newer_notices(program, source_url)
    if not newer:
        return 'review', None
    urls = {e.get('url') for e in newer}
    tag = f'검토({reviewed_at}) 뒤 새 글({newer[-1].get("date")})'
    if read in (None, '', 0):
        return 'review', f'{tag}에서 {what}을 못 읽어 검토 {what} {reviewed}을 둠'
    if not read_sources & urls:
        return 'review', f'{tag}이 있으나 읽은 {what} {read}의 출처가 새 글이 아니어서 검토 {what} {reviewed}을 둠'
    if same(read, reviewed):
        return 'review', None
    return 'read', f'{tag}의 {what} {read}을 그대로 보임, 검토 {what} {reviewed}은 입히지 않음'


def stop_or_hold(holds, program_id, reason, error):
    """Without a holds list (old callers, tests) a misfit still raises; with one it is listed."""
    if holds is None:
        raise ValueError(error)
    holds.append(hold(program_id, reason))
