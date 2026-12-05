# 프로젝트 리드 현재 상태판

갱신: 2026-12-03 (작성: Claude)

새 작업을 시작하는 에이전트(Codex·Claude)가 가장 먼저 읽는 현재 상태 문서다. 여기에는 지금 유효한 상태·구조·규칙·다음 작업만 둔다. 날짜별 작업 기록은 [`docs/history/`](history/README.md)로 옮긴다. 2026-11-13 이전의 전체 기록은 [history/project_lead_control_center/until-2026-11-13.md](history/project_lead_control_center/until-2026-11-13.md)에 원문 그대로 있다.

## 문서 운영 규칙

- 작업 시작 시 읽는 문서는 네 개다: 이 문서, [LP 수집 현황](lp_collection_status.md), [재개 체크포인트](lp_resume_checkpoint.md), [서비스 품질 백로그](service_quality_backlog.md).
- 이 네 문서는 각각 40KB 이하로 유지한다. `scripts/check_architecture_contracts.py`가 검사한다. 넘기 전에 오래된 날짜별 항목을 `docs/history/<문서명>/YYYY-MM.md`로 옮긴다(원문 그대로, 최신이 위).
- 현재 상태는 고쳐 쓰고, 날짜별 경과는 체크포인트에 쌓는다. 같은 내용을 여러 문서에 복사하지 않는다.
- 사람이 읽을 수 있게 쓴다. 띄어쓰기를 지키고, 실행 ID·바이트 수는 근거로 필요한 만큼만 붙인다.

## 현재 공개 서비스 (LP 2026-12-02 확인, 기타 2026-11-13)

| 서비스 | 공식 주소 | 데이터 경로 | 상태 |
| --- | --- | --- | --- |
| 브리프(뉴스레터) | https://kpef-newsletter.vercel.app | 매일 수집 → Supabase → Vercel. 백업 미러 https://pkkong.github.io/kpef-newsletter/ | 매일 발행 정상 |
| LP 출자사업 | https://kpef-lp.vercel.app | 평일 2회 수집 설정 → Supabase 공개본 → Vercel | 22기관 128사업(12/5 17:05 KST 대기: 산업은행 2021 수시 산은 주관 3리그(검증 47491343065)·2021 정시 산은 주관 투자제안형 1,200억원 초과(검증 47496551096) 두 가져오기는 12/7 09:20 정기 발행 뒤 차례로 재검증·발행. 12/5 14:09 KST 이력 가져오기 발행 47481951363 `5e50077c…`: 산업은행 2020 성장지원펀드 산은 주관 4리그(PE·VC 공동 모집, 공식 선정 12개사) 추가. 그 전 127사업 12/5 07:15 KST 수동 수집 47432567422 `f3ab8070…`: 과기공 2020 마감·선정 수·보도 기준 결과 표시, 과기공 정기 수집 서울 경로 정상. 그 전 06:09 이력 가져오기 발행 47425147499 `7825d29c…`: 과기공 2020 PE 정기출자 추가. 그 전 126사업 12/5 02:25 KST 수동 수집 47381335671 `4ad7258a…`: 노란우산 2024 국내 블라인드 PE(금투협 재게시 서울 판독, 크레딧 리그 포함·연도 합계 제외) 추가. 그 전 125사업 `d770c8c4…`: 우본 2025 크레딧·2022~2024 인수금융. 그 전 121사업 12/4 20:15 수동 수집 47319588893 `a9407e34…`: 우본 2024 국내 PEF 메자닌전략 `크레딧` 추가. 그 전 120사업 `c1caa731…`: 국민연금 2024-2호 `크레딧` 표시(12/4 사용자 결정, 검토 목록 `data/lp_credit_programs.json`). 그 전 18:19 수동 수집 47301437614 `38e2db8a…`: 교직원 2021·2023 PEF 블라인드 추가 — 12/4 사용자 결정. 그 전 118사업 12/4 10:19 수동 수집 47240690768 발행 `15dac17d…`: 우본 2020·2022·IBK 2026 혁신펀드 추가, 군인공제회·과기공·국민연금 보도 기준 결과 반영. 09:30 실행은 발행 시간 초과로 실패했으나 부분 반영 없음. 그 전 115사업 `7046e73e…`: 수은 2020~2023 PE 7사업. 그 전 108사업 `06faed33…`: MG 2020·노란우산 2025 PE 추가. 노란우산 2025는 협회 재게시 검토 목록 `data/lp_shared_history_reviews.json` 경로). 표 보기·운용사별 선정 행렬·운용사 이력·기관 페이지 연도별 공고 기준 PE 출자 예정 합계 운영 중. 삼성 목록 403(모바일·데스크톱)은 남음. 혼합 법형태는 사용자 결정 대기, 크레딧은 12/4 결정으로 `크레딧` 표시 공개 진행 중 |
| GP 운용사 | https://kpef-gp.vercel.app | 금감원 분기 자료 → Supabase 스냅샷 → Vercel | 2025Q4 기준. 프로필에 LP 선정 이력 표시(11/13). 없는 페이지는 404 |
| Wiki | — | — | 사용자가 다시 기획할 때까지 숨김 |

