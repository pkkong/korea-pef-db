"""Generic readers for official selection-result rosters.

They replace per-program roster modules for the two layouts that recur across
institutions. Each reader returns None unless the reading is unique and every
league's stated count equals the names read for it; callers then hold the
result instead of guessing.
"""

import re

_LEAGUE_LABEL = re.compile(r'[가-힣A-Za-z0-9·&()\-]{1,24}')


def size_table_roster(text, split_glued, suffix_words):
    """KDB/joint result table flattened into one run of text:

    '지원분야(운용사 수) 펀드규모 선정 운용사명 (가나다순) 중형(3)2,000~4,000(총 8,000)A파트너스B투자…'

    Returns [(league, [names])] or None.
    """
    head = re.search(r'운용사\s*명\s*\(\s*가나다\s*순\s*\)', text or '')
    if not head or '선정' not in text[:head.start()]:
        return None
    body = re.sub(r'\s+', '', text[head.end():])
    body = re.sub(r'\(Co-?GP\)', '', body, flags=re.I)
    rows = list(re.finditer(r'\((\d{1,2})\)([\d,]+(?:~[\d,]+)?)(?:\(총([\d,]+)\))?', body))
    if not rows:
        return None
    first = body[:rows[0].start()]
    if not _label_ok(first, suffix_words):
        return None
    leagues, labels = [], [first]
    for i, row in enumerate(rows):
        count = int(row[1])
        end = rows[i + 1].start() if i + 1 < len(rows) else len(body)
        region = body[row.end():end]
        if i + 1 == len(rows):
            names = split_glued(region)
            if not names or len(names) != count:
                return None
            leagues.append((labels[-1], names))
            break
        readings = []
        for cut in range(2, len(region)):
            label = region[cut:]
            if not _label_ok(label, suffix_words):
                continue
            names = split_glued(region[:cut])
            if names and len(names) == count:
                readings.append((names, label))
        if len(readings) != 1:
            return None
        names, label = readings[0]
        leagues.append((labels[-1], names))
        labels.append(label)
    all_names = [n for _, names in leagues for n in names]
    if len(set(all_names)) != len(all_names) or len({label for label, _ in leagues}) != len(leagues):
        return None
    return leagues


def _label_ok(label, suffix_words):
    # A league label never carries a manager-name ending; that keeps a name's
    # tail ('…파트너스') from being read as part of the next label.
    return (bool(_LEAGUE_LABEL.fullmatch(label)) and not any(w in label for w in suffix_words)
            and not re.search(r'\d{3}', label))


def league_list_roster(body):
    """Board body with league headings and one manager per line:

    'ㅇ 중형리그(5개사) - 운용사명(가나다순)' then '- 가나파트너스' … until the next heading or '문의'.

    Returns [(league, [names])] or None.
    """
    leagues, current, expected = [], None, {}
    for raw in (body or '').splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith('문의'):
            break
        heading = re.fullmatch(r'[ㅇ○•]\s*(.+?)\s*\(\s*(\d{1,2})\s*개사\s*\)\s*(?:[-–:]\s*운용사\s*명\s*\(\s*가나다\s*순\s*\))?', line)
        if heading:
            current = re.sub(r'\s+', '', heading[1])
            if current in expected:
                return None
            expected[current] = int(heading[2])
            leagues.append((current, []))
            continue
        if current is None:
            continue
        name = re.fullmatch(r'[-•]\s*(.+)', line)
        if not name:
            return None
        manager = re.sub(r'\s*-\s*', '-', name[1].strip())
        if not re.fullmatch(r'[가-힣A-Za-z0-9&·㈜(). /\-]{2,60}', manager):
            return None
        leagues[-1][1].append(manager)
    if not leagues or any(len(names) != expected[label] for label, names in leagues):
        return None
    all_names = [n for _, names in leagues for n in names]
    return leagues if len(set(all_names)) == len(all_names) else None
