"""Copy responses a collector could not read, with contact details masked.

The run's artifacts are public. Only text is copied; a file that is not text (a PDF, an image,
an archive) is named in index.json with its size and hash and left out. The masked copy is
searched again, and a file that still holds a contact is left out too.

    python3 scripts/mask_failed_responses.py SOURCE_DIR MASKED_DIR
"""

import hashlib
import json
import re
import sys
from html import unescape
from pathlib import Path
from urllib.parse import unquote

LIMIT = 5 * 1024 * 1024
EMAIL = re.compile(r'[A-Za-z0-9._%+-]+\s?(?:@|%40|&#0*64;|&#x0*40;|&commat;|\[at\]|\(at\))\s?[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+', re.I)
PHONE = re.compile(r'(?<![\dA-Za-z])(?:\+?82[-)\s.]{0,2})?\(?0\d{1,2}\)?[-)\s.~]{0,3}\d{3,4}[-\s.]{0,3}\d{4}(?!\d)|(?<![\dA-Za-z])1[5-8]\d{2}[-\s.]\d{4}(?!\d)')
PERSON = re.compile(r'((?:담당자?|문의처?|연락처|작성자|등록자)(?:\s|&nbsp;|<[^>]{0,200}>|[:：])*)([가-힣]{2,4})(?![가-힣])')
SESSION = re.compile(r'((?:set-cookie|cookie|authorization)["\']?\s*[:=]\s*)[^\r\n]+|(jsessionid|phpsessid|csrf[-_a-z]*)(["\']?\s*[:=]\s*["\']?|["\']\s+(?:content|value)=["\'])[^"\'&;<>\s]+', re.I)


def text_of(raw: bytes):
    if len(raw) > LIMIT or b'\x00' in raw or raw.startswith((b'%PDF', b'PK\x03\x04')):
        return None
    for encoding in ('utf-8', 'cp949'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    return None


def mask(text: str) -> str:
    text = SESSION.sub(lambda m: (m[1] or m[2] + m[3]) + '[masked]', text)
    text = PHONE.sub('[phone]', EMAIL.sub('[email]', text))
    return PERSON.sub(r'\1[name]', text)


def still_there(text: str) -> bool:
    plain = unescape(unquote(text))
    bare = re.sub(r'<[^>]*>', '', plain)
    return any(p.search(t) for p in (EMAIL, PHONE) for t in (plain, bare))


def copy(source: Path, target: Path) -> list[dict]:
    index = []
    files = sorted(p for p in source.rglob('*') if p.is_file() and not p.is_symlink()) if source.is_dir() else []
    for number, path in enumerate(files, 1):
        raw = path.read_bytes()
        row = {'file': f'response-{number:03d}.txt', 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        text = text_of(raw)
        masked = None if text is None else mask(text)
        if masked is None:
            row['left_out'] = 'not text, or too large'
        elif still_there(masked):
            row['left_out'] = 'a contact remains after masking'
        else:
            target.mkdir(parents=True, exist_ok=True)
            (target / row['file']).write_text(masked, encoding='utf-8')
        index.append(row)
    if index:
        target.mkdir(parents=True, exist_ok=True)
        (target / 'index.json').write_text(json.dumps(index, indent=1))
    return index


if __name__ == '__main__':
    rows = copy(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"{len(rows)} unread responses, {sum('left_out' not in r for r in rows)} masked copies kept")