공개 하단 메뉴는 `브리프 / LP / GP` 세 개로 고정한다.

## 시스템 구조

- **GitHub Actions**: 수집·발행·배포·감시를 실행한다. 정기 실행은 아래 workflow 표 참고.
- **Supabase**(프로젝트 `fhigakwodmfjwtttwyyj`, 세 서비스 공용 서버): 서비스별 비공개 원본 스키마와 공개 읽기용 스키마를 가진다. LP 원본은 `lp_program_private`(`program_state`, `collection_runs`, `documents` 등). 큰 수집 보고서는 비공개 Storage 버킷 `lp-collection-reports`에 두고 DB에는 위치만 기록한다(예산 900MB, [보관 운영](lp_report_storage_operations.md)).
- **Vercel**: 서비스마다 독립 앱(`services/<service>/web/`). 공개 읽기 키만 쓴다. 다른 서비스를 import·호출하지 않는다.
- **GitHub Pages**: 뉴스레터 백업 미러만. 공식 경로가 아니다.

### LP 수집·발행 흐름

1. `collect-kgrowth-programs.yml`의 수집 job들이 기관별로 병렬 수집한다: 공유 협회 공고(`collect_shared_lp_notices`), 기관 게시판(`collect_lp_institution_boards` + `lp_board_adapter_*`), 교직원공제회, 우정사업본부, 수출입은행, 한국벤처투자 원문.
2. `collect` job이 `lp_publication_runner.py` → `publish_lp_programs.py`로 판독·검증·발행한다. 사업 단위 묶기·PE 범위 판단은 `lp_notice_publication.py`, 화면 생성은 `lp_program_service.py`·`lp_program_detail.py`.
3. 보도 기준 선정 결과는 `data/lp_reported_results.json`을 발행 때 붙인다(공식 명단이 생기면 자동으로 숨김). 새 보도 후보는 주간 workflow가 찾고 사람·에이전트가 검토해 이 파일을 고친다.
4. 발행 뒤 공개 페이지가 이번 실행과 같은지 확인하고, 마지막에 기관별 접속 장애를 보고한다. 장애 보고 단계만 실패하면 run은 failure지만 공개는 정상일 수 있다.

## 현재 LP 담당·실행 경계

- 2026-12-02부터 Claude가 LP 미션의 Project Lead다(사용자 지시로 Codex에게서 인계). 인수·통합·문서·최종 검증을 맡고, 독립 작업에만 하위 에이전트를 쓴다.
- Codex `lp-db` 예약은 12/2 23:44 사용자가 껐다고 확인했다. Claude 쪽 반복 예약은 하나만 둔다: 23:46 사용자 승인으로 만든 시간별 예약 `trig_01ACVfqTBG63JzVoUKVq5dFi`(매시 46분, 클라우드). 미션 완료 시 사용자에게 끄기를 요청한다. 사용량 자연 회복 후 미완료 단위를 이어가며 유료 충전·리셋·예산 증액은 하지 않는다. GitHub Actions 정기 수집은 유지한다.
- 12/2 23:33 Claude 세션에 GitHub가 연결되어 push·워크플로 실행이 가능하다. Claude 세션의 로컬 검사는 CI와 같은 pypdf 6.10·olefile 0.47을 써야 판독 차이를 놓치지 않는다.
- 2026-11-17 사용자가 LP 미션의 필요한 운영 발행·수집·배포를 담당자 판단으로 진행하도록 승인했다(AGENTS.md). 매번 재승인을 요청하지 않으며 원문·범위·기존 데이터 보존 검사와 실행 중복 방지, 실제 공개 확인을 유지한다. 새 코드와 실제 운영 반영은 구분한다.

