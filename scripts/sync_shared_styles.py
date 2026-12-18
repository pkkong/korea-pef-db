#!/usr/bin/env python3
"""Copy services/shared/web/kpef_base.css into service_assets.py byte for byte.

kpef_base.css is the only place to edit the shared public styles. Every service
packages service_assets.py on its own (scripts/build_service_runtime.py), so the
stylesheet travels inside it and no runtime reads another service or a sibling
file. Run this after editing the stylesheet; `--check` fails when they differ.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLESHEET = ROOT / "services" / "shared" / "web" / "kpef_base.css"
ASSETS = ROOT / "services" / "shared" / "web" / "service_assets.py"
BEGIN = "# BEGIN generated from kpef_base.css by scripts/sync_shared_styles.py; do not edit.\n"
END = "# END generated from kpef_base.css\n"


def embedded_block(css: str) -> str:
    if '"""' in css or "\\" in css:
        raise ValueError("kpef_base.css must not contain triple quotes or backslashes")
    return f'{BEGIN}KPEF_BASE_CSS = """{css}"""\n{END}'


def synced_assets(assets: str, css: str) -> str:
    start, end = assets.find(BEGIN), assets.find(END)
    if start < 0 or end < start:
        raise ValueError("service_assets.py has no generated kpef_base.css block")
    return assets[:start] + embedded_block(css) + assets[end + len(END):]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if service_assets.py is out of date")
    args = parser.parse_args(argv)
    assets = ASSETS.read_text(encoding="utf-8")
    expected = synced_assets(assets, STYLESHEET.read_text(encoding="utf-8"))
    if expected == assets:
        return 0
    if args.check:
        print("service_assets.py is out of date: run python3 scripts/sync_shared_styles.py", file=sys.stderr)
        return 1
    ASSETS.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
