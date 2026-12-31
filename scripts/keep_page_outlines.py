"""Copy page outlines to the folder the run uploads; its artifacts are public.

A collector writes only an outline of a page it could not read. Each file is checked again here:
one that holds anything but tags, short ids and classes and text lengths is not copied.

    python3 scripts/keep_page_outlines.py SOURCE_DIR UPLOAD_DIR
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'services/lp/src'))
from lp_collection_failure import is_outline  # noqa: E402


def copy(source: Path, target: Path) -> tuple[int, int]:
    kept = left_out = 0
    for path in sorted(p for p in source.rglob('*') if p.is_file() and not p.is_symlink()) if source.is_dir() else []:
        text = path.read_bytes().decode('utf-8', 'replace')
        if is_outline(text):
            kept += 1
            target.mkdir(parents=True, exist_ok=True)
            (target / f'outline-{kept:03d}.html').write_text(text, encoding='utf-8')
        else:
            left_out += 1
    return kept, left_out


if __name__ == '__main__':
    print('%d page outlines kept, %d files left out' % copy(Path(sys.argv[1]), Path(sys.argv[2])))