## 서비스 책임

- 브리프: 매일 클리핑·분류·태그·검색·아카이브. 품질 개선은 별도 담당 채팅이 맡았던 영역이므로 통합 기준과 회귀 조건만 이 문서에서 관리한다.
- LP: 출자기관·출자사업 공고·단계·선정 운용사. 수집 범위는 [LP 수집 현황](lp_collection_status.md).
- GP: 운용사 디렉토리·프로필·시장 통계·People·관련 뉴스.
- 검증·배포: 회귀 검사, 구조 계약, 공개 주소 확인, 배포 상태.

## 반드시 지킬 제품 결정

- 반복되는 사용자 지적은 단순 실수가 아니라 지시 관리 실패로 보고 규칙 문서에 반영한다.
- 공개 화면은 하나의 제품처럼 보여야 한다. 기준은 혁신의숲 같은 데이터 디렉토리 서비스다. 화면 규칙은 [design_system.md](design_system.md).
- 운영자용 표현(`관리자`, `자동 생성`, `source/evidence`, `검토 대기`, `보강 필요` 등)을 공개 화면에 노출하지 않는다. 없는 값은 표시하지 않는다.
- 화면 유형: 뉴스는 평평한 기사 목록, LP/GP 목록은 표에 가까운 행 목록, LP/GP 상세는 프로필, LP 공고는 행 카드, Wiki는 문서형(현재 숨김).
- 생성된 HTML을 직접 고치지 않는다. 원본 코드를 고치고 다시 생성·검증한 뒤 발행한다.
- LP 공개 기준·보도 기준 결과·대형 LP PE 공개·PE·VC 공동 모집 표시는 `AGENTS.md` Project Context의 사용자 결정(2026-11-12 공개 기준·2026-11-15 원문 출처 우선순위)을 따른다.
- 출자기관 공개 목록은 직접 운용사를 선정하는 기관만. OCIO 위임형 기금은 내부 분류로 둔다. 법적 LP 유형(`legal_lp_category`)과 공개 등급(`coverage_tier`, `display_enabled`)은 따로 관리한다.
- 금감원 통계의 GP 수는 펀드별 대표 운용사 기준이며 공동 운용사 수와 섞지 않는다.

## 정기·운영 workflow

| 구분 | workflow | 시각(KST) / 용도 |
| --- | --- | --- |
| LP 정기 | `collect-kgrowth-programs` | 평일 09:20·15:20 수집·발행 |
| LP 정기 | `lp-collection-watchdog` | 평일 매시 05분, 수집 누락 시 대신 실행 |
| LP 정기 | `maintain-lp-report-storage` | 수집 뒤 자동, 오래된 보고서 보관·정리 |
| LP 정기 | `audit-lp-official-inventory` | 일요일 10:00, 공식 목록 독립 대조 |
| LP 정기 | `find-lp-reported-results` | 월요일 08:43, 브리프 기사에서 선정 결과 보도 후보 찾기(읽기 전용, [절차](lp_reported_results_operations.md)) |
| LP 복구·진단 | `recover-lp-publication`, `diagnose-lp-board-http`, `diagnose-lp-inventory-failures` | 발행 복구, 공식 응답 제한 진단(12/3 `moel_eif_truefriend`: 한국투자증권 공지 연도별 전수 읽기 추가), 감사 실패 진단 |
| LP 원문 확인 | `verify-lp-kgrowth-history` | 요청 파일 push로 누락 상세 최대 2건, 보도자료 첫 목록, 공동 원모집 펀드명 검색 최대 2건 또는 검증한 검색 2쪽 1건의 응답을 보존. 명단 연결과 발행은 별도 경로 |
| LP 가져오기 확인 | `verify-lp-history-import` | 고정 원본에서 가져오기·공식 FAQ 보강 후보를 재생한다. 읽기 전용으로 기존 주소·조건·명단·별칭과 저장 크기를 대조한다. 운영 상태·검토 메모를 artifact에 내보내지 않음. DB 쓰기·발행 없음 |
| LP 과거 이력 | `discover-lp-history`, `discover-ktcu-history`, `inspect-lp-history`, `collect-lp-history-bodies`, `collect-lp-history-attachments`, `collect-kgrowth-history-attachments`, `plan-lp-history-attachments`, `prepare-lp-history-publication`, `publish-lp-history` | 2020년 이후 이력 수집(진행 중 과제) |
| LP 배포·설정 | `deploy-lp-vercel`, `deploy-lp-source-worker`, `configure-lp-reviewer` | 앱 배포, 서울 경유 수집 중계, 검토자 설정 |
| 브리프 | `deploy-newsletter-pages`(매일 08:37), `newsletter-watchdog`(09:22), `sync-newsletter-supabase`, `deploy-newsletter-vercel`, `apply-newsletter-supabase-migration`, `check-newsletter-vercel-readiness` | 미러 수집·빌드 → Supabase 동기화 → Vercel |
| GP | `deploy-gp-fss-pages`, `publish-gp-people-from-supabase`, `deploy-gp-vercel`, `apply-gp-supabase-migrations` | 금감원 자료 발행, People만 재발행, 앱 배포 |
| 공통 | `test-regressions` | push·PR마다 회귀 검사 |

