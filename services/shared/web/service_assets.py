"""Pure, versioned presentation assets packaged independently by each service.

No runtime data access, foreign service imports, or remote asset dependency.
Newsletter HTML remains owned by newsletter_ui; all services share these bytes.
"""
from __future__ import annotations
import json
import struct
import zlib
from functools import lru_cache
from pathlib import Path

APP_ICON_FILE = "apple-touch-icon.png"

def app_head_meta() -> str:
    return f"""  <meta name="theme-color" content="#eaf7ff">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="KPEF Brief">
  <meta name="apple-mobile-web-app-status-bar-style" content="default">
  <link rel="apple-touch-icon" href="{APP_ICON_FILE}">
  <link rel="icon" type="image/png" href="{APP_ICON_FILE}">
  <link rel="manifest" href="site.webmanifest">"""


def app_web_manifest() -> str:
    payload = {
        "name": "Korea PEF Intelligence",
        "short_name": "KPEF Brief",
        "start_url": "./index.html",
        "scope": "./",
        "display": "standalone",
        "background_color": "#eaf7ff",
        "theme_color": "#eaf7ff",
        "icons": [
            {
                "src": APP_ICON_FILE,
                "sizes": "180x180",
                "type": "image/png",
                "purpose": "any",
            }
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def write_app_icon_assets(public_dir: Path) -> Path:
    icon_path = public_dir / APP_ICON_FILE
    icon_path.write_bytes(app_icon_png())
    return icon_path


@lru_cache(maxsize=4)
def app_icon_png(size: int = 180) -> bytes:
    scale = 4
    canvas_size = size * scale
    background_top = (236, 249, 255)
    background_mid = (117, 196, 255)
    background_bottom = (25, 103, 220)
    pixels: list[list[tuple[int, int, int, int]]] = []
    for y in range(canvas_size):
        ty = y / max(1, canvas_size - 1)
        row = []
        for x in range(canvas_size):
            tx = x / max(1, canvas_size - 1)
            if ty < 0.58:
                t = ty / 0.58
                base = tuple(round(background_top[i] * (1 - t) + background_mid[i] * t) for i in range(3))
            else:
                t = (ty - 0.58) / 0.42
                base = tuple(round(background_mid[i] * (1 - t) + background_bottom[i] * t) for i in range(3))
            corner_shade = max(0.0, (tx + ty - 1.08)) * 38
            base = tuple(max(0, round(channel - corner_shade)) for channel in base)
            row.append((base[0], base[1], base[2], 255))
        pixels.append(row)

    def mix_pixel(x: int, y: int, color: tuple[int, int, int], alpha: float) -> None:
        if not (0 <= x < canvas_size and 0 <= y < canvas_size):
            return
        alpha = max(0.0, min(1.0, alpha))
        old = pixels[y][x]
        pixels[y][x] = (
            round(old[0] * (1 - alpha) + color[0] * alpha),
            round(old[1] * (1 - alpha) + color[1] * alpha),
            round(old[2] * (1 - alpha) + color[2] * alpha),
            255,
        )

    def radial_glow(
        center: tuple[int, int],
        radius: int,
        color: tuple[int, int, int],
        alpha: float,
    ) -> None:
        cx, cy = (value * scale for value in center)
        scaled_radius = radius * scale
        for y in range(max(0, cy - scaled_radius), min(canvas_size, cy + scaled_radius)):
            for x in range(max(0, cx - scaled_radius), min(canvas_size, cx + scaled_radius)):
                distance = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
                if distance >= scaled_radius:
                    continue
                strength = (1 - distance / scaled_radius) ** 2
                mix_pixel(x, y, color, alpha * strength)

    def rounded_rect(
        rect: tuple[int, int, int, int],
        radius: int,
        color: tuple[int, int, int],
        alpha: float = 1.0,
    ) -> None:
        x0, y0, x1, y1 = (value * scale for value in rect)
        scaled_radius = radius * scale
        pad = 3 * scale
        for y in range(max(0, y0 - pad), min(canvas_size, y1 + pad)):
            for x in range(max(0, x0 - pad), min(canvas_size, x1 + pad)):
                nearest_x = min(max(x, x0 + scaled_radius), x1 - scaled_radius)
                nearest_y = min(max(y, y0 + scaled_radius), y1 - scaled_radius)
                distance = ((x - nearest_x) ** 2 + (y - nearest_y) ** 2) ** 0.5 - scaled_radius
                edge_alpha = 1.0 - max(0.0, distance + 1.5 * scale) / (3 * scale)
                if edge_alpha > 0:
                    mix_pixel(x, y, color, alpha * min(1.0, edge_alpha))

    def ellipse(
        center: tuple[int, int],
        radii: tuple[int, int],
        color: tuple[int, int, int],
        alpha: float = 1.0,
    ) -> None:
        cx, cy = (value * scale for value in center)
        rx, ry = (max(1, value * scale) for value in radii)
        pad = 3 * scale
        for y in range(max(0, cy - ry - pad), min(canvas_size, cy + ry + pad)):
            for x in range(max(0, cx - rx - pad), min(canvas_size, cx + rx + pad)):
                normalized = (((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2) ** 0.5
                distance = (normalized - 1.0) * min(rx, ry)
                edge_alpha = 1.0 - max(0.0, distance + 1.5 * scale) / (3 * scale)
                if edge_alpha > 0:
                    mix_pixel(x, y, color, alpha * min(1.0, edge_alpha))

    # Cute penguin app icon: soft mobile gradient, simple rounded shapes, and
    # no lettering so it stays readable at iPhone home-screen sizes.
    radial_glow((38, 18), 118, (255, 255, 255), 0.38)
    radial_glow((142, 34), 82, (255, 255, 255), 0.14)
    radial_glow((130, 152), 92, (0, 36, 130), 0.18)
    rounded_rect((15, 15, 165, 165), 41, (255, 255, 255), 0.12)
    rounded_rect((24, 27, 156, 159), 38, (255, 255, 255), 0.10)

    shadow = (0, 45, 139)
    penguin = (16, 31, 58)
    penguin_soft = (30, 48, 82)
    belly = (255, 255, 255)
    belly_soft = (244, 250, 255)
    orange = (255, 173, 50)
    orange_deep = (246, 136, 28)
    blush = (255, 143, 165)

    ellipse((90, 150), (40, 10), shadow, 0.20)
    ellipse((54, 108), (13, 35), penguin_soft, 0.92)
    ellipse((126, 108), (13, 35), penguin_soft, 0.92)
    ellipse((90, 96), (47, 59), penguin, 0.98)
    ellipse((90, 74), (40, 36), penguin, 1.0)
    ellipse((90, 107), (32, 39), belly, 0.98)
    ellipse((90, 76), (29, 27), belly, 0.98)
    ellipse((75, 82), (16, 22), belly_soft, 0.98)
    ellipse((105, 82), (16, 22), belly_soft, 0.98)
    ellipse((75, 76), (4, 5), (10, 22, 42), 1.0)
    ellipse((105, 76), (4, 5), (10, 22, 42), 1.0)
    ellipse((77, 74), (1, 2), (255, 255, 255), 0.92)
    ellipse((107, 74), (1, 2), (255, 255, 255), 0.92)
    ellipse((90, 88), (11, 7), orange, 0.98)
    rounded_rect((82, 88, 98, 94), 5, orange_deep, 0.72)
    ellipse((69, 93), (7, 4), blush, 0.34)
    ellipse((111, 93), (7, 4), blush, 0.34)
    ellipse((73, 145), (18, 7), orange, 0.96)
    ellipse((107, 145), (18, 7), orange, 0.96)
    ellipse((72, 44), (10, 5), (255, 255, 255), 0.22)

    downsampled: list[list[tuple[int, int, int, int]]] = []
    for y in range(size):
        row = []
        for x in range(size):
            total = [0, 0, 0, 0]
            for yy in range(y * scale, (y + 1) * scale):
                for xx in range(x * scale, (x + 1) * scale):
                    pixel = pixels[yy][xx]
                    total[0] += pixel[0]
                    total[1] += pixel[1]
                    total[2] += pixel[2]
                    total[3] += pixel[3]
            area = scale * scale
            row.append(tuple(round(channel / area) for channel in total))  # type: ignore[arg-type]
        downsampled.append(row)

    raw = b"".join(b"\x00" + bytes(channel for pixel in row for channel in pixel) for row in downsampled)
    return make_png(size, size, raw)


def make_png(width: int, height: int, raw_scanlines: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw_scanlines, 9)) + chunk(b"IEND", b"")


# BEGIN generated from kpef_base.css by scripts/sync_shared_styles.py; do not edit.
KPEF_BASE_CSS = """/* KPEF 공통 스타일 (브리프·LP·GP 공용). 기준 문서: docs/design_system.md
   이 파일만 고친다. scripts/sync_shared_styles.py가 service_assets.py에 같은 바이트를 넣고,
   각 서비스는 그 파일을 자기 배포물에 포장한다(런타임에 다른 서비스를 부르지 않음).
   LP·GP 스타일은 여기의 토큰과 클래스를 다시 선언하지 않는다(아키텍처 계약 검사). */

/* 1. 토큰: 무채색. 강조색은 행동이 필요한 상태(--action) 하나뿐이다. */
:root {
  --bg: #ffffff;
  --surface: #ffffff;
  --surface-muted: #f7f7f8;
  --text: #171717;
  --text-body: #404040;
  --secondary: #737373;
  --tertiary: #a3a3a3;
  --separator: #e5e5e5;
  --separator-strong: #d4d4d4;
  --accent: #171717;
  --action: #c4322a;
  --page-max: 900px;
  --gutter: 14px;
  --logo-size: 40px;
  --font-sans: Pretendard, "Pretendard Variable", -apple-system, BlinkMacSystemFont, "Apple SD Gothic Neo", "Noto Sans KR", "Malgun Gothic", system-ui, sans-serif;
}
* { box-sizing: border-box; }
html { min-height: 100%; overflow-x: hidden; background: var(--bg); }
body {
  margin: 0;
  min-height: 100%;
  overflow-x: hidden;
  color: var(--text);
  background: var(--bg);
  font-family: var(--font-sans);
  font-weight: 400;
  letter-spacing: 0;
  -webkit-font-smoothing: antialiased;
}
a { color: inherit; text-decoration: none; }
button, input, select { font: inherit; }
.kpef-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
}
.kpef-num { font-variant-numeric: tabular-nums; }

/* 2. 머리말: 서비스 이름(하단 메뉴와 같은 말) + 쪽 안 탭. 굵기 상한 700. */
.app-header {
  display: grid;
  gap: 0;
  padding: 2px 0 10px;
}
.service-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 40px;
}
.service-title {
  display: block;
  min-width: 0;
  margin: 0;
  color: var(--text);
  font-size: 21px;
  line-height: 1.1;
  font-weight: 700;
}
.service-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
}
.brief-section-tabs {
  display: flex;
  min-height: 36px;
  align-items: center;
  gap: 18px;
  margin: 0 calc(-1 * var(--gutter));
  padding: 0 var(--gutter);
  border-bottom: 1px solid var(--separator);
}
.brief-section-tab {
  display: inline-flex;
  position: relative;
  height: 36px;
  align-items: center;
  align-self: stretch;
  border: 0;
  border-bottom: 2px solid transparent;
  background: transparent;
  color: var(--secondary);
  font-size: 13px;
  line-height: 1;
  font-weight: 500;
  white-space: nowrap;
  text-decoration: none;
  cursor: pointer;
  -webkit-text-fill-color: currentColor;
}
.brief-section-tab.active {
  border-bottom-color: var(--text);
  color: var(--text);
  font-weight: 600;
}
.brief-section-tab:disabled {
  opacity: 1;
  color: var(--tertiary);
  cursor: default;
}

/* 3. 검색과 필터: 검색칸 1개 + 칩 줄. 드롭다운은 칩으로 표현할 수 없을 때만. */
.kpef-search {
  display: flex;
  align-items: center;
  width: 100%;
  height: 40px;
  padding: 0 12px;
  border: 1px solid var(--separator);
  border-radius: 8px;
  background: var(--surface);
}
.kpef-search:focus-within { border-color: var(--text); }
.kpef-search input {
  width: 100%;
  min-width: 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text);
  font-size: 16px;
}
.kpef-search input::placeholder { color: var(--tertiary); }
.kpef-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 10px 0 0;
}
.kpef-chip {
  display: inline-flex;
  max-width: 100%;
  min-height: 28px;
  align-items: center;
  border: 1px solid var(--separator);
  border-radius: 999px;
  padding: 3px 11px;
  background: var(--surface);
  color: var(--secondary);
  font-size: 12.5px;
  line-height: 1.2;
  font-weight: 500;
  white-space: nowrap;
  text-decoration: none;
  cursor: pointer;
}
.kpef-chip.active,
.kpef-chip[aria-pressed="true"] {
  border-color: var(--text);
  color: var(--text);
}
/* 목록 행 안의 작은 칩(기관·운용사 연결). 같은 부품의 작은 크기다. */
.kpef-chip.small {
  min-height: 20px;
  border-color: transparent;
  padding: 2px 7px;
  background: var(--surface-muted);
  font-size: 11px;
}
.kpef-chip.small:active { background: var(--separator); }

/* 4. 목록 요약·절 제목·절 사이 띠 */
.result-summary {
  min-height: 18px;
  margin: 0 0 6px;
  color: var(--secondary);
  font-size: 12px;
  line-height: 1.45;
  font-weight: 500;
}
.section-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin: 0;
  padding: 0 0 8px;
  color: var(--text);
  font-size: 14.5px;
  line-height: 1.3;
  font-weight: 600;
}
.kpef-band {
  height: 8px;
  margin: 0 calc(-1 * var(--gutter));
  background: var(--surface-muted);
}

/* 5. 목록 행: 왼쪽 40px 로고 원 + 제목 15px/600 + 보조 12px/400 */
.kpef-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.kpef-row {
  display: grid;
  grid-template-columns: var(--logo-size) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  padding: 12px 0;
  border-bottom: 1px solid var(--separator);
}
.kpef-row:last-child { border-bottom: 0; }
.kpef-row-body { display: block; min-width: 0; }
.kpef-row-title {
  display: -webkit-box;
  overflow: hidden;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  color: var(--text);
  font-size: 15px;
  line-height: 1.38;
  font-weight: 600;
}
.kpef-row-text {
  display: grid;
  overflow: hidden;
  gap: 2px;
  margin: 4px 0 0;
  color: var(--text-body);
  font-size: 12.5px;
  line-height: 1.48;
  font-weight: 400;
}
.kpef-row-meta {
  display: flex;
  min-width: 0;
  gap: 6px;
  align-items: center;
  margin-top: 3px;
  color: var(--secondary);
  font-size: 12px;
  line-height: 1.3;
  font-weight: 400;
}
.kpef-row-meta > span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kpef-row-meta > span + span::before {
  content: "·";
  margin-right: 6px;
  color: var(--tertiary);
}

/* 6. 로고 슬롯: 40px 원, 흰 바탕, 얇은 테두리. 자산이 없거나 안 읽히면 같은 원 안의 글자.
   빈 원·사각형은 쓰지 않는다. --logo-bg는 흰 글자 로고만 받쳐 주는 예외다. */
.kpef-logo {
  display: inline-flex;
  position: relative;
  width: var(--logo-size);
  height: var(--logo-size);
  flex: 0 0 var(--logo-size);
  align-items: center;
  justify-content: center;
  overflow: hidden;
  border: 1px solid var(--logo-border, var(--separator));
  border-radius: 50%;
  background: var(--logo-bg, var(--surface));
  color: var(--secondary);
}
.kpef-logo img {
  width: var(--logo-img-width, 26px);
  height: var(--logo-img-height, 26px);
  object-fit: contain;
}
.kpef-logo-mono {
  display: none;
  color: var(--secondary);
  font-size: 12px;
  line-height: 1;
  font-weight: 600;
  white-space: nowrap;
}
.kpef-logo.mono {
  border-color: var(--separator);
  background: var(--surface);
}
.kpef-logo.mono img { display: none; }
.kpef-logo.mono .kpef-logo-mono { display: inline; }

/* 7. 상태 글자: 기본 회색. 행동이 필요한 상태(예: 접수 중)만 강조색. 점·알약을 쓰지 않는다. */
.kpef-status {
  color: var(--secondary);
  font-size: 12px;
  line-height: 1.3;
  font-weight: 500;
  white-space: nowrap;
}
.kpef-status.action {
  color: var(--action);
  font-weight: 600;
}

/* 8. 표 */
.kpef-table {
  width: 100%;
  border-collapse: collapse;
  border-top: 1px solid var(--text);
}
.kpef-table th {
  padding: 9px 8px;
  border-bottom: 1px solid var(--separator);
  color: var(--secondary);
  font-size: 12px;
  font-weight: 500;
  text-align: left;
  white-space: nowrap;
}
.kpef-table td {
  padding: 11px 8px;
  border-bottom: 1px solid var(--separator);
  color: var(--text);
  font-size: 13.5px;
  line-height: 1.45;
  font-weight: 400;
  vertical-align: top;
}
.kpef-table th:first-child,
.kpef-table td:first-child { padding-left: 0; }
.kpef-table th:last-child,
.kpef-table td:last-child { padding-right: 0; }
.kpef-table .num {
  text-align: right;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 9. 상세 제목과 수치 묶음 */
.kpef-detail-title {
  margin: 4px 0 6px;
  color: var(--text);
  font-size: 23px;
  line-height: 1.3;
  font-weight: 700;
}
.kpef-detail-sub {
  margin: 0;
  color: var(--secondary);
  font-size: 13px;
  line-height: 1.5;
  font-weight: 400;
}
.kpef-figures {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0;
  margin: 16px 0 0;
  border-top: 1px solid var(--separator);
}
.kpef-figure {
  min-width: 0;
  margin: 0;
  padding: 12px 12px 12px 0;
  border-bottom: 1px solid var(--separator);
}
.kpef-figure dt {
  color: var(--secondary);
  font-size: 12px;
  line-height: 1.3;
  font-weight: 500;
}
.kpef-figure dd {
  margin: 4px 0 0;
  color: var(--text);
  font-size: 17px;
  line-height: 1.3;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

/* 10. 하단 메뉴: 모든 공개 화면에서 브리프 / LP / GP. 그림자 없음. */
.bottom-nav {
  position: fixed;
  left: 0;
  right: 0;
  bottom: 0;
  z-index: 20;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  width: 100%;
  padding: 7px 8px calc(7px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--separator);
  background: rgba(255, 255, 255, 0.96);
}
.bottom-nav button,
.bottom-nav a {
  display: flex;
  min-width: 0;
  overflow: hidden;
  flex-direction: column;
  align-items: center;
  gap: 3px;
  border: 0;
  background: transparent;
  color: var(--secondary);
  font-size: 11px;
  line-height: 1.1;
  text-decoration: none;
  cursor: pointer;
}
.bottom-nav strong {
  max-width: 100%;
  overflow: hidden;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.bottom-nav .active { color: var(--text); }
.bottom-nav .active strong { font-weight: 600; }
.nav-dot {
  display: inline-flex;
  width: 22px;
  height: 22px;
  align-items: center;
  justify-content: center;
  opacity: 0.68;
}
.nav-dot::before {
  content: "";
  width: 20px;
  height: 20px;
  background: currentColor;
}
.bottom-nav .active .nav-dot { opacity: 1; }
.nav-icon-brief::before {
  -webkit-mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M4 5.5h16v13H4v-13Zm3 4h10M7 13h10M7 16h6' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
  mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M4 5.5h16v13H4v-13Zm3 4h10M7 13h10M7 16h6' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
}
.nav-icon-lp::before {
  -webkit-mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M5 6.5h14M5 12h14M5 17.5h14M7 4.5v15M17 4.5v15' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E") center / contain no-repeat;
  mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M5 6.5h14M5 12h14M5 17.5h14M7 4.5v15M17 4.5v15' fill='none' stroke='black' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E") center / contain no-repeat;
}
.nav-icon-gp::before {
  -webkit-mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M4 18.5 9.5 13l3 3L20 7.5M14 7.5h6v6' fill='none' stroke='black' stroke-width='2.1' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
  mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='M4 18.5 9.5 13l3 3L20 7.5M14 7.5h6v6' fill='none' stroke='black' stroke-width='2.1' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
}

@media (min-width: 760px) {
  .kpef-detail-title { font-size: 28px; }
  .kpef-figures { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .bottom-nav {
    left: 50%;
    right: auto;
    bottom: 18px;
    width: min(640px, calc(100vw - 96px));
    transform: translateX(-50%);
    border: 1px solid var(--separator);
    border-radius: 999px;
    padding: 5px;
    background: rgba(255, 255, 255, 0.98);
  }
  .bottom-nav button,
  .bottom-nav a {
    min-height: 36px;
    flex-direction: row;
    justify-content: center;
    gap: 6px;
    border-radius: 999px;
    font-size: 12px;
  }
  .bottom-nav .active { background: var(--surface-muted); }
  .nav-dot { width: 18px; height: 18px; flex-basis: 18px; }
  .nav-dot::before { width: 17px; height: 17px; }
}
"""
# END generated from kpef_base.css

BRIEF_CSS = """/* 브리프 전용. 공통 부품(머리말·탭·검색·칩·행·로고·하단 메뉴)은 kpef_base.css에 있다. */
:root { --shell: 520px; }
.app-shell {
  width: min(100vw, var(--shell));
  max-width: 100vw;
  min-height: 100vh;
  margin: 0 auto;
  overflow-x: hidden;
  background: var(--surface);
  padding: max(14px, env(safe-area-inset-top)) var(--gutter) calc(88px + env(safe-area-inset-bottom));
}
.service-bar.search-open { gap: 8px; }
.service-bar.search-open .service-title,
.service-bar.search-open .service-actions { display: none; }
.header-icon {
  display: inline-flex;
  position: relative;
  width: 38px;
  height: 38px;
  flex: 0 0 38px;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--text);
  cursor: pointer;
}
.search-toggle::before {
  content: "";
  width: 14px;
  height: 14px;
  border: 2px solid currentColor;
  border-radius: 50%;
}
.search-toggle::after {
  content: "";
  position: absolute;
  width: 7px;
  height: 2px;
  right: 10px;
  bottom: 10px;
  border-radius: 2px;
  background: currentColor;
  transform: rotate(45deg);
}
.search-area {
  display: none;
  min-width: 0;
  flex: 1 1 auto;
  align-items: center;
  gap: 8px;
}
.search-area.active { display: flex; }
.search-close {
  display: inline-flex;
  position: relative;
  flex: 0 0 38px;
  width: 38px;
  height: 38px;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--secondary);
  cursor: pointer;
}
.search-close::before,
.search-close::after {
  content: "";
  position: absolute;
  width: 16px;
  height: 2px;
  border-radius: 2px;
  background: currentColor;
}
.search-close::before { transform: rotate(45deg); }
.search-close::after { transform: rotate(-45deg); }
.date-control {
  display: flex;
  min-height: 40px;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin-top: 10px;
}
.date-step {
  display: inline-flex;
  width: 36px;
  height: 36px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--separator);
  border-radius: 50%;
  background: var(--surface);
  color: var(--secondary);
  cursor: pointer;
}
.date-step::before {
  content: "";
  width: 16px;
  height: 16px;
  background: currentColor;
  -webkit-mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='m15 5-7 7 7 7' fill='none' stroke='black' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
  mask: url("data:image/svg+xml,%3Csvg viewBox='0 0 24 24' xmlns='http://www.w3.org/2000/svg'%3E%3Cpath d='m15 5-7 7 7 7' fill='none' stroke='black' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") center / contain no-repeat;
}
.date-next::before { transform: rotate(180deg); }
.date-step:disabled { opacity: 0.32; cursor: default; }
.date-control[hidden] { display: none; }
.date-current {
  position: relative;
  display: flex;
  min-width: 150px;
  height: 36px;
  align-items: baseline;
  justify-content: center;
  gap: 6px;
  padding: 0 14px;
  border: 1px solid var(--separator);
  border-radius: 999px;
  background: var(--surface);
  color: var(--text);
  line-height: 34px;
}
.date-current span {
  font-size: 15px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}
.date-current small {
  color: var(--secondary);
  font-size: 12px;
  font-weight: 400;
}
.date-native {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  opacity: 0;
  cursor: pointer;
}
.date-label,
.date-select {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
}
.content-area { display: grid; gap: 14px; }
.view { display: none; }
.view.active { display: block; }
.section-block { margin: 0 0 22px; }
.section-block + .section-block {
  position: relative;
  margin-top: 18px;
  padding-top: 20px;
}
.section-block + .section-block::before {
  content: "";
  position: absolute;
  top: 0;
  left: 50%;
  width: 100vw;
  height: 8px;
  transform: translateX(-50%);
  background: var(--surface-muted);
}
.brief-row-link { display: block; min-width: 0; }
.brief-summary-line {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.title-badge {
  display: inline-flex;
  min-height: 18px;
  align-items: center;
  margin-right: 5px;
  transform: translateY(-1px);
  border-radius: 4px;
  padding: 2px 5px;
  background: var(--surface-muted);
  color: var(--secondary);
  font-size: 10px;
  line-height: 1.1;
  font-weight: 500;
}
.cell-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  position: relative;
  align-items: center;
  margin-top: 6px;
}
.cell-tags.collapsible { padding-right: 52px; }
.cell-tags.collapsed { max-height: 24px; overflow: hidden; }
.cell-tags.expanded { max-height: none; overflow: visible; padding-right: 0; }
/* 기관(LP)·운용사(GP)·출자사업 연결은 색이 아니라 앞 글자로 구분한다. */
.lp-chip::before,
.gp-chip::before {
  margin-right: 4px;
  color: var(--tertiary);
  font-size: 9.5px;
  font-weight: 600;
}
.lp-chip::before { content: "LP"; }
.gp-chip::before { content: "GP"; }
.lp-chip.program-chip::before { content: "출자사업"; }
.program-chip {
  display: inline-block;
  max-width: min(100%, 280px);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.tag-toggle {
  display: inline-flex;
  min-width: 44px;
  min-height: 20px;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--separator);
  border-radius: 999px;
  padding: 2px 8px;
  background: var(--surface);
  color: var(--secondary);
  font-size: 11px;
  line-height: 1.2;
  font-weight: 500;
  cursor: pointer;
}
.tag-toggle[hidden] { display: none; }
/* 같은 사건 기사 묶음: 첫 행 아래 '관련 기사 N건'으로 접는다(기본 접힘). */
.related-stories { margin-top: 8px; }
.related-stories summary {
  display: inline-flex;
  min-height: 24px;
  align-items: center;
  border: 1px solid var(--separator);
  border-radius: 999px;
  padding: 2px 10px;
  color: var(--secondary);
  font-size: 12px;
  font-weight: 500;
  list-style: none;
  cursor: pointer;
}
.related-stories summary::-webkit-details-marker { display: none; }
.related-stories[open] summary { color: var(--text); border-color: var(--text); }
.related-stories ul { margin: 6px 0 0; padding: 0; list-style: none; }
.related-stories li a {
  display: grid;
  gap: 2px;
  padding: 8px 0;
  border-top: 1px solid var(--separator);
}
.related-title { color: var(--text); font-size: 13.5px; line-height: 1.42; font-weight: 500; }
.related-source { color: var(--secondary); font-size: 12px; line-height: 1.3; }
.cell-tags.collapsed .tag-toggle { position: absolute; top: 0; right: 0; }
.empty-state {
  display: none;
  margin-top: 10px;
  padding: 34px 18px;
  text-align: center;
}
.empty-state.visible { display: block; }
.empty-state strong {
  display: block;
  margin-bottom: 6px;
  font-size: 16px;
  font-weight: 600;
}
.empty-state span {
  display: block;
  color: var(--secondary);
  font-size: 14px;
  line-height: 1.45;
}
.skeleton-list { display: grid; gap: 0; }
.skeleton-list div {
  height: 72px;
  border-bottom: 1px solid var(--separator);
  background: linear-gradient(90deg, #fff, #f5f5f5, #fff);
  background-size: 220% 100%;
  animation: skeleton 1.4s ease-in-out infinite;
}
.skeleton-list.hidden { display: none; }
@keyframes skeleton {
  0% { background-position: 120% 0; }
  100% { background-position: -120% 0; }
}
/* 브리프 앱 안의 공식 출자공고 미리보기(정적 발행본에서는 꺼져 있음) */
.lp-monitor-panel { display: grid; gap: 8px; margin: 0 0 2px; }
.lp-monitor-panel[hidden] { display: none; }
.lp-monitor-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.lp-monitor-head h2 { margin: 0; font-size: 13px; line-height: 1.3; font-weight: 600; }
.lp-monitor-head a { color: var(--secondary); font-size: 12px; font-weight: 500; }
.lp-monitor-list { display: grid; gap: 0; }
.lp-monitor-item {
  display: grid;
  gap: 4px;
  padding: 11px 0;
  border: 0;
  border-bottom: 1px solid var(--separator);
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
}
.lp-monitor-badges { display: flex; flex-wrap: wrap; gap: 8px; }
.lp-badge { color: var(--secondary); font-size: 12px; line-height: 1.3; font-weight: 500; }
.lp-badge.urgent { color: var(--action); font-weight: 600; }
.lp-monitor-item strong {
  display: -webkit-box;
  overflow: hidden;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  font-size: 14px;
  line-height: 1.34;
  font-weight: 600;
}
.lp-monitor-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 5px 7px;
  color: var(--secondary);
  font-size: 12px;
  line-height: 1.3;
}
.lp-monitor-meta span + span::before { content: "·"; margin-right: 7px; color: var(--tertiary); }
.lp-detail-backdrop { position: fixed; inset: 0; z-index: 40; background: rgba(0,0,0,0.28); }
.lp-detail-backdrop[hidden],
.lp-detail-sheet[hidden] { display: none; }
.lp-detail-sheet {
  position: fixed;
  left: 50%;
  bottom: 0;
  z-index: 41;
  display: grid;
  gap: 16px;
  width: min(100%, var(--shell));
  max-height: min(82vh, 720px);
  overflow: auto;
  transform: translateX(-50%);
  padding: 14px 16px calc(18px + env(safe-area-inset-bottom));
  border-top: 1px solid var(--separator);
  border-radius: 16px 16px 0 0;
  background: var(--surface);
}
.lp-detail-head {
  position: sticky;
  top: -14px;
  z-index: 1;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 0 8px;
  background: var(--surface);
  color: var(--secondary);
  font-size: 12px;
  font-weight: 500;
}
.lp-detail-head button {
  width: 32px;
  height: 32px;
  border: 1px solid var(--separator);
  border-radius: 50%;
  background: var(--surface);
  color: var(--secondary);
  cursor: pointer;
}
.lp-detail-head button::before { content: "×"; font-size: 22px; line-height: 1; }
.lp-detail-title { margin: 0 0 8px; font-size: 19px; line-height: 1.32; font-weight: 700; }
.lp-detail-summary { display: flex; flex-wrap: wrap; gap: 4px 10px; margin-bottom: 14px; color: var(--secondary); font-size: 12px; }
.lp-detail-grid {
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 10px 12px;
  margin: 0;
  padding: 14px 0;
  border-top: 1px solid var(--separator);
  border-bottom: 1px solid var(--separator);
}
.lp-detail-grid dt { color: var(--secondary); font-size: 12px; line-height: 1.35; font-weight: 500; }
.lp-detail-grid dd { margin: 0; min-width: 0; font-size: 14px; line-height: 1.42; overflow-wrap: anywhere; }
.lp-detail-actions,
.lp-attachment-list { display: grid; gap: 0; margin-top: 14px; }
.lp-detail-actions a,
.lp-attachment-list a {
  display: flex;
  min-height: 42px;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--separator);
  font-size: 13px;
  line-height: 1.3;
  font-weight: 500;
}
.lp-detail-actions a::after,
.lp-attachment-list a::after { content: "↗"; color: var(--tertiary); font-size: 14px; flex: 0 0 auto; }
.lp-attachment-title { margin: 16px 0 0; color: var(--secondary); font-size: 12px; line-height: 1.3; font-weight: 500; }
@media (max-width: 430px) {
  .date-control { gap: 6px; }
  .date-current { min-width: min(150px, 42vw); }
}
@media (min-width: 760px) {
  .app-shell { min-height: calc(100vh - 36px); padding-bottom: calc(106px + env(safe-area-inset-bottom)); overflow: visible; }
  .lp-detail-sheet {
    top: 50%;
    bottom: auto;
    max-width: 620px;
    border: 1px solid var(--separator);
    border-radius: 16px;
    transform: translate(-50%, -50%);
    padding-bottom: 18px;
  }
}
@media (min-width: 960px) {
  :root { --shell: 1060px; }
  .app-shell { padding-right: 22px; padding-left: 22px; }
  .app-shell.newsletter-only { width: min(calc(100vw - 48px), 1280px); }
  .app-header,
  .content-area { max-width: var(--page-max); margin-right: auto; margin-left: auto; }
  .content-area { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 24px; align-items: start; }
  .newsletter-only .content-area { display: block; }
  #todayView { grid-column: 1; grid-row: 1; }
  .lp-monitor-panel { grid-column: 2; grid-row: 1; position: sticky; top: 18px; }
}
"""


def kpef_base_css() -> str:
    """Shared tokens and components (services/shared/web/kpef_base.css)."""
    return KPEF_BASE_CSS


def service_css() -> str:
    """The Brief stylesheet: the shared base first, then Brief-only rules."""
    return '@charset "utf-8";\n' + KPEF_BASE_CSS + "\n" + BRIEF_CSS


def service_js() -> str:
    return """(() => {
  const archive = Array.isArray(window.KPEF_DAILY_ARCHIVE) ? window.KPEF_DAILY_ARCHIVE : [];
  const lpMonitor = Array.isArray(window.KPEF_LP_MONITOR) ? window.KPEF_LP_MONITOR : [];
  const searchInput = document.getElementById("clipSearch");
  const searchArea = document.getElementById("searchArea");
  const searchToggle = document.getElementById("searchToggle");
  const searchClose = document.getElementById("searchClose");
  const serviceBar = document.querySelector(".service-bar");
  const dateControl = document.querySelector(".date-control");
  const dateSelect = document.getElementById("briefDateSelect");
  const dateInput = document.getElementById("briefDateInput");
  const dateLabel = document.getElementById("briefDateLabel");
  const weekdayLabel = document.getElementById("briefWeekday");
  const datePrev = document.getElementById("datePrev");
  const dateNext = document.getElementById("dateNext");
  const todayList = document.getElementById("todayList");
  const todayView = document.getElementById("todayView");
  const lpMonitorPanel = document.getElementById("lpMonitorPanel");
  const lpMonitorList = document.getElementById("lpMonitorList");
  const lpDetailBackdrop = document.getElementById("lpDetailBackdrop");
  const lpDetailSheet = document.getElementById("lpDetailSheet");
  const lpDetailBody = document.getElementById("lpDetailBody");
  const lpDetailClose = document.getElementById("lpDetailClose");
  const skeleton = document.querySelector(".skeleton-list");
  const resultSummary = document.getElementById("resultSummary");
  const navItems = [...document.querySelectorAll("[data-view]")];
  const showLpMonitor = lpMonitor.length > 0 && Boolean(lpMonitorPanel);

  const initialParams = new URLSearchParams(window.location.search);
  const queryDate = initialParams.get("date");
  const initialQuery = initialParams.get("q") || "";
  if (searchInput && initialQuery) searchInput.value = initialQuery;
  const initialDate = queryDate || (dateSelect && dateSelect.value) || (dateInput && dateInput.value) || "";
  let activeBrief = archive.find((brief) => brief.reportDate === initialDate) || archive[0] || {
    reportDate: "",
    visibleDate: "",
    basis: "",
    articles: []
  };
  let articles = Array.isArray(activeBrief.articles) ? activeBrief.articles : [];

  const setSearchOpen = (open) => {
    if (!searchArea) return;
    const shouldOpen = Boolean(open || queryText());
    searchArea.classList.toggle("active", shouldOpen);
    if (serviceBar) serviceBar.classList.toggle("search-open", shouldOpen);
    if (searchToggle) searchToggle.setAttribute("aria-expanded", shouldOpen ? "true" : "false");
    if (shouldOpen) window.requestAnimationFrame(() => searchInput && searchInput.focus());
  };

  const queryText = () => (searchInput ? searchInput.value.trim().toLowerCase() : "");

  const formatCount = (value) => Number(value || 0).toLocaleString("ko-KR");

  const issueArticleCount = (brief) => {
    const rows = Array.isArray(brief?.articles) ? brief.articles : [];
    if (rows.length) return rows.length;
    const count = Number(brief?.articleCount);
    return Number.isFinite(count) && count > 0 ? count : 0;
  };

  const syncSearchUrl = () => {
    const url = new URL(window.location.href);
    const value = searchInput ? searchInput.value.trim() : "";
    if (value) url.searchParams.set("q", value);
    else url.searchParams.delete("q");
    if (activeBrief.reportDate) url.searchParams.set("date", activeBrief.reportDate);
    window.history.replaceState({}, "", url);
  };

  // Section keys stay as stored (news_taxonomy); only the visible name is Korean.
  const SECTION_LABELS = { "AI & PE": "AI·PE", "Deal": "거래", "LP": "출자", "GP": "운용사", "Market": "시장" };
  const sectionLabel = (section) => SECTION_LABELS[section] || section || "뉴스";

  // Summary lines are cleaned for display only; stored text is unchanged.
  const compactText = (value) => String(value || "").toLowerCase().replace(/[^0-9a-z가-힣]/g, "");
  const escapeRegExp = (value) => String(value).replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&");
  const cleanSummaryLine = (line, source) => {
    let text = String(line || "").trim();
    const credit = text.match(/\\((?:사진|사진제공|제공|자료|그래픽)\\s*=[^)]*\\)\\s*/);
    if (credit && credit.index <= 40) text = text.slice(credit.index + credit[0].length);
    text = text.replace(/^[가-힣]{2,4}\\s*(?:기자|특파원)\\s*=\\s*/, "");
    text = text.replace(/,\\s*[가-힣]{2,4}\\s*기자(?:\\s*,\\s*[가-힣·]{1,8})?\\s*$/, "");
    if (source) text = text.replace(new RegExp(`\\\\s*-\\\\s*${escapeRegExp(source)}\\\\s*$`), "");
    return text.trim();
  };
  const displaySummary = (article) => {
    const title = compactText(article.title);
    const seen = new Set();
    const keep = (line) => {
      const key = compactText(line);
      if (key.length < 4 || seen.has(key)) return false;
      seen.add(key);
      return !(title && (title.includes(key) || key.includes(title)));
    };
    const stored = Array.isArray(article.summaryLines) ? article.summaryLines : [];
    if (stored.length) {
      return { lines: stored.map((line) => cleanSummaryLine(line, article.source)).filter(keep).slice(0, 3), text: "" };
    }
    const text = cleanSummaryLine(article.summaryText, article.source);
    return { lines: [], text: keep(text) ? text : "" };
  };

  const textMatches = (values, query) => {
    if (!query) return true;
    return values
      .filter((value) => value !== null && value !== undefined)
      .join(" ")
      .toLowerCase()
      .includes(query);
  };

  const allArchiveArticles = () => {
    const byUrl = new Map();
    const briefs = archive.length ? archive : [{
      reportDate: activeBrief.reportDate,
      visibleDate: activeBrief.visibleDate,
      articles: []
    }];
    briefs.forEach((brief) => {
      const rows = Array.isArray(brief.articles) ? brief.articles : [];
      rows.forEach((article) => {
        if (!article.url || byUrl.has(article.url)) return;
        byUrl.set(article.url, {
          ...article,
          reportDate: brief.reportDate,
          visibleDate: brief.visibleDate
        });
      });
    });
    return [...byUrl.values()];
  };

  const weekdayName = (dateText) => {
    const date = new Date(`${dateText}T00:00:00+09:00`);
    if (Number.isNaN(date.getTime())) return "";
    return ["일", "월", "화", "수", "목", "금", "토"][date.getDay()];
  };

  const activeBriefIndex = () => archive.findIndex((brief) => brief.reportDate === activeBrief.reportDate);

  const setBriefByOffset = (offset) => {
    const index = activeBriefIndex();
    if (index < 0) return;
    const next = archive[index + offset];
    if (next) setActiveBrief(next.reportDate);
  };

  const updateDateControl = () => {
    const index = activeBriefIndex();
    const activeCount = issueArticleCount(activeBrief);
    if (dateInput) dateInput.value = activeBrief.reportDate || "";
    if (dateLabel) dateLabel.textContent = activeBrief.visibleDate || activeBrief.reportDate || "";
    if (weekdayLabel) weekdayLabel.textContent = activeBrief.reportDate ? (activeCount > 0 ? weekdayName(activeBrief.reportDate) : "발행 없음") : "";
    if (datePrev) datePrev.disabled = index < 0 || index >= archive.length - 1;
    if (dateNext) dateNext.disabled = index <= 0;
  };

  const updateBriefChrome = () => {
    articles = Array.isArray(activeBrief.articles) ? activeBrief.articles : [];
    if (dateSelect) dateSelect.value = activeBrief.reportDate || "";
    updateDateControl();
  };

  const setActiveBrief = (reportDate, options = {}) => {
    const next = archive.find((brief) => brief.reportDate === reportDate);
    if (!next) return;
    activeBrief = next;
    updateBriefChrome();
    render();
    if (options.updateUrl !== false && activeBrief.reportDate) {
      const url = new URL(window.location.href);
      url.searchParams.set("date", activeBrief.reportDate);
      window.history.replaceState({}, "", url);
    }
  };

  const articleSearchValues = (article) => [
    article.title,
    article.summaryText,
    article.source,
    article.section,
    sectionLabel(article.section),
    article.subCategory,
    article.rawSection,
    article.visibleDate,
    article.reportDate,
    Array.isArray(article.gpNames) ? article.gpNames.join(" ") : "",
    Array.isArray(article.lpNames) ? article.lpNames.join(" ") : "",
    Array.isArray(article.searchTerms) ? article.searchTerms.join(" ") : ""
  ];

  const articleMatches = (article, query) => textMatches(articleSearchValues(article), query);

  const filtered = () => {
    const query = queryText();
    const sourceRows = query ? allArchiveArticles() : articles;
    if (!query) return sourceRows;
    return sourceRows.filter((article) => articleMatches(article, query));
  };

  const updateResultSummary = (items) => {
    if (!resultSummary) return;
    const query = queryText();
    const visibleDate = activeBrief.visibleDate || activeBrief.reportDate || "";
    if (query) {
      resultSummary.textContent = `전체 아카이브 검색 · ${formatCount(items.length)}건`;
      return;
    }
    const activeCount = issueArticleCount(activeBrief);
    if (activeCount > 0) {
      resultSummary.textContent = `기사 ${formatCount(activeCount)}건`;
      return;
    }
    resultSummary.textContent = visibleDate ? "발행 없음" : "브리프 준비 중";
  };

  const filteredLpMonitor = () => {
    if (!showLpMonitor) return [];
    const query = queryText();
    if (!query) return lpMonitor;
    return lpMonitor.filter((item) => textMatches([
      item.title,
      item.displayTitle,
      item.lpName,
      item.programName,
      item.roundName,
      item.purpose,
      item.strategy,
      item.defaultTeam,
      eventLabel(item.eventType),
      assetClassLabel(item.assetClass),
      amountLabel(item.allocationAmount),
      item.announcedDate,
      item.applicationDeadline,
      Array.isArray(item.selectedGpNames) ? item.selectedGpNames.join(" ") : ""
    ], query));
  };

  const issueStopwords = new Set([
    "pe", "pef", "vc", "m&a", "사모펀드", "운용사", "펀드", "투자", "시그널", "마켓인", "fn마켓워치", "더벨", "딜사이트",
    "단독", "인터뷰", "인수", "매각", "매물", "품는다", "사들인다", "추진", "마무리", "엑시트",
    "리캡", "인수금융", "우선협상", "입찰", "지분", "지분매각", "회수", "전망", "기대감", "언급",
    "신규", "최종", "공식", "전략", "전문", "국내", "해외", "업계"
  ]);

  // Story words come from the headline alone. GP/LP tags are left out because a
  // firm named in both the headline and its tag counted twice and joined two
  // different deals of the same firm; bracketed series labels such as
  // [패밀리오피스의 부상] are left out because they join different articles.
  const issueTokens = (article) => {
    const text = String(article.title || "").replace(/\\[[^\\]]*\\]/g, " ");
    return new Set(
      text
        .toLowerCase()
        .replace(/[()[\\]'"“”‘’….,·:：]/g, " ")
        .split(/\\s+/)
        .map((token) => token.trim().replace(/^\\[|\\]$/g, ""))
        .map((token) => (token.length >= 3 ? token.replace(/(와|과|의|이|가|은|는|을|를|에|도|로|으로|에서)$/, "") : token))
        .filter((token) => token.length >= 2 && !issueStopwords.has(token))
    );
  };

  // '코오롱' and '코오롱인더' name the same company in two headlines.
  const tokenMatches = (token, other) => token === other
    || (Math.min(token.length, other.length) >= 3 && (token.startsWith(other) || other.startsWith(token)));

  // Words such as 국민연금, MBK or 내년 appear in many briefs; a story match also
  // needs one word that only a few briefs use (테일러메이드, 코오롱, 3.8조).
  let tokenDateCounts = null;
  const tokenDates = (token) => {
    if (!tokenDateCounts) {
      tokenDateCounts = new Map();
      (archive.length ? archive : [activeBrief]).forEach((brief) => {
        const seen = new Set();
        (Array.isArray(brief.articles) ? brief.articles : []).forEach((article) => issueTokens(article).forEach((t) => seen.add(t)));
        seen.forEach((t) => tokenDateCounts.set(t, (tokenDateCounts.get(t) || 0) + 1));
      });
    }
    return tokenDateCounts.get(token) || 0;
  };
  const RARE_DATES = 3;

  const issueOverlap = (left, right) => {
    if (left.section !== right.section) return 0;
    const a = issueTokens(left);
    const b = issueTokens(right);
    let score = 0;
    let specific = false;
    a.forEach((token) => {
      for (const other of b) {
        if (tokenMatches(token, other)) {
          score += 1;
          if (Math.min(tokenDates(token), tokenDates(other)) <= RARE_DATES) specific = true;
          break;
        }
      }
    });
    return specific ? score : 0;
  };

  // One issue's articles become story groups: a lead plus articles on the same story.
  const clusterStories = (items) => {
    const remaining = items.slice().sort((a, b) => (a.sectionOrder - b.sectionOrder) || ((a.rank || 0) - (b.rank || 0)));
    const clusters = [];
    while (remaining.length) {
      const seed = remaining.shift();
      const cluster = [seed];
      for (let index = 0; index < remaining.length; index += 1) {
        if (issueOverlap(seed, remaining[index]) >= 2) {
          cluster.push(remaining.splice(index, 1)[0]);
          index -= 1;
        }
      }
      clusters.push(cluster);
    }
    return clusters;
  };

  const groupBySection = (items) => {
    const groups = new Map();
    if (queryText()) {
      // Search spans the whole archive: newest issue first, one heading per date,
      // every hit shown on its own row.
      items
        .slice()
        .sort((a, b) => String(b.reportDate || "").localeCompare(String(a.reportDate || ""))
          || ((a.sectionOrder || 0) - (b.sectionOrder || 0)) || ((a.rank || 0) - (b.rank || 0)))
        .forEach((article) => {
          const key = article.visibleDate || article.reportDate || "날짜 미상";
          if (!groups.has(key)) groups.set(key, []);
          groups.get(key).push([article]);
        });
      return groups;
    }
    clusterStories(items).forEach((cluster) => {
      const section = cluster[0].section;
      if (!groups.has(section)) groups.set(section, []);
      groups.get(section).push(cluster);
    });
    return groups;
  };

  // The lead row carries every GP/LP tag of its story group, each tag once.
  const mergeTags = (cluster) => {
    if (cluster.length === 1) return cluster[0];
    const lead = { ...cluster[0] };
    const all = (field) => cluster.flatMap((article) => (Array.isArray(article[field]) ? article[field] : []));
    const uniqNames = (values) => [...new Set(values.filter(Boolean))];
    const uniqLinks = (values) => {
      const seen = new Set();
      return values.filter((item) => {
        if (!item || !item.name || !item.url) return false;
        if (seen.has(item.url) || seen.has(item.name)) return false;
        seen.add(item.url);
        seen.add(item.name);
        return true;
      });
    };
    lead.gpNames = uniqNames(all("gpNames"));
    lead.lpNames = uniqNames(all("lpNames"));
    lead.gpProfileLinks = uniqLinks(all("gpProfileLinks"));
    lead.lpProfileLinks = uniqLinks(all("lpProfileLinks"));
    lead.programLinks = uniqLinks(all("programLinks"));
    return lead;
  };

  // Folded by default; the reader opens "관련 기사 N건" to see the other articles.
  const makeStory = (cluster) => {
    const item = makeCell(mergeTags(cluster));
    if (cluster.length < 2) return item;
    const more = document.createElement("details");
    more.className = "related-stories";
    const summary = document.createElement("summary");
    summary.textContent = `관련 기사 ${formatCount(cluster.length - 1)}건`;
    const list = document.createElement("ul");
    cluster.slice(1).forEach((article) => {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = article.url;
      link.target = "_blank";
      link.rel = "noreferrer";
      const title = document.createElement("span");
      title.className = "related-title";
      title.textContent = article.title || "";
      const source = document.createElement("span");
      source.className = "related-source";
      source.textContent = article.source || "출처 미확인";
      link.append(title, source);
      row.append(link);
      list.append(row);
    });
    more.append(summary, list);
    (item.querySelector(".kpef-row-body") || item).append(more);
    return item;
  };

  const eventLabel = (value) => ({
    new_notice: "신규 공고",
    deadline_soon: "마감 임박",
    deadline_closed: "마감",
    shortlist: "숏리스트",
    final_selection: "최종 선정",
    revision: "정정",
    cancellation: "취소",
    performance_update: "성과"
  }[value] || "공고");

  const amountLabel = (value) => {
    const parsed = Number(value);
    if (!Number.isFinite(parsed) || parsed <= 0) return "";
    if (parsed >= 10000) return `${(parsed / 10000).toLocaleString("ko-KR", { maximumFractionDigits: 1 })}조`;
    return `${Math.round(parsed).toLocaleString("ko-KR")}억`;
  };

  const assetClassLabel = (value) => {
    const text = String(value || "");
    if (/private credit|credit|크레딧/i.test(text)) return "Credit";
    if (/vc|벤처/i.test(text)) return "VC";
    if (/pe|buyout|private equity|사모/i.test(text)) return "PE";
    return text;
  };

  const daysUntil = (dateText) => {
    if (!dateText) return null;
    const today = new Date();
    const target = new Date(`${dateText}T23:59:59+09:00`);
    if (Number.isNaN(target.getTime())) return null;
    return Math.ceil((target.getTime() - today.getTime()) / 86400000);
  };

  const deadlineBadge = (dateText) => {
    if (!dateText) return null;
    const remaining = daysUntil(dateText);
    if (remaining === null) return { label: "마감일 확인", urgent: false };
    if (remaining > 0) return { label: `D-${remaining}`, urgent: remaining <= 7 };
    if (remaining === 0) return { label: "오늘 마감", urgent: true };
    return { label: "마감", urgent: false };
  };

  const lpMonitorBadges = (item) => {
    const badges = [];
    const deadline = deadlineBadge(item.applicationDeadline);
    if (deadline) badges.push({ ...deadline, type: "deadline" });
    const amount = amountLabel(item.allocationAmount);
    if (amount) badges.push({ label: amount, type: "amount", urgent: false });
    const assetClass = assetClassLabel(item.assetClass);
    if (assetClass) badges.push({ label: assetClass, type: "asset", urgent: false });
    badges.push({ label: "공식", type: "official", urgent: false });
    return badges;
  };

  const scheduleLabel = (item) => {
    if (item.applicationDeadline) {
      const remaining = daysUntil(item.applicationDeadline);
      if (remaining === null) return `신청 마감 ${item.applicationDeadline}`;
      if (remaining > 0) return `신청 마감 ${item.applicationDeadline} · D-${remaining}`;
      if (remaining === 0) return `신청 마감 ${item.applicationDeadline} · 오늘 마감`;
      return `신청 마감 ${item.applicationDeadline} · 마감`;
    }
    if (item.eventDate) return `공고 확인 ${item.eventDate}`;
    return "공식 공고 확인";
  };

  const detailValue = (value, fallback = "-") => {
    if (Array.isArray(value)) return value.filter(Boolean).join(", ") || fallback;
    const text = String(value || "").trim();
    return text || fallback;
  };

  const appendDetailRow = (list, label, value) => {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = detailValue(value);
    list.append(dt, dd);
  };

  const openLpDetail = (item) => {
    if (!lpDetailSheet || !lpDetailBody || !lpDetailBackdrop) return;
    lpDetailBody.replaceChildren();

    const title = document.createElement("h3");
    title.className = "lp-detail-title";
    title.textContent = item.displayTitle || item.title;

    const summary = document.createElement("div");
    summary.className = "lp-detail-summary";
    [item.lpName, eventLabel(item.eventType), assetClassLabel(item.assetClass), amountLabel(item.allocationAmount)]
      .filter(Boolean)
      .forEach((label) => {
        const chip = document.createElement("span");
        chip.textContent = label;
        summary.append(chip);
      });

    const details = document.createElement("dl");
    details.className = "lp-detail-grid";
    appendDetailRow(details, "사업명", item.programName || item.displayTitle || item.title);
    appendDetailRow(details, "기관", item.lpName);
    appendDetailRow(details, "주목적", item.purpose || item.strategy || item.programName);
    appendDetailRow(details, "PE/VC 분류", assetClassLabel(item.assetClass));
    appendDetailRow(details, "담당자/팀", item.defaultTeam);
    appendDetailRow(details, "공고일", item.announcedDate || item.eventDate);
    appendDetailRow(details, "마감일", item.applicationDeadline);
    appendDetailRow(details, "향후 일정", scheduleLabel(item));

    const actions = document.createElement("div");
    actions.className = "lp-detail-actions";
    const official = document.createElement("a");
    official.href = item.url;
    official.target = "_blank";
    official.rel = "noreferrer";
    official.textContent = "공식 공고 보기";
    actions.append(official);

    lpDetailBody.append(title, summary, details, actions);

    const attachments = Array.isArray(item.attachments) ? item.attachments.filter((file) => file && file.url) : [];
    if (attachments.length) {
      const attachmentTitle = document.createElement("h4");
      attachmentTitle.className = "lp-attachment-title";
      attachmentTitle.textContent = "공식 첨부파일";
      const list = document.createElement("div");
      list.className = "lp-attachment-list";
      attachments.forEach((file, index) => {
        const link = document.createElement("a");
        link.href = file.url;
        link.target = "_blank";
        link.rel = "noreferrer";
        link.textContent = file.name || `공식 첨부파일 ${index + 1}`;
        list.append(link);
      });
      lpDetailBody.append(attachmentTitle, list);
    }

    lpDetailBackdrop.hidden = false;
    lpDetailSheet.hidden = false;
    document.body.style.overflow = "hidden";
  };

  const closeLpDetail = () => {
    if (!lpDetailSheet || !lpDetailBackdrop) return;
    lpDetailSheet.hidden = true;
    lpDetailBackdrop.hidden = true;
    document.body.style.overflow = "";
  };

  const renderLpMonitor = (items = lpMonitor) => {
    if (!lpMonitorPanel || !lpMonitorList) return;
    const visibleItems = items;
    lpMonitorPanel.hidden = !visibleItems.length;
    lpMonitorList.replaceChildren();
    const headTitle = lpMonitorPanel.querySelector(".lp-monitor-head h2");
    if (headTitle) headTitle.textContent = `공식 공고 ${items.length}건`;
    visibleItems.forEach((item) => {
      const link = document.createElement("button");
      link.type = "button";
      link.className = "lp-monitor-item";
      link.addEventListener("click", () => openLpDetail(item));

      const badges = document.createElement("span");
      badges.className = "lp-monitor-badges";
      lpMonitorBadges(item).forEach((badge) => {
        const pill = document.createElement("span");
        pill.className = `lp-badge ${badge.type || ""} ${badge.urgent ? "urgent" : ""}`.trim();
        pill.textContent = badge.label;
        badges.append(pill);
      });

      const title = document.createElement("strong");
      title.textContent = item.displayTitle || item.title;

      const meta = document.createElement("span");
      meta.className = "lp-monitor-meta";
      [item.lpName, eventLabel(item.eventType), item.applicationDeadline && `마감 ${item.applicationDeadline}`]
        .filter(Boolean)
        .forEach((label) => {
          const part = document.createElement("span");
          part.textContent = label;
          meta.append(part);
        });
      link.append(badges, title, meta);
      lpMonitorList.append(link);
    });
  };

  const makeCell = (article) => {
    const item = document.createElement("li");
    item.className = "kpef-row";

    const mark = document.createElement("span");
    mark.className = "kpef-logo";
    mark.setAttribute("aria-label", article.source || "언론사");
    if (article.sourceIconStyle) mark.setAttribute("style", article.sourceIconStyle);
    const fallback = document.createElement("span");
    fallback.className = "kpef-logo-mono";
    fallback.textContent = article.sourceBadge || "뉴";
    if (article.sourceIconUrl) {
      const icon = document.createElement("img");
      icon.src = article.sourceIconUrl;
      icon.alt = "";
      // The letters stay until the logo has loaded, so a slow or missing logo is never an empty circle.
      mark.classList.add("mono");
      if (article.sourceIconStyle) mark.removeAttribute("style");
      icon.addEventListener("load", () => {
        mark.classList.remove("mono");
        if (article.sourceIconStyle) mark.setAttribute("style", article.sourceIconStyle);
      });
      mark.append(icon, fallback);
    } else {
      mark.classList.add("mono");
      mark.append(fallback);
    }

    const main = document.createElement("div");
    main.className = "kpef-row-body";

    const link = document.createElement("a");
    link.className = "brief-row-link";
    link.href = article.url;
    link.target = "_blank";
    link.rel = "noreferrer";

    const title = document.createElement("span");
    title.className = "kpef-row-title";
    const titleBadges = Array.isArray(article.titleBadges) ? article.titleBadges.filter(Boolean) : [];
    titleBadges.forEach((label) => {
      const badge = document.createElement("span");
      badge.className = "title-badge";
      badge.textContent = label;
      title.append(badge);
    });
    const titleText = document.createElement("span");
    titleText.textContent = article.title;
    title.append(titleText);

    const { lines: summaryLines, text: summaryText } = displaySummary(article);
    let summary = null;
    if (summaryLines.length || summaryText) {
      summary = document.createElement("span");
      summary.className = "kpef-row-text";
      if (summaryLines.length) {
        summaryLines.forEach((line) => {
          const item = document.createElement("span");
          item.className = "brief-summary-line";
          item.textContent = line;
          summary.append(item);
        });
      } else {
        summary.textContent = summaryText;
      }
    }

    const meta = document.createElement("span");
    meta.className = "kpef-row-meta";
    const source = document.createElement("span");
    source.textContent = article.source || "출처 미확인";
    const articleDate = article.visibleDate || article.reportDate || "";
    // Search results are grouped under date headings, so rows do not repeat the date.
    if (articleDate && !queryText() && article.reportDate !== activeBrief.reportDate) {
      const date = document.createElement("span");
      date.className = "article-date-meta";
      date.textContent = articleDate;
      meta.append(date);
    }
    meta.append(source);
    link.append(title);
    if (summary) link.append(summary);
    link.append(meta);
    main.append(link);

    const chips = document.createElement("span");
    chips.className = "cell-tags";
    const appendChip = (label, extraClass = "") => {
      if (!label) return;
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = `kpef-chip small ${extraClass}`.trim();
      chip.dataset.filter = label;
      chip.textContent = label;
      chips.append(chip);
    };
    const appendLinkChip = (label, href, extraClass = "", hint = "") => {
      if (!label || !href) return;
      const chip = document.createElement("a");
      chip.className = `kpef-chip small ${extraClass}`.trim();
      chip.href = href;
      chip.textContent = label;
      if (hint) chip.title = hint;
      chips.append(chip);
    };
    const lpLinks = Array.isArray(article.lpProfileLinks) ? article.lpProfileLinks.filter((item) => item && item.name && item.url) : [];
    const lpLinkedNames = new Set(lpLinks.map((item) => item.name));
    lpLinks.forEach((item) => appendLinkChip(item.name, item.url, "lp-chip"));
    const lpNames = Array.isArray(article.lpNames) ? article.lpNames.filter(Boolean) : [];
    lpNames.filter((name) => !lpLinkedNames.has(name)).forEach((name) => appendChip(name, "lp-chip"));
    const programLinks = Array.isArray(article.programLinks) ? article.programLinks.filter((item) => item && item.name && item.url) : [];
    programLinks.forEach((item) => appendLinkChip(item.name, item.url, "lp-chip program-chip", [item.stage, item.name].filter(Boolean).join(" · ")));
    const gpLinks = Array.isArray(article.gpProfileLinks) ? article.gpProfileLinks.filter((item) => item && item.name && item.url) : [];
    const gpLinkedNames = new Set(gpLinks.map((item) => item.name));
    gpLinks.forEach((item) => appendLinkChip(item.name, item.url, "gp-chip"));
    const gpNames = Array.isArray(article.gpNames) ? article.gpNames.filter(Boolean) : [];
    gpNames.filter((name) => !gpLinkedNames.has(name)).forEach((name) => appendChip(name, "gp-chip"));
    if (chips.childElementCount) {
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "tag-toggle";
      toggle.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
      chips.append(toggle);
      main.append(chips);
    }

    item.append(mark, main);
    return item;
  };

  const updateTagGroup = (group) => {
    const toggle = group.querySelector(".tag-toggle");
    if (!toggle) return;
    const chips = [...group.children].filter((child) => !child.classList.contains("tag-toggle"));
    group.classList.remove("collapsible", "collapsed", "expanded");
    group.style.maxHeight = "";
    toggle.hidden = true;
    if (chips.length < 2) {
      group.dataset.expanded = "0";
      return;
    }
    const firstTop = chips[0]?.offsetTop ?? 0;
    const hiddenCount = chips.filter((chip) => chip.offsetTop > firstTop + 2).length;
    if (hiddenCount <= 0) {
      group.dataset.expanded = "0";
      return;
    }
    const expanded = group.dataset.expanded === "1";
    group.classList.add("collapsible", expanded ? "expanded" : "collapsed");
    toggle.hidden = false;
    toggle.setAttribute("aria-expanded", expanded ? "true" : "false");
    toggle.textContent = expanded ? "접기" : `더보기 ${hiddenCount}`;
    toggle.setAttribute("aria-label", expanded ? "태그 접기" : `숨긴 태그 ${hiddenCount}개 더 보기`);
  };

  const updateTagGroups = () => {
    document.querySelectorAll(".cell-tags").forEach(updateTagGroup);
  };

  const renderGrouped = (target, items) => {
    target.replaceChildren();
    const groups = groupBySection(items);
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state visible";
      const visibleDate = activeBrief.visibleDate || activeBrief.reportDate || "선택한 날짜";
      empty.innerHTML = queryText()
        ? "<strong>검색 결과가 없습니다</strong><span>다른 기관명, 운용사명, 기사 키워드로 확인합니다.</span>"
        : `<strong>발행 없음</strong><span>${visibleDate}에는 공개된 브리프가 없습니다.</span>`;
      target.append(empty);
      return;
    }
    groups.forEach((groupItems, section) => {
      const block = document.createElement("section");
      block.className = "section-block";
      block.dataset.sectionName = section || "뉴스";
      const title = document.createElement("h2");
      title.className = "section-title";
      title.textContent = sectionLabel(section);
      const list = document.createElement("ul");
      list.className = "kpef-list";
      groupItems.forEach((cluster) => list.append(makeStory(cluster)));
      block.append(title, list);
      target.append(block);
    });
    requestAnimationFrame(updateTagGroups);
  };

  const render = () => {
    if (skeleton) skeleton.classList.add("hidden");
    if (dateControl) dateControl.hidden = Boolean(queryText());
    const newsItems = filtered();
    const noticeItems = filteredLpMonitor();
    updateBriefChrome();
    updateResultSummary(newsItems);
    renderLpMonitor(noticeItems);
    renderGrouped(todayList, newsItems);
  };

  const setView = (view) => {
    todayView.classList.toggle("active", true);
    navItems.forEach((item) => {
      item.classList.toggle("active", item.dataset.view === "today");
    });
  };

  const setViewFromHash = () => {
    setView("today");
  };

  document.addEventListener("click", (event) => {
    const tagToggle = event.target.closest(".tag-toggle");
    if (tagToggle) {
      const group = tagToggle.closest(".cell-tags");
      if (group) {
        group.dataset.expanded = group.dataset.expanded === "1" ? "0" : "1";
        updateTagGroup(group);
      }
      return;
    }

    const filterChip = event.target.closest(".kpef-chip[data-filter]");
    if (filterChip) {
      searchInput.value = filterChip.dataset.filter || "";
      setSearchOpen(true);
      setView("today");
      syncSearchUrl();
      render();
      searchInput.focus();
      return;
    }

    const navButton = event.target.closest("[data-view]");
    if (navButton) setView(navButton.dataset.view);
  });

  if (lpDetailClose) lpDetailClose.addEventListener("click", closeLpDetail);
  if (lpDetailBackdrop) lpDetailBackdrop.addEventListener("click", closeLpDetail);
  if (searchToggle) searchToggle.addEventListener("click", () => setSearchOpen(true));
  if (searchClose) {
    searchClose.addEventListener("click", () => {
      if (searchInput && searchInput.value) {
        searchInput.value = "";
        syncSearchUrl();
        render();
      }
      setSearchOpen(false);
    });
  }
  if (datePrev) datePrev.addEventListener("click", () => setBriefByOffset(1));
  if (dateNext) dateNext.addEventListener("click", () => setBriefByOffset(-1));
  if (dateInput) {
    dateInput.addEventListener("change", () => {
      const next = archive.find((brief) => brief.reportDate === dateInput.value);
      if (next) {
        setActiveBrief(next.reportDate);
        return;
      }
      updateDateControl();
    });
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeLpDetail();
      if (searchInput && !searchInput.value) setSearchOpen(false);
    }
  });

  if (searchInput) searchInput.addEventListener("input", () => {
    setSearchOpen(true);
    syncSearchUrl();
    render();
  });
  if (dateSelect) {
    dateSelect.addEventListener("change", () => setActiveBrief(dateSelect.value));
  }
  let tagResizeTimer = 0;
  window.addEventListener("resize", () => {
    window.clearTimeout(tagResizeTimer);
    tagResizeTimer = window.setTimeout(updateTagGroups, 90);
  });
  window.addEventListener("hashchange", setViewFromHash);
  render();
  setViewFromHash();
})();
"""


def app_asset_version() -> str:
    asset_payload = f"{service_css()}\n{service_js()}".encode("utf-8")
    return f"{zlib.crc32(asset_payload) & 0xFFFFFFFF:08x}"