LP 미션의 운영 workflow 실행·배포는 2026-11-17 승인 범위에서 검증 후 담당자가 판단해 수동 실행한다. 다른 서비스의 승인 범위는 별도로 따른다. 일회성 진단 workflow는 목적을 다하면 삭제하고 이 표를 고친다.

## 검사·빌드 명령

공통 검사(로컬 기준 환경: Python 3.12 + `services/newsletter/web/requirements.txt` + `olefile==0.47` + `pypdf==6.10.0`):

```bash
python3 scripts/run_regression_tests.py          # 2026-11-18 기준 1,700검사
python3 scripts/check_architecture_contracts.py
npm ci --prefix scripts/tests/sql --ignore-scripts && npm test --prefix scripts/tests/sql
```

전체 금감원 fixture가 없는 checkout에서는 실데이터 검사 5개가 명시적으로 skip된다. 테스트 0개 파일이나 실행 실패를 성공으로 보지 않는다.

기타 자주 쓰는 명령:

```bash
python3 scripts/build_newsletter_bundle.py --date YYYY-MM-DD --archive-limit 30   # 뉴스레터 단독 빌드
python3 scripts/check_public_frontend.py --services newsletter                     # 공개 화면 계약
python3 scripts/check_fss_statistics_ready.py --db db/private_equity.db --expected-latest-period 2025Q4
curl -fsS "https://kpef-newsletter.vercel.app/health.json?refresh=1"
```

`scripts/build_site_bundle.py`(로컬 통합 정적 빌드)는 브리프·GP·Wiki만 만든다. LP는 `services/lp/web` 앱이 Supabase 공개본으로 보여 주며 정적 LP 페이지 경로는 2026-11-13에 삭제했다.

구조 계약 검사는 workflow가 부르는 테스트 모듈·스크립트가 실제로 있는지도 확인한다. 모듈을 지우면 그 이름을 쓰는 workflow도 같이 고친다.

## 완료 보고 전 필수 검증

- 회귀 검사와 구조 계약 검사 통과.
- 화면이 바뀌면 생성 결과를 확인하고, 운영 반영 뒤 공개 주소에서 다시 확인한다. 모바일 390px·데스크톱 1280px 중 못 본 쪽은 보고에 적는다.
- 브리프가 바뀌면 Vercel과 Pages의 `report_date`, 기사 수, 아카이브 순서가 같아야 한다.
- 로컬 완료(코드·검사)와 운영 반영(실행·배포·공개 확인)을 구분해서 보고한다.

## 인계 양식

```text
역할:
목표:
담당 파일:
금지 파일:
현재 제품 결정:
이미 반영된 사용자 지적:
필수 검증:
기대 산출물:
커밋/배포 기대치:
```

받는 쪽은 대화 기억에 의존하지 않고 `AGENTS.md`와 이 문서부터 읽는다.

## 알려진 리스크 (LP: 2026-11-26, 기타: 2026-11-13)

- **LP 정기 실행 지연:** 11/26 09:20 정기 수집이 생성되지 않았다. 11:40 자동 보완에서 발행·공개 확인을 마쳤다. 기관별 장애 보고는 수집 현황 문서에서 확인한다.
- **LP 기관 목록 오류:** 11/26 보완에서 삼성자산운용 산재보험기금 모바일 목록은 HTTP 403, 미래에셋 고용보험기금 목록은 4건 미완료였다. 12/3 21:00 수집과 12/4 02시 KST 전후 읽기 전용 진단 4회 중 3회에서도 미래에셋 목록 응답이 27~28KB에서 끊겼다(curl 56) — 간헐이 아니라 잦은 장애로 보고 다음 정기 수집에서 반복 여부를 확인한다(작성: Claude). 삼성 모바일 첫 요청은 macOS·Ubuntu 진단에서도 모두 HTTP 403이었다. 두 기금의 기존 공개 명단은 유지됐다.
- **LP 과학기술인공제회 해외 접속 제한(12/3 확인, 작성: Claude)**: 11/13 한때와 12/3 15:33부터 410, 20:17부터는 `해외 접속 제한 안내` 페이지. 기관 정책상 해외(GitHub 실행기) 접속 차단이라 새 공고 수집이 멈췄다(공개 7사업 보존). 서울 전송기 경유 여부는 사용자 판단(백로그 B-8a).
- **LP 중기중앙회 첨부 링크 형식 변경(12/3 확인·수정, 작성: Claude)**: 상세 첨부 링크가 `seq=숫자`에서 `seqEncr=16진수`로 바뀌어 5건이 판독 실패했다. 어댑터 수정 `195aa3d`, 다음 수집에서 회복 확인.
- **LP 금투협 협회 게시판 실행기 차단(12/3 확인, 작성: Claude)**: 금투협 m_212·m_17이 11/27부터 GitHub 실행기에서 첫 화면까지 시간 초과다(서울 전송기로는 정상). 장애 보고의 `협회 목록·본문 오류` 숫자로만 보여 1주일간 놓쳤다. 서울 전송기 범위 확장은 운영 규칙 변경이라 사용자 판단 대기([백로그 B-8b](service_quality_backlog.md)). 과학기술인공제회도 12/3 15:33부터 실행기 410 차단(B-8a).
- **LP 결과 명단 공백:** 고용보험기금의 중복 모집 문제는11/17 PE2곳 선정 완료와 원문 연결까지 공개 확인했다. 산업은행 국민성장1·2차와 과거 공동 공고는 공식 결과 이벤트와 명단 표시를 따로 검증·보강한다. 공식 원문이 생기면 보도 기준보다 우선한다.
- **농협 주간 감사 DNS 실패**: 11/8 주간 감사에서 농협 검색 7개가 DNS 오류였다. 진단은 끝났고 원래 실패 기록은 유지한다.
- **공용 Supabase 서버**: 세 서비스가 같은 서버를 쓴다. 앱·배포는 분리됐지만 DB 서버 장애는 함께 겪는다. DB 용량과 Storage 예산(900MB)을 발행 때 검사한다.
- **뉴스레터**: 분류·태그 품질은 계속 관리 대상이다. 분류 로직을 바꾸면 `services/newsletter/tests/test_daily_news_logic.py`에 제목 기반 회귀 검사를 추가한다. 매일 자동 발행은 `stable` 소스 프로필을 쓴다(전체 67개 소스는 수동 `all` 실행만). 장애 판단은 GitHub Actions 로그와 공개 `health.json`/`archive.json`을 기준으로 한다.
- **금감원 원천**: 2015Q4·2016Q1 `.xls` 두 파일은 SHA로 보존 확인만 하고 DB에는 넣지 않는다.

## 다음 작업

현재 재개 지점과 작은 다음 단위는 [재개 체크포인트](lp_resume_checkpoint.md) 맨 위 항목, 서비스 개선 후보는 [서비스 품질 백로그](service_quality_backlog.md)를 따른다.

## 종료 체크리스트

- 반복될 사용자 지적을 규칙 문서에 반영했는가?
- 생성물을 손으로 고치지 않고 원본에서 다시 만들었는가?
- 검사·빌드·공개 확인을 실행하고 결과를 보고했는가?
- 로컬 완료와 운영 반영을 구분해 보고했는가?
- 체크포인트에 `작성: Claude` 또는 `작성: Codex`로 남기고 commit했는가?
