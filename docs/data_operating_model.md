# 데이터 운영 모델

최종 수정: 2026-09-07 KST

이 문서는 DB와 공개 화면 사이의 책임선을 정의한다. 핵심 원칙은
`raw source -> canonical entity -> review/evidence -> public view -> static HTML`이다.

## 데이터 흐름

1. `Raw source` 원천 자료
   - 크롤러, 뉴스 원문, CSV, 금감원 자료, 공식 공고, PDF/HWP, 수동 seed URL.
   - 원문 보존이 목적이다. 공개 화면이 직접 읽지 않는다.

2. `Canonical entity` 표준 entity
   - GP, Fund, LP Institution, LP Commitment Program, Notice Event, Person, News.
   - 안정적인 ID와 표준 이름을 갖는다.

3. `Evidence / Review` 근거와 검토
   - 어떤 값이 어디서 왔는지, 공개 가능한지, 검토가 필요한지 저장한다.
   - 추정값은 공개 facts로 승격하지 않는다.

4. `Public read model` 공개 read model
   - 공개 화면이 읽는 DB view, JSON export, archive contract.
   - 내부 상태와 후보 데이터를 제거한 후의 결과다.

5. `Public surface` 공개 화면
   - Vercel이 `브리프 / LP / GP`의 유일한 공식 public runtime이다. GitHub Pages는 정적 backup mirror이며 runtime source나 기본 공개 URL이 아니다.
   - 공식 Brief 앱은 검증된 mirror archive를 Supabase public read model로 동기화한 뒤 Vercel에서 읽는 결과다.
   - 공식 GP Market/Directory는 FSS readiness를 통과한 `gp_public_snapshots`와 public page artifact를 Supabase에 atomically publish한 뒤 Vercel에서 읽는 결과다.
   - LP의 목표 경로도 `공식 원천 → Supabase canonical LP data → published LP public read model → Vercel`이다. local SQLite와 static export는 이 전환 전의 build helper이며 영속 service DB가 아니다.
   - DB나 CSV가 바뀌어도 build, sync, deploy, public verification 전까지 공개 화면은 바뀌지 않는다.

## 상태값 분리 원칙

상태값을 한 필드에 섞지 않는다.

- 법적 유형: 자본시장법상 기관전용 사모집합투자기구 LP 적격 유형.
- 서비스 등급: 핵심 직접 LP, 정책펀드, OCIO pool, 후보.
- 공개 여부: 공개 화면에 올릴지 말지.
- 검토 상태: 후보, source-derived, verified, conflict, rejected.
- 사업 진행 상태: 공고중, 접수마감, 1차 선정, 선정완료, 취소, 히스토리.
- 출처 신뢰도: official, authoritative media, derived, weak.

예를 들어 `coverage_tier=candidate`는 서비스 운영 등급이고, 법적 LP 유형이나
공개 문구가 아니다. 공개 row에 등급 배지처럼 노출하지 않는다.

## LP 출자사업 모델

LP Notice는 공고 row 목록이 아니라 출자사업 lifecycle이다.

- `LP Institution`: 출자기관 또는 자금 주체.
- `Commitment Program`: 하나의 출자사업. 예: `은행권 중견기업 밸류업펀드 3차`.
- `Notice Event`: 공고, 정정, 서류심사, 1차 선정, 최종 선정, 취소.
- `Selected GP`: 사업에 연결된 선정 GP.
- `Source Evidence`: 공식 공고, 첨부문서, 기사, 원문 URL.

원칙은 `사업 1개 = 공개 카드 1개`다. 공고/서류심사/선정결과가 각각 카드로
쪼개지면 실패다. 새 이벤트가 들어오면 같은 사업 카드의 상태와 이력이 갱신되고,
최신 이벤트 기준으로 목록 위치가 올라간다.

현재 `lp_commitment_notice`는 notice event 성격이 강하다. 장기적으로는
`lp_commitment_program` 또는 동등한 canonical program layer를 추가하고,
기존 notice row는 event로 연결한다. 그 전까지 public lifecycle view에서
사업 단위 병합을 책임진다.

## 공개 노출 기준

공개 LP/Notice 데이터는 아래 조건을 통과해야 한다.

- 기관은 직접 GP/위탁운용사를 선정하거나, 사용자가 명시한 전략기관이어야 한다.
- OCIO/위임형 공적기금은 별도 pool에 두고 기본 LP 디렉토리에서 제외한다.
- PE/VC/대체 출자공고·선정 이력이 없는 기관은 후보 pool에 둔다.
- KIC, 수협, 캠코는 사용자 지정 전략기관 예외로 공개 유지한다.
- 후보 parser나 weak source에서 온 공고는 public-ready가 되기 전까지 숨긴다.
- 과거 마감일만 있는 row를 오늘의 모집중 공고처럼 표시하지 않는다.

## 공개 renderer 계약

Renderer는 public read model을 HTML로 표현하는 역할만 한다.

- 후보 row를 renderer에서 숨기는 방식만으로 공개 품질을 보장하지 않는다.
- DB view/export 단계에서 공개 가능 데이터만 남긴다.
- 화면에는 `candidate`, `monitor_status`, `confidence`, `source/evidence`,
  `자동 생성`, `검토 대기` 같은 내부 표현을 노출하지 않는다.
- 공개 숫자와 목록은 손으로 HTML에 박지 않는다. source data에서 읽어 빌드한다.

## 서비스 간 Public Contract

서비스 간 데이터 연결은 canonical DB 공유가 아니라 읽기 전용 public contract로 한다.

| 발행 서비스 | public contract | 사용하는 서비스 | 허용된 역할 |
| --- | --- | --- | --- |
| Brief | `archive.json` / Supabase newsletter public read model의 entity link. 기사별 확인된 링크 `gpProfileLinks`·`lpProfileLinks`·`programLinks`(read model 열 `profile_links`, E-3) | LP, GP | 관련 뉴스 링크와 기사 출처 표시. LP 기관·출자사업 페이지의 `관련 브리프`는 저장된 링크(LP 주소·ID 일치)만 뒤집어 쓰고 이름으로 다시 추정하지 않는다(`lp_brief_links.py`). GP는 링크 ID가 자기 운용사 ID와 맞을 때 우선 연결한다. LP는 `newsletter_public_issue_articles`에서 선정 결과 보도 후보를 찾는 데도 쓴다(내부 검토용, 공개 화면 직접 반영 없음) |
| LP | Supabase RPC `lp_public_notice_context()` (`lp-public-notice-context-v1`. `notices`는 공식 선정 결과만. E-3부터 `programs`(공개 사업 전체의 공식 단계 날짜·연도·범위·선정 운용사)와 `institutions`(기관 페이지 목록)를 함께 둔다. LP 발행 때 `program_state.data.public_notice_context`로 저장) | GP, Brief | GP 프로필의 LP 선정 이력 표시(`hydrate_gp_lp_context.py`, `notices`만 읽음). Brief는 기관 페이지가 있는 LP 태그만 링크하고, 기사 하나가 한 기관·서술된 단계·날짜(공식 단계 -2~+21일)·서술 연도·크레딧/VC 범위·선정 운용사와 모두 맞는 사업이 정확히 하나일 때만 출자사업 상세를 연결한다. `programs`가 없던 이전 발행본은 `notices`의 공고일·결과일만 쓴다. E-3 3단계부터 `fundCommitments`(검토된 결성·약정·납입·철회 사실, 공식 원문 URL과 금감원 펀드 ID)를 함께 두고, GP 펀드 탐색은 펀드 ID가 같은 행에만 LP 링크를 단다. 이름·날짜로 추정하지 않으며 없는 키는 0건으로 읽는다. 옛 `lp-notices.json` 정적 파일은 Supabase 설정이 없을 때만 쓰는 fallback |
| GP | Supabase GP public snapshot/page artifact. LP는 게시 스냅샷의 `gp-<id>.html` 경로와 `<h1>` 운용사명을 읽는다. Brief는 게시 스냅샷 `gps.html`의 `gp-card` `data-name`(공개 운용사명)·`data-url`(`gp-<id>.html`)·`data-active`를 읽는다(공개 키, 읽기 전용) | Brief, LP | GP profile URL과 공개 프로필 정보 연결. LP는 GP master ID 또는 정규화한 이름이 하나로 맞을 때만 `GP 프로필` 링크를 단다. Brief는 기사 표시용 GP 태그를 만든다(`newsletter_entity_tags.py`: 운용 중이거나 프로필이 있는 운용사 + 검토된 별칭 `news_gp_alias_overrides.csv`). 기사 선별·섹션 분류에는 쓰지 않는다 |
| LP | 저장소의 LP 기관 마스터 `data/lp_institutions.csv`(기관 코드·이름·별칭) | Brief | Brief 기사 표시용 LP 태그(+ `news_lp_alias_overrides.csv` 언론 약칭). 네트워크 읽기가 없다. 기관 코드는 LP 기관 페이지 `institution-<code>.html`과 같은 값이다 |

- contract에는 공개 가능한 값과 stable schema version만 넣는다. raw excerpt, candidate, confidence, 운영 상태는 넣지 않는다.
- 소비 서비스는 contract를 자기 임시 build/read model에 복사해 사용할 수 있지만, 발행 서비스의 canonical DB를 직접 쓰거나 바꾸지 않는다.
- contract fetch 장애는 소비 서비스의 enrichment만 생략하게 한다. 소비 서비스의 통계·목록·기본 발행을 실패시키거나, 마지막 정상 context를 빈 값으로 대체해서는 안 된다.
- cross-service ID는 참조값이지 cross-service foreign key가 아니다. 각 서비스는 상대 canonical table 없이도 자기 DB를 열고 정리할 수 있어야 한다.
- service contract의 기본 transport는 Supabase published public read model이다. GitHub Pages JSON은 mirror 검증·장애 복구용 fallback으로만 허용하며, Vercel runtime의 primary data path로 두지 않는다.

### 한 서비스 장애가 다른 서비스에 주는 영향 (2026-11-13 점검, 작성: Claude)

서비스끼리 읽는 것은 모두 부가 정보(enrichment)다. 상대 서비스가 멈추거나 형식이 깨져도 자기 수집·발행은 계속된다.

| 읽는 쪽 ← 상대 | 읽는 것 | 상대 장애 시 동작 | 확인 테스트 |
| --- | --- | --- | --- |
| Brief ← GP | `gps.html` 운용사 목록(GP 태그) | GP 태그만 직전 아카이브 값을 유지하고 LP 태그·발행은 계속. 경고 출력 | `test_newsletter_entity_tags.FailureIsolation` |
| Brief ← GP·LP 공개 사본 | Supabase가 안 되면 공개 `gps.html`·`institution-directory.html`을 읽되, 이전 앱의 `X-GP-Snapshot-Id`·`X-LP-Run` 헤더나 정적 사이트 자체 `/health.json`의 `snapshot_id`(GP)·`run_id`(LP)로 발행본임이 확인될 때만 쓴다. 그것도 안 되면 `services/newsletter/data/published_directories.json`(마지막 검증 발행본의 운용사명·GP 번호·기관 코드, `pin_public_directories.py`로 갱신)을 쓴다. 이 목록은 발행본에 실제로 있는 프로필·기관 화면만 링크하고 사업 링크는 만들지 않는다 | 경고 출력. 고정 목록도 못 읽으면 직전 아카이브 값 유지 | `test_published_directories` |
| Brief → GP·LP 주소 | 저장된 기사 링크와 화면 아래 LP·GP 버튼은 `GP_PUBLIC_URL`·`LP_PUBLIC_URL`이 있을 때만 화면을 만들 때 새 주소로 바꾼다(`kpef-gp/lp.vercel.app` 원본 주소의 경로 유지). `archive.json` 원본은 바꾸지 않는다 | 설정이 없으면 지금과 똑같다 | `test_published_directories.SiblingAddressTests` |
| Brief → 새 브리프 주소 | `deploy-newsletter-pages.yml`이 공개 복사본 발행·확인 뒤 `deploy-static-site.yml`(service newsletter)을 부른다. 저장소 변수 `STATIC_BRIEF_AUTO_DEPLOY=true`와 main일 때만. 새로 발행한 실행은 일반 `archive.json` 주소가 이번 실행이 만든 파일과 sha256이 같아질 때까지 기다린 뒤 올리고, 이미 최신이라 건너뛴 실행은 새 주소의 기사·태그가 복사본과 다를 때만 올린다. 올린 뒤 새 주소 `/health.json` 날짜·건수·호 수와 `archive.json` 기사·태그(링크는 주소 제외)를 복사본과 대조한다. watchdog은 `STATIC_NEWSLETTER_URL`이 있으면 Vercel 대신 새 주소를 보고, Vercel이 꺼진(402 DEPLOYMENT_DISABLED) 날에는 DB 동기화를 띄우지 않는다 | 실패해도 공개 복사본 발행은 그대로, 실행은 실패로 표시 | `test_public_status` |
| Brief ← LP | 저장소 `data/lp_institutions.csv`(태그), RPC `lp_public_notice_context()`(기관·출자사업 링크) | 태그는 네트워크 의존 없음. 파일이 깨지면 LP 태그만 직전 값 유지. RPC 장애면 LP 기관·출자사업 링크만 직전 아카이브 값을 유지(없으면 이름 태그만) | 같은 테스트, `test_newsletter_profile_links.LinkFailureIsolation` |
| LP ← GP | 게시 GP 프로필 목록(`gp-<id>.html`, `<h1>`) | 직전 LP 발행에 저장한 `gp_profile_contract`로 링크 유지. 발행 계속 | `test_lp_program_publish.GpProfileContract` |
| LP ← Brief | 주간 보도 결과 후보(별도 workflow). 게시 아카이브 `archive.json`의 링크(`관련 브리프`, `LP_BRIEF_ARCHIVE_URL`로 켬) | 후보 workflow만 실패. LP 수집·발행과 무관(공개 반영은 사람이 검토한 `data/lp_reported_results.json`). 아카이브 읽기 실패면 직전 발행에 저장한 `brief_context`를 그대로 쓴다 | `test_lp_brief_links.PublisherIsolation` |
| GP ← LP | RPC `lp_public_notice_context()` | 네트워크 오류는 3회 재시도. 그래도 실패하면 해당 단계만 실패(continue-on-error)하고 GP 배포는 계속되지만, 그 배포의 프로필에서는 LP 선정 이력이 빠진다. GP 배포는 수동 실행이라 실행 화면에서 경고를 확인하고 다시 돌린다 | `test_hydrate_gp_lp_context.ContractReadRetries` |
| GP ← Brief | 게시 아카이브 `archive.json` | 위와 같다(관련 뉴스가 빠진 채 배포될 수 있음) | `test_hydrate_gp_news_context.ContractReadRetries` |

공통으로 막힐 수 있는 것은 공유 기반 두 가지다. ① Supabase 프로젝트 자체가 멈추면 세 서비스의 발행과 Vercel 화면이 함께 영향을 받는다(서비스 간 연결 문제가 아니라 공용 저장소 장애). ② `services/shared` 공용 코드의 오류는 여러 서비스 빌드에 같이 퍼질 수 있어 회귀 검사(`scripts/run_regression_tests.py`)가 막는다. 남은 개선: GP 배포도 LP처럼 직전 정상 context를 보관했다가 쓰는 방식.

## 뉴스레터 Supabase 데이터 모델

뉴스레터의 Supabase 전환은 두 층으로 구분한다. 수집 원본과 운영 이력은
Supabase canonical collection이 기준이고, Vercel이 읽는 공개 화면 데이터는
별도 public read model이다. 개발자 컴퓨터의 SQLite는 기준 DB가 아니며,
기존 수집기 호환을 위해 GitHub Actions 실행 중에만 Supabase에서 복원되는
임시 작업본이다.

### Canonical collection

- `newsletter_canonical_sources`: 수집 source registry와 활성 상태.
- `newsletter_canonical_runs`: 매일 수집 실행 이력과 결과 수치.
- `newsletter_canonical_documents`: 원문 URL, 본문, relevance, 검수 상태,
  분류 입력값을 포함한 표준 기사 record.
- `newsletter_canonical_tags`, `newsletter_canonical_entity_links`: taxonomy와
  GP/LP 등 엔티티 연결 결과.
- `newsletter-raw` private Storage bucket: 오류 분석용 수집 원문 HTML을 30일
  캐시한다. 만료된 파일과 `raw_html_path`는 다음 수집 동기화에서 제거하며,
  기사·분류·태그 record는 유지한다. `raw_html_path`는 이 버킷의 `supabase://`
  위치만 기록한다.

이 테이블과 버킷은 RLS로 비공개다. service role을 가진 수집 작업만 읽고 쓴다.
public browser나 Vercel의 publishable key는 raw body, review 상태, source 설정을
읽을 수 없다.

GitHub Actions의 `Build newsletter mirror`는 다음 순서로 실행한다.

1. 유지하는 source CSV를 Supabase canonical source registry에 반영한다.
2. Supabase canonical collection을 새 임시 SQLite 파일로 복원한다.
3. 기존 Python 수집·분류기를 그 임시 파일에 실행한다.
4. raw HTML을 private Storage에 올리고, source/run/document/tag/link 결과를
   Supabase canonical collection으로 다시 동기화한다.
5. 그 뒤에만 정적 backup mirror와 공개 read model을 갱신한다.

따라서 노트북에 있는 `db/*.sqlite` 파일을 수집 이력이나 발행 기준으로 쓰지 않는다.

### 동기화 교체 계약 (2026-09-07 운영 migration 적용)

- `newsletter_atomic_sync.py`는 전체 payload를 비공개 `newsletter_sync_parts`에 제한된 크기로 적재한 뒤 `publish_newsletter_sync`를 한 번 호출한다. 건수·참조 검사와 운영 테이블 갱신은 하나의 transaction이며, 중간 오류는 모두 rollback한다.
- canonical 태그/entity 교체 범위는 전달된 document로 한정한다. payload에 없는 기사의 연결을 지우지 않는다.
- public issue 연결은 전달된 issue 범위에서 교체하며 빈 issue와 0번 섹션을 보존한다. 같은 URL의 기사 내용은 archive에서 가장 최근 발행일의 값을 사용한다.
- 완료 영수증 `newsletter_sync_receipts`는 응답 유실 후 같은 요청의 재시도를 허용한다. staging/receipt와 발행 함수는 service role 전용이다.
- raw HTML 파일 업로드는 별도 Storage 작업이다. 만료 파일 조회·삭제 실패는 경고이며 이미 성공한 기사 동기화나 당일 발행을 실패 처리하지 않는다.
- 새 클라이언트 실행 전에 `20260906090000_newsletter_atomic_sync.sql`을 적용한다. 운영 적용 상태는 control center에서 확인한다.

### Public read model

- `newsletter_issues`: 발행일 단위 issue.
- `newsletter_articles`: URL 기준 canonical article.
- `newsletter_issue_articles`: 특정 issue에 노출되는 기사와 순서.
- `newsletter_article_tags`, `newsletter_article_entities`: 공개 가능한 태그와 GP/LP 링크.
- `newsletter_public_issue_articles`: Vercel 앱이 읽는 article-level public view.

GitHub Actions의 `Build newsletter mirror`는 canonical collection 동기화까지 끝낸 뒤
archive를 만들고 GitHub Pages backup mirror를 검증한다. 그 뒤 별도
`Sync newsletter Supabase read model` workflow가 `sync_newsletter_supabase.py`로
최근 30개 공개 issue를 갱신한다. Vercel app은 Supabase를 우선 읽고, Supabase가
비어 있거나 장애일 때만 public `archive.json`을 fallback으로 사용한다. Mirror는
최신인데 Vercel/public read model만 뒤처졌을 때는 수집을 다시 돌리지 않고 이
recovery workflow로 공개 read model만 다시 맞춘다. 같은 발행일을 재동기화할 때는
기존 `newsletter_issue_articles` 연결 삭제와 archive 기준 재삽입을 하나의 DB transaction에서
완료해야 한다. 별도 REST DELETE와 POST로 나누면 안 된다. 그렇지 않으면 public mirror보다 Supabase/Vercel 기사 수가 많아지는 stale
link가 생긴다.

같은 발행일의 백업 기사 수가 더 많다고 더 최신인 것으로 판단하지 않는다. 정정으로
기사가 줄거나 0건이 될 수 있으므로 같은 날짜는 Supabase 공개본을 우선한다. 백업의
발행일이 더 최신이거나 정식 자료 조회가 실패한 경우에만 fallback으로 대체한다.

Vercel archive 재구성은 두 층을 함께 읽어야 한다.

- `newsletter_issues`가 날짜 이동과 30일 archive skeleton의 source of truth다. 기사 0건인 날짜도 GitHub Pages archive와 동일하게 유지해야 한다.
- `newsletter_public_issue_articles`는 기사 content와 `rank`, `section_order`를 제공한다. 이 view만 읽으면 article inner join 때문에 빈 issue가 사라진다.
- `archive.json`은 발행일 순서, 섹션 순서, issue 안 기사 row 순서의 canonical source다. Vercel은 이 순서를 Supabase에서 복원해야 하며 독자적으로 재정렬하지 않는다.
- `section_order=0`은 정상적인 첫 섹션 값이다. `0`을 falsy 값으로 처리해 `999` 같은 fallback으로 바꾸면 Vercel과 GitHub Pages가 같은 기사라도 다른 순서로 보인다.

미러 빌드의 정본 복원은 증분 방식이다(2026-12-18, egress 절감). 봉인된 직전 상태를 기준본으로 두고, 문서 `updated_at`과 태그·GP 링크의 `(id, news_id)` 짝이 달라진 문서만 다시 받는다. 따라서 정본 문서·태그·링크는 `publish_newsletter_sync` RPC나 문서 PATCH로만 고친다. 수동 SQL이나 마이그레이션으로 태그·링크만 고쳤다면 해당 문서의 `updated_at`도 갱신하거나, 한 번은 기준본 없이 전체 복원을 실행한다.

## GP Supabase public read model

FSS GP는 raw workbook, SQLite 분석 결과, 정적 renderer 산출물을 차례로 검증한 뒤
Supabase에서 하나의 published snapshot으로 전환한다.

- `gp_public_snapshots`: reporting period, 기준일, FSS source ID/SHA-256, 핵심 수치, publish status를 저장한다. Snapshot ID는 FSS 원본 SHA와 검증된 모든 public page의 content SHA를 함께 반영하므로, 같은 분기라도 집계 또는 화면 결과가 바뀌면 새 snapshot을 발행한다.
- `gp_public_pages`: 하나의 snapshot에 속한 `market.html`, `gps.html`, source-backed GP의 `gp-<id>.html`, 공개 가능한 People의 `person-<id>.html` artifact와 content SHA-256을 저장한다. E-3 2단계의 펀드 탐색 `funds.html`은 선택 페이지다. `GP_FUND_DIRECTORY`로 빌드했을 때만 들어가고, 스냅샷 지문 순서는 `market.html`·`gps.html`·`funds.html`·`gp-*`·`person-*`이다(발행기 `OPTIONAL_PAGE_PATHS`와 런타임 `gp_last_good.publication_order`가 같다). DB 허용 목록은 `20261211100000_gp_public_fund_directory_page.sql` 적용 뒤에 열린다. 펀드 탐색은 `fund_master`(금감원 분기 공시)만 읽고 약정총액은 마지막 공시 값 그대로, 최신 공시에서 빠진 펀드는 청산으로 단정하지 않는다.
- `publish_gp_public_snapshot(snapshot_id)`: `market.html`과 `gps.html`이 모두 존재할 때만 이전 published snapshot을 retire하고 새 snapshot을 publish한다. GP와 People detail page는 함께 versioned 되어 Vercel의 `/gp-<id>.html`, `/person-<id>.html` 경로에서 읽는다.
- Vercel은 anon key로 published snapshot만 읽고, HTML content SHA-256을 다시 확인한 뒤 응답한다. Supabase 장애 때에는 같은 serverless instance의 마지막 정상 snapshot만 짧게 유지하고, GitHub Pages HTML을 runtime fallback으로 사용하지 않는다.

이 모델은 HTML을 직접 수정하는 저장소가 아니다. GP renderer가 검증된 FSS public
view를 HTML로 만든 뒤, 검증된 artifact를 versioned read model로 발행하는 경로다.

GP detail은 근거 있는 회사 정보와 금감원 펀드 이력을 한 화면에 함께 보여준다. 펀드 행은
`fund_master`의 GP 연결을 기준으로 하며, 최신 운용 중 펀드뿐 아니라 과거에 확인된 펀드도
`최대 총약정액`, 설정일, 마지막 확인 분기와 함께 보존한다.

GP People은 `person_role`의 현재 GP 소속과 공식 출처가 함께 확인된 인물만 profile에 표시한다.
People 입력 CSV의 GP 숫자 ID는 FSS 재수집 때 달라질 수 있는 hint일 뿐이다. 적재 시에는
`current_gp_name` 또는 GP role의 `org_name`을 표준명으로 먼저 해석해 최신 `gp_house.gp_id`를
다시 연결하며, 이름을 찾을 수 없을 때만 입력 ID를 보존한다.
공개 GP profile은 공식 팀 페이지에서 확인된 현재 인물을 `주요 인물`으로 표시한다. 그중 대표,
파트너, 임원급 직함이 확인된 인물은 이름을 `person-<id>.html` 상세로 연결해 현재 역할, 경력,
학력, 공식 출처를 공개한다. 전체 People 탭이나 출처 없는 인물 목록으로는 확장하지 않는다.
FSS rebuild는 People table을 포함하지 않으므로 `Deploy GP FSS market` workflow가 public page build
전에 maintained People CSV를 SQLite에 다시 적재한다.

### GP profile evidence binding

`data/gp_profile_evidence.csv`는 홈페이지, 대표자, 법인명처럼 금감원 원천만으로 채울 수 없는
GP 프로필 필드의 canonical source다. CSV의 `source_gp_id`는 수집 실행마다 달라질 수 있는
ingestion-local 번호이므로 evidence binding key가 아니다. 적용과 재빌드 모두 `standard_gp_name`을
정규화한 `gp_name_norm`으로 정확히 한 GP에 연결한다. 이름이 없거나 중복되면 운영 warning으로 남기고
근거 CSV를 수정한다. 이 품질 경고만으로 금감원 통계 공개를 중단하지 않는다.

- `scripts/apply_gp_profile_evidence.py`는 FSS GP profile master를 만든 뒤 canonical evidence를
  적용하고, 기존 manual evidence를 CSV 기준으로 완전히 동기화한다.
- `scripts/check_gp_profile_evidence_ready.py`는 활성 CSV 행과 DB의 `manual_*` source가 일치하고,
  source-backed profile이 `FSS_NAME_ONLY`로 남지 않았는지를 확인한다. CI에서는 warning으로 기록하고
  다음 evidence 정리 작업에서 수정한다.
- `Deploy GP FSS market`은 `FSS ingest → approved alias merge → market analytics → GP master → evidence apply → GP master
  export → evidence readiness → People CSV import → public snapshot` 순서를 지켜야 한다. raw FSS 재수집만으로 source-backed
profile 필드가 사라지거나 다른 GP에 옮겨가면 안 된다.

## FSS / People canonical Supabase DB

금감원 원천을 해석한 GP·펀드·People 운영 DB의 기준 위치는 Supabase다. SQLite는 기존
분석기와 정적 renderer를 유지하는 동안에만 쓰는 임시 계산 파일이며, 공개 서비스의 영속
원본이 아니다.

- `fss_canonical_snapshots`와 `fss_*` 테이블은 한 FSS 기준일의 원천 문서, 표준 GP/펀드,
  펀드×분기 행, 이벤트, 검증된 GP 명칭 병합 이력을 함께 보관한다. 이전 분기 snapshot은
  삭제하지 않으며 새 분기 또는 같은 원본의 수정된 변환 결과를 새 snapshot으로 추가한다.
- `people_*` 테이블은 현재 People 입력과 출처를 보관한다. People은 FSS snapshot과 별도
  수명주기를 가지며 `people_data_state.fss_snapshot_id`로 어느 FSS 기준 GP에 연결됐는지만
  기록한다.
- 새 금감원 분기 자료가 확인되면 먼저 Excel과 registry를 GitHub versioned source에 추가한다.
  그 뒤 `Deploy GP FSS market`을 실행하며, 이 경로는
  `versioned 원본 검증 → 정규화 → analytics → People 재연결 → canonical Supabase snapshot publish`
  순서다.
- `Publish GP and People from Supabase`는 People CSV, 프로필 evidence, 페이지 UI를 고칠 때
  실행한다. 이 경로에는 `fetch_fss_pef_sources.py`가 없으며, published canonical snapshot을
  새 임시 SQLite 파일에 복원해 기존 계산기와 renderer를 돌린 뒤 People과 GP public read
  model만 갱신한다.
- `gp_public_snapshots`는 위 canonical DB의 공개 HTML read model이다. canonical FSS data와
  public HTML artifact를 혼동하거나, 로컬 `db/private_equity.db` 파일을 Vercel runtime source로
  취급하지 않는다.

이 분리는 "People 수정 때문에 금감원 재수집"과 "개발자 로컬 SQLite가 서비스 기준"이라는
두 운영 오류를 막기 위한 계약이다.

### FSS / People 교체 계약 (2026-09-07 운영 migration 적용)

- FSS 버전에는 source registry, alias rule, 변환된 모든 테이블의 내용을 반영한다. 실행 시각만 달라지면 같은 버전이며, 수정·삭제된 행은 새 버전이 된다.
- 공개하거나 보관으로 전환한 FSS 행은 변경·삭제하지 않는다. 새 버전의 테이블별 건수와 내용 digest가 모두 맞아야 `publish_fss_canonical_snapshot`이 공개 상태를 바꾼다.
- `replace_people_canonical`은 People과 모든 자식 테이블, `people_data_state`, 선택적인 FSS 공개 전환을 하나의 transaction으로 처리한다. 이전 FSS 버전에 기반한 뒤늦은 People 실행은 거부한다. People 단일 요청은 클라이언트에서 8 MB로 제한한다.
- FSS와 People의 DB 발행은 같은 advisory lock을 사용한다. GP의 두 발행 workflow와 migration workflow도 `gp-publish` concurrency를 공유한다.
- 기존 FSS/People schema가 있는 DB에 `20260906100000_gp_canonical_safe_publish.sql`을 적용한 뒤 새 클라이언트를 실행한다. GP 전용 workflow는 이 migration과 `20260907110000_gp_people_safeupdate_predicate.sql` 후속 보정을 적용한다. Supabase의 safeupdate 보호를 유지하기 위해 People 교체 DELETE도 명시적 조건을 사용한다. 과거 GP profile 제약을 전체 재적용하면 이미 있는 People 페이지를 거부할 수 있다.
- 뉴스레터 migration workflow는 GP와 FSS 파일을 모두 제외한다. 오래된 FSS 발행 함수를 뉴스레터 작업에서 덮어쓰면 안 된다.

### FSS 원본 보관

금감원 Excel은 `data/raw/fss_pef/`와 `data/source_registry_fss_pef.csv`에 Git으로
버전 관리한다. 현재 2015Q4~2025Q4 공식 원본은 이 저장소에 보관하며, GitHub Actions의
`Deploy GP FSS market`은 그 versioned 원본만으로 rebuild한다. 이 배포 workflow는 금감원
사이트에 접속하거나 다운로드하지 않는다.

새 분기 자료가 나왔을 때만 원본 수집 명령을 실행해 새 Excel과 registry 행을 추가하고,
raw SHA 검증 후 함께 commit한다. 그 commit을 기준으로 `Deploy GP FSS market`을 실행해
Supabase canonical snapshot과 공개 GP snapshot을 갱신한다. 금감원 게시판 장애는 이미
확보해 둔 분기 데이터의 재발행이나 People/프로필 갱신을 막지 않는다.

## GP ranking audit data pack

외부 배포 또는 투자자 검토용 GP 순위는 공개 Market HTML만으로 근거를 대신하지 않는다.
`scripts/build_gp_ranking_datapack.py`는 FSS readiness를 통과한 SQLite의 `gp_profile`과
정규화 analytics table을 읽는다. Excel은 웹 GP 서비스와 경쟁하는 별도 집계물이 아니라, 그 공개
DB 스냅샷과 원본 가공 이력을 검증하는 데이터팩이다. 생성 파일은 `exports/` 아래의 ignored artifact이며
모바일 전달용 검증 사본만 Vercel asset으로 versioned 한다.

- 최종 순위 명칭은 `YYYY년 말 기준 기관전용 PEF 누적 운용자산 순위 (금감원 공시 총약정액 기준)`이다. FSS 원천은 NAV/AUM이 아니라 펀드별 `총약정액(합계)`을 공시하므로 이 한계를 함께 표시한다.
- `analytics_gp_cumulative_fund_credit`은 `fund_gp_affiliation`의 펀드×업무집행사원 GP 관계별로 펀드의 최대 공시 총약정액을 전액 반영한다. 금감원 이력에 공동 GP가 기재된 펀드는 각 GP에 중복 반영하므로 누적 순위의 합계는 경제적 펀드 전체 총약정액보다 클 수 있다. `analytics_gp_cumulative_multi_gp_detail`은 복수 GP 펀드의 반영 내역을 보존한다.
- `누적 순위` 시트는 웹 GP 서비스가 읽는 `gp_profile` 누적 순위와 동일해야 한다. `펀드별 반영`과 `검증` 시트는 이 스냅샷을 펀드×GP 행 및 총약정액으로 대사한다. `기간별 요약`과 `기간별 GP 순위`는 기간별 대시보드 DB view를 보존한다.
- `원천 목록`, `GP 명칭 정리`, `원본 시트 목록`, 분기별 `Raw YYYYQ#` 시트는 금감원 파일명, URL, SHA-256, 검증된 alias rule, 원본 셀값을 보여준다. 2015Q4·2016Q1 legacy `.xls`는 파일 SHA와 보존 경로를 표시하며 표준 `.xlsx` parser의 행 단위 입력 대상은 아니다.

## 빌드 계약

기본 공개 통합 빌드는 active public services만 포함한다.

```bash
python3 scripts/build_site_bundle.py --services newsletter,lp,gp --date YYYY-MM-DD
```

뉴스레터 단독 발행은 LP/GP 실패와 분리한다.

```bash
python3 scripts/build_newsletter_bundle.py --date YYYY-MM-DD
```

Wiki는 재기획 전까지 루틴에서 제외한다. 필요할 때만 명시적으로 실행한다.

```bash
python3 scripts/build_site_bundle.py --services wiki --date YYYY-MM-DD
```

## 구조 안전장치

구조 정리와 public read model 계약은 코드 검사로 함께 고정한다.

- `scripts/check_architecture_contracts.py`는 LP/GP/Wiki가 newsletter-private module을 직접 import하지 않는지, newsletter workflow가 자기 책임 밖 작업을 하지 않는지, generated output이 source tracking에 들어오지 않는지 확인한다.
- `services/newsletter/src/newsletter_public_status.py`는 GitHub Pages mirror, Supabase sync, Vercel health, watchdog freshness 판단을 한 구현으로 묶는다.
- `scripts/check_public_frontend.py`는 공개 화면의 내부 용어 유출과 LP/GP table-like directory 구조를 확인한다.
- `services/gp/src/sync_gp_public_read_model.py`는 verified GP artifact를 Supabase snapshot으로 발행한다. 두 GP 페이지와 source hash가 모두 맞지 않으면 Vercel에 새 데이터를 공개하지 않는다.
- `services/gp/src/hydrate_gp_news_context.py`는 공개 `archive.json`만 읽어 임시 GP build DB의 관련 뉴스 컨텍스트를 채운다. GP 표준명·별칭의 high-confidence match만 연결하고, 더 긴 별칭과 겹치는 짧은 별칭은 제외한다. 뉴스레터 운영 DB나 public read model을 수정하지 않으며, 공개 아카이브 접근 장애는 GP 통계·People 발행을 막지 않는다.
- LP builder는 정상 monitor input이 있을 때만 lifecycle-merged public row에서 `lp-notices.json`을 만든다. 이 export에는 공고·LP·상태·전략·선정 GP·원문 URL만 남기며 candidate, confidence, raw excerpt 같은 내부 필드는 넣지 않는다. monitor input이 없는 build는 기존 public context를 빈 JSON으로 덮어쓰지 않는다. `services/gp/src/hydrate_gp_lp_context.py`는 이 export의 명시적 선정 GP만 정확한 GP 별칭으로 연결하며, export가 아직 없거나 접근할 수 없어도 GP 통계·People 발행은 계속한다.
- LP 수집 SQLite는 LP 단독 build DB다. `lp_notice_gp_link.source_gp_id`와 `lp_notice_news_link.news_id`는 선택적 참조값일 뿐 GP/뉴스 테이블을 외래키로 요구하지 않는다. 따라서 LP 수집·정리·공개 export가 다른 서비스의 내부 SQLite 테이블 유무에 따라 실패해서는 안 된다.
- LP collector의 `--limit-per-source`는 모든 활성 공식 소스에 동일하게 적용된다. 한 소스가 진단·정기 수집의 요청 한도를 무시하고 대량 backfill을 강제해서는 안 된다.
- 공식 HTML listing의 전송 중단·타임아웃 계열 오류는 짧은 bounded retry 후에만 source fetch failure로 기록한다. 실패한 source는 candidate로도 자동 공개하지 않는다.
- 공식 사이트에서 자동 발견한 row라도 `monitor_status=candidate`이면 내부 검수 대상이다. candidate는 LP HTML, public JSON, GP profile signal 어디에도 노출하지 않고 `validated` 이후에만 공개한다.
- `scripts/check_gp_profile_evidence_ready.py`는 GP profile evidence가 현재 FSS rebuilt DB와 표준명 기준으로 일치하는지 검사한다. 프로필/alias 품질 문제는 warning과 정리 backlog로 남기며, 통계 snapshot 발행 자체를 막지 않는다.
- LP Notice는 계속 `사업 1개 = 공개 카드 1개`를 기준으로 삼고, 후보 source와 stale deadline은 public view/export 단계에서 제거한다.


## 2026-09-10 LP 기본 명단 우선 원칙

사용자 결정으로 공고 복원에 앞서 법적 유형별 LP 명단을 정리한다. 이전의 공고이력 0건 제외 및
OCIO 기본명단 제외 규칙은 새 기본 명단에 적용하지 않는다. 운영 공개 화면 설정은 별도 전환 전까지 유지한다.
참여 자격·실제 출자활동·기금관리/운용 역할·공개 상태를 분리한다. 기관과 자금은 별개 주체로 관리하며,
공고 운영기관을 실제 출자자로 자동 치환하지 않는다. 검토본과 현재 운영 입력을 혼동하지 않는다.
상세 기준은 `docs/history/notes/lp_directory_basis_2026-09-10.md`, 검토 데이터는 `data/lp_directory_review.json`이다.


## 한국성장금융 출자사업 자동 수집 (2026-09-28)

한국성장금융 수집은 `collect-kgrowth-programs.yml`에서 공식 게시판과 검토된 밸류업 3차의 단계별 공고를 확인한다. 원문과 실행 보고서는 Supabase `lp_program_private`에 저장하고, 검증된 사업 데이터와 렌더링 페이지는 하나의 트랜잭션으로 발행한다. Vercel `/samples/lp/`는 `lp_program_page`를 통해 공개 HTML을 읽으므로 수집 결과 반영에 앱 재배포가 필요하지 않다.

현재 자동 반영 대상은 밸류업 3차 한 사업이다. 신규 공고와 기존 원문·첨부 변경은 검토 대상으로 보존한다. 다른 네 사업은 기존 샘플 자료이며 자동 수집 대상으로 간주하지 않는다. 수집 실패 시 기존 발행본을 유지하고, 공개 DB 조회 실패 시 오래된 배포 파일로 대체하지 않는다. 상세 운영 범위는 `services/lp/docs/kgrowth_automation.md`를 따른다.


## 독립 웹서비스 읽기 계약

뉴스레터 앱은 newsletter_issues/newsletter_public_issue_articles와 자기 아카이브 fallback만 읽는다. LP 앱은 lp_program_page RPC와 자기 캐시만 읽는다. GP 앱은 gp_public_snapshots/gp_public_pages의 지문 검증된 공개본과 자기 캐시만 읽는다. 한 서비스의 조회·캐시·앱 상태 검사가 다른 서비스의 필수 데이터 의존성이 되면 안 된다. LP 공고 및 GP snapshot 원자료/식별자는 이번 앱 분리에서 변경하거나 재발행하지 않는다.

앱 배포별 SUPABASE_URL/public read key는 각각 설정할 수 있다. 현재 물리 Supabase 프로젝트/서버 공유는 잔존 공통 인프라 위험이며 앱 코드·배포 독립과 구분한다. 공통 자산은 각 앱 내부에 버전별로 패키징하고 원격 서비스에서 가져오지 않는다. GP의 기존 버전 관리된 XLSX는 services/gp/web/downloads/ 소유로 이동하며 뉴스레터 빌드/실행을 요구하지 않는다.


독립 앱 운영 주소: Newsletter kpef-newsletter.vercel.app, LP kpef-lp.vercel.app, GP kpef-gp.vercel.app. LP 수집 workflow는 새 LP 주소의 공개 실행을 검사하고 GP 발행 workflow도 새 GP 주소의 snapshot을 검사한다. 뉴스레터 옛 /samples/lp/ 및 GP 경로는 자료를 읽지 않고307 이동한다. DB 발행이 앱 배포를 요구하지 않는 계약은 유지한다. 이전 문서의 뉴스레터 /samples/lp/ 운영주소 설명은 이 전환 기록을 우선한다.


## LP 기본 공고와 모집조건의 분리

`lp_notice_publication.py`는 검증·보존된 기관 및 협회 공고에서 기본 공개 사업과 후속 일정을 만든다. `basic_publication`은 금액·주목적·GP가 비어 있어도 공식 PE 모집을 검증해 공개한 자료다. 빈 항목을 추정하거나 공개 화면에 검토 문구로 채우지 않는다. 기존 조건 추출기는 계속 항목별 근거를 검증하며, 기본 공고가 나중에 조건을 얻어도 기존 ID/URL을 유지한다.

기관 원문으로 재게시 중복을 줄이고, 게시물 공고번호·평가 단계 숫자를 펀드 차수로 사용하지 않는다. 혼합 PE/VC 총액을 PE 금액으로 사용하지 않는다. 변경·취소는 원문 이력을 보존하고 오래된 금액·마감·예정 일정을 비운다. 전후 비교표 등 새 마감을 확정할 수 없는 경우 공고와 변경 사실만 공개한다. `basic_publication_holds`는 내부 보류 근거이며 공개 사실이 아니다. DB 저장·페이지 발행은 기존 단일 트랜잭션과 이전 사업 보존 계약을 유지한다.


## 기관 공식 게시판 독립 수집 — 2026-10-20

`data/lp_institution_board_channels.json`은 지방행정공제회·경찰공제회·사학연금·신협중앙회의 게시판과 검색·페이지 범위를 설정한다. 협회에서 특정 공고가 발견되어야 동작하는 역탐색과 별도로, `collect_lp_institution_boards.py`가 목록에서 관측한 공고를 직접 수집한다. 개별 공고 ID를 등록하지 않는다. 초기 범위는 실행 연도 포함 최근 4개 연도, 설정된 검색·페이지, 기관별 상세 최대 30건이다. 과거 전수 확보를 뜻하지 않는다.

`institution_notices`는 목록 HTML·상세 HTML·본문 지문과 실제 첨부 바이트/지문/판독문을 보존한다. 발행기가 설정된 목록·상세를 다시 파싱하고 첨부를 재판독해 출처를 대조한다. 제출 양식은 범위·출자조건의 근거로 사용하지 않는다. 이전 자료는 목록에서 사라지거나 접속이 실패해도 삭제하지 않는다. 새 본문과 이전 첨부를 근거 없이 섞지 않는다.

공식 모집 근거가 확인된 건만 기본 공개 경로에 전달한다. PE/VC와 블라인드/공동투자 금액은 명시된 배정을 대조해 분리하며, 펀드별 한도를 총 출자액으로 사용하지 않는다. 마감과 직접 제출 시각이 충돌하면 검증된 날짜만 공개하고 이유는 내부 보류에 남긴다. GP 명단은 생성하지 않는다. 원문/목록 실패와 누락 artifact는 기존 자료 보존 후 실패 신호를 유지한다.


### LP 추가 기관 출처 계약 — 2026-10-20

기관 목록 receipt는 HTML뿐 아니라 KDB 공식 JSON 검색 응답도 보존한다. 기존 listing.html 필드는 원문 문자열이며 기관 어댑터가 해당 형식을 독립적으로 재생한다. URL·문자열hash·관측 상세ID·제목/공고일·본문·첨부 실제바이트와 재추출 텍스트의 기존 검증을 유지한다. 준비된 금액이나 scope 필드를 신뢰하지 않는다. KFCC PE/VC 표의 구획과 병합 셀을 보존하고 잘못 인쇄된 VC표 PE셀은 PE금액 근거가 되지 않는다. 출자 범위는 per_fund_min/max 실제값이며 확정 단일 배정액이나 단순 상한으로 변환하지 않는다.

기관별 최근연도/상세 한도는 설정과 coverage에 남긴다. KDB는 올해/50건 한도, 다른 신규 기관은 최근4개연도이며 현재 수집 한도를 전수복원으로 표현하지 않는다. blocked_collector_ids는 관측된 운영 차단 상태다. operating_collector_ids와 중복될 수 없고 수집 예약이나 실패 보고를 끄는 설정이 아니다.


## LP 발견 대조와 공식 자료 전송 계약 — 2026-10-21

`audit_lp_discovery_coverage.py`는 외부 감지 목록에서 기관·제목·링크·감지 시각만 받는다. 응답의 금액·마감·결과·본문은 승인 데이터로 사용하지 않는다. `observed_at`은 우리 수신 시각이고 `detected_at`은 외부 감지 시각이며 원문 게시일로 바꾸지 않는다. `publish_lp_programs.py --export-source-index`는 보관된 문서의 기관·제목·source_url만 읽기 전용으로 추출한다. 공개 사업, 보존 문서, 이번 공식 수집을 함께 비교하되 baseline과 문서 목록을 외부 API에 전송하지 않는다.

외부 링크가 이미 보존된 공식 문서와 일치하면 이미 수집된 자료로 구분한다. 외부 자체 PDF 주소는 원문 링크로 승격하지 않으며 확인 후보에 남긴다. 미확인 기관, VC 명시, 범위 외, 공식 원문 확인 필요 상태는 검사용 보고서에만 남긴다. 대조 실패는 보고하되 별개의 정상 공식 자료 발행을 막지 않는다. 보고서가 사업 승인이나 DB 변경을 수행하지 않는다.

새마을금고 지역 전송기는 허용된 공식 HTTPS 게시판·첨부의 바이트만 전달한다. 공식 주소가 `source_url`이며 worker 주소를 원문으로 기록하지 않는다. 수신 크기·서울 지역 응답·SHA256을 확인한 뒤 동일한 기존 본문/첨부 파서와 출처 검증을 적용한다. 수집기는 성공한 지역 요청 수를 `regional_fetch_count`에 기록한다. 전송기는 DB 접근 권한과 공고 공개 권한이 없다.


## 신협 DNS 대체 전송 — 2026-10-21

`lp_cu_transport.py`는 신협의 typed DNS 오류가 발생한 경우에만 기존 두 번째 시도로 호출된다. 공식 HTTPS 호스트와 관측 가능한 목록·상세·첨부 경로만 허용하며 기본 TLS, 원래 hostname/SNI, 12MiB, 20초 전송/25초 프로세스 제한을 유지한다. 고정 IP·curl 설정 파일·리다이렉트·제3자 프록시·추가 재시도는 사용하지 않는다. 공식 수신 바이트를 기존 파서와 `validate_notice`로 다시 검증하고 URL/본문/첨부 근거 계약은 바꾸지 않는다.

기관 수집 `coverage.native_ipv4_fetch_count`는 이 경로로 성공한 수신 횟수다. 실패하면 보류와 기존 자료 보존으로 처리하며 성공 수를 올리지 않는다. 수동 진단의 `verify_cu_recovery`는 주입된 DNS 오류와 실제 공식 자료를 사용하는 DB 미변경 검증이다. 이 결과를 오류를 주입하지 않은 운영 수집이나 실제 예약 성공으로 세지 않는다.

공통 `lp_ipv4_transport.py`는 새 HTTPS 연결의 DNS 주소군만 AF_INET으로 지정한다. 원래 호스트/SNI/TLS context를 유지하며 Session의 두 opener는 같은 CookieJar와 OfficialRedirect 허용 호스트 정책을 사용한다. 신협 native 경로 이외의 직접 기관은 typed DNS 오류 후 기존 두 번째 직접 시도에서만 선택한다. 12MiB·20초 제한과 본문/첨부 재검증은 기존 Session이 수행한다. `coverage.dns_ipv4_fetch_count`는 성공 수신 횟수다. macOS의 기존 실제 DNS 오류와 Ubuntu의 산업은행 TLS EOF를 기록하고 실행 환경을 무조건 전환하지 않는다. 이 공통 전송기의 존재가 과거 장애 원인 규명이나 예약 정상화 완료를 뜻하지 않는다.

## LP 공식 목록 대조의 데이터 경계 — 2026-10-22

`audit_lp_official_inventory.py`는 최근365일 공식 게시판의 관측 문서를 운영 보관 문서 및 공개 원문 링크와 비교한다. 문서 키는 검증된 기관/공식 게시판/공고 식별자이며 페이지·검색 표시 파라미터는 식별자에 포함하지 않는다. 다른 게시판을 같은 공고번호로 합치지 않는다.

대조 결과는 공개 연결/보관 중 미공개/보관에 없는 후보를 나눈다. PE/VC 및 모집·후속 단계는 제목 기준 후보 분류이며 공개 승인 근거를 대신하지 않는다. 전체 시장 모수와 수집률은 미확인으로 유지한다. 미연결·접속실패·조회 한도로 측정하지 못한 기관은 수치0을 기록하지 않는다. 읽기 전용 작업의 목록 응답은7일 보관하는 Actions artifact에만 남기고 원문 HTML·DB 덤프·산출물을 소스 커밋에 넣지 않는다.

수집 설정의 표시 개수 변경이 과거 정상 수집 근거를 무효로 만들면 안 된다. 사학10개 보기 전환에서는 이전100개 보기의 동일 기관·게시판·제목 검색어·페이지 기록을 검증용으로 유지하며, 신규 발견은 현재10개 경로로만 실행한다. 검색어·호스트·페이지·목록/본문/첨부 해시 검증은 완화하지 않는다. 실제 과거/신규 기록을 함께 검증해 중복이나 잘못된 오류 표시가 없는지 확인한다.

## LP 실행 보고서 보관 계약 — 2026-10-28

LP 실행 이력의 행·식별자·문서 근거·공개 상태는 유지한다. 최신 실행3개와 현재 `program_state.run_id`의 보고서는 DB에 전체 내용으로 남긴다. 그 외 큰 보고서는 private Storage `lp-collection-reports`로 옮기고 `collection_runs.report`에 검증된 위치·버전·원문 및 압축 해시·길이를 기록한다. 일반 문자열은256KiB부터, `attachment_bytes`의 PDF/OLE/ZIP base64 문자열은8KiB부터 내용 해시로 중복 보관을 줄이며 JSON의0/false/null/문자열과 위치를 복원한다.

업로드·전체 다운로드 복원·원본 SHA256/길이 일치·공개키 접근 차단을 확인하기 전 DB 원문을 치환하지 않는다. HTTP 작업은 DB 연결 밖에서 수행하고, 발행 잠금 후 최신/현재 보호와 행 버전을 재검사한다. 버킷은 비공개이며 `storage.objects`의 해당 버킷 전용 restrictive 정책으로 anon/authenticated를 차단한다. 다른 버킷 정책은 변경하지 않는다. 보관용 운영 키는 collection workflow에만 두고 런타임 패키지·공개 산출물에 넣지 않는다.

최초 공간 회수는 모든 보관본을 검증한 뒤 LP 이력 테이블만 제한시간/잠금/256MiB 살아 있는 자료 한도 안에서 재작성한다. main의 신뢰한 정기 수집/복구 완료 이벤트 뒤 별도 유지보수 작업에서 최대5개 보관과 일반 VACUUM만 수행한다. PR/fork 완료 이벤트는 제외하며 수집25분 제한을 보관 작업이 소모하지 않는다. 복원·실제 적용 근거는 [운영 절차](lp_report_storage_operations.md)와 [현황](lp_collection_status.md)을 따른다.

자동 보관은 자체 대기열을 사용해 예약 수집의 pending 실행을 취소하지 않는다. 수동 점검/공간 회수는 기존LP 대기열을 유지한다. 치환 잠금과 행 버전 보호는 공통이며, 평상시 VACUUM은 발행 advisory 잠금을 잡지 않고 TRUNCATE FALSE로 실행한다. 쿼리 제한은180초·경합 잠금 대기는5초다. 수동 FULL 회수만180초를 허용한다.

## LP 누적 상태 압축 계약 — 2026-10-30

`program_state.data`의 `accepted_notices`, `tracked_notices`, `priority_notices`, `supporting_notices`, `shared_notices`, `institution_notices`는 현재 회차 보고서에 없는 과거 증거도 누적 보존한다. `collection_runs.report`가 있다는 이유로 제거하지 않는다. `lp_state_storage`는 이6항목만 손실 없이 gzip/base64로 묶고 버전·길이·원문/압축 SHA256을 검증한다. `baseline()`은 기존 plain 상태와 압축 상태를 모두 복원한다.

`programs`, `review_outcomes`와 나머지 SQL 소비 필드는 plain으로 유지한다. 전체 준비 자료/수집 보고서는 메모리와 `collection_runs`에 그대로 두고 SQL 상태 파라미터만 압축한다. 쓰기 직전에 복원본과 준비 자료를 대조하며 손상·버전 불명·키 중첩·용량 초과는 쓰기 전에 실패한다. 압축 writer를 되돌려도 decoder는 유지하거나 먼저 검증된 legacy 형태로 복원해야 한다.

문서는 생산 함수가 만드는 단일 `jsonb_to_recordset` SQL/JSON 파라미터로25행·UTF8 1MiB 기준 전송한다. 한 문서가 크면 자르지 않고 단독 전송한다. 새 버전·중복 제거·0/false/null·원문을 보존하며 내부 commit/부분 재시도는 없다. 이후 오류는 호출자의 수집 보고서·문서·공개 상태 전체를 rollback한다. 실제 PostgreSQL 검사에서 이를 검증한다.

## LP 전체 실행 보고서 전송 계약 — 2026-10-30

`collection_runs.report`는 2026-11-12부터 새 발행에서 비공개 Storage 보관 위치 기록으로 저장한다(보관 실패 시 기존 전체 JSONB). 상세는 [보관 운영](lp_report_storage_operations.md)을 따른다. 이전 계약: 큰 클라이언트 bind 하나 대신 compact UTF8 JSON을1MiB 이하 텍스트 조각으로 보내고, 같은 트랜잭션의 `pg_temp.lp_collection_report_parts`에서 `seq`순으로 합쳐 JSONB로 저장한다. UTF8 코드포인트 경계를 끊지 않는다. 임시 테이블은 `ON COMMIT DROP`이고 오류 rollback 때도 제거된다. 문서/페이지/공개 실행을 별도로 commit하지 않으며 이후 오류는 보고서까지 함께 원복한다. JSON 유효성·직렬화는 쓰기 연결을 열기 전에 확인한다. 비공개 report의 형식·권한·보관/복원 계약과 발행 잠금/검토 버전 검사는 유지한다.

### LP 원문 보조 채널 계약 — 2026-11-16 (작성: Codex)

- 같은 기금의 자체 게시판과 OCIO·주간운용사 게시판은 `institution_id`를 공유하고 `channel_id`로 수집 경로를 구분한다. 위탁 기금 이름을 명시한 공고만 연결하며 OCIO 자체 출자로 만들지 않는다. 출처 우선순위는 AGENTS.md의 2026-11-15 결정을 따른다.
- 새 보조 채널은 비활성 설정으로 준비하고 요청 파일 push의 읽기 전용 실행기 확인에서 원문·단계·PE 명단·보류를 확인한 다음 정기 수집에 켠다. source ID, 요청 URL, 목록·상세 원문과 해시를 보존한다. 기간·커서 검증 실패를 빈 목록 성공으로 바꾸지 않는다.
- 기관별 매일 수집 여부는 활성 채널의 합으로 정한다. 보조 채널의 비활성 설정이 기존 자체 채널을 덮어쓰지 않는다. 본문·첨부·목록 관측은 활성 채널들을 합산하고, 하나라도 관측되지 않으면 기관 전체 정상으로 보고하지 않는다.

### LP 역사 범위·결과 통계 입력 — 2026-11-14 사용자 결정

- 기본 기간은 2020-01-01~현재다. 공고 게시연도와 모집사업 연도/차수, 선정 발표연도는 별도 축이며 모집·결과 문서를 여러 사업으로 중복 합산하지 않는다. 공동운용 팀과 구성 운용사 수 역시 구분한다.
- 입력 보고서의 원문 기록 수, Supabase 전체 보관 문서, 범위 검증된 PE 사업/선정 건수를 구분한다. `lp_document_index_v1`의 `database_index_complete`는 LP보관문서 테이블의 제한된 읽기조회 완료 여부이며 원문/역사 검증 완료가 아니다. 본문은 전송하지 않고 존재 여부와 기존DB내용지문을 읽으며 원문SHA가 없으면 null로 유지한다. `build_lp_history_coverage.py`의 초기 집계는 입력 artifact 일부이며 기관×연도 완전성은 미검증이다. 날짜충돌·미제공·0건을 혼동하지 않는다.
- 공식 선정 GP는 원문 이름·선정 단계·사업/트랙·결과 공고URL을 근거로 저장/표시한다. GP 프로필과의 동일성 연결 전에도 이름을 제공할 수 있어야 한다. 다른 회차/VC 트랙의 명단을 가져오지 않는다.
- 결과 원문/명단이 없는 `selected_gps=[]`는 선정0개사가 아니라 미확인이다. 기관/GP별 통계에서 이를0으로 채워 집계하지 않는다.
- 선정 발표를 약정/납입 실적으로 표시하지 않는다. 사업 총액/PEVC 공통금액을 선정사 수로 나눠 배정액을 만들지 않는다. 기관/연도 통계 공개는 원문 경계·조건·사업/단계 검증 뒤 수행한다.

## LP 우선협상 명단·지난 예정 일정 표시 계약 — 2026-11-07

- SQL 테이블/기존 키 구조는 유지한다. 프로그램 JSON의 선택 필드 `preferred_gps: list[str]`와 `manager_list_sources.preferred_gps: 공식 URL`, 기존 `gp_tracks`의 리그를 사용한다. 이름은 해당 프로그램의 `우선협상대상자` 이벤트 원문에서만 재생 검증해 넣으며 서류심사 `shortlisted_gps`나 최종선정 `selected_gps`로 대신 기록하지 않는다.
- 모집/후속의 공식 주소·ID·본문 지문·기관/사업/연도·날짜 순서·리그별 유일한 명단·최종 선정 전 문구를 코드로 검증한다. 미판독 첨부·다른 차수/해외/VC/공동투자·모순/정정/중복 명단은 이 단순 본문 경로에서 승인하지 않는다. 공고 ID/GP 이름 예외 목록을 만들지 않는다.
- 기존 최종 GP 정보와 우선협상 명단/원문은 발행 보존 검사 대상이다. 원래 모집 계획 금액을 우선협상/선정 GP별 실제 배정 또는 납입액으로 나누어 만들지 않는다. 우선협상 이름은 GP 프로필 식별자 없이도 단계별 명단으로 표시할 수 있다.
- `planned_until`은 화면에서 예정 기간의 경과를 판별하기 위한 보수적 경계다. 월 초/중/말처럼 일자가 불명확하면 전체 해당 월이 지난 뒤만 경과로 표시하고 원문 기간 표현을 유지한다. 이 계산 경계를 실제 행사일·선정일로 저장하거나 표시하지 않는다. 상대/불명확/연도 없는 기간에는 경계를 만들지 않는다.
- 지난 계획은 실제 완료로 승격하지 않는다. 확정된 선정 이후의 기존 계획은 공고상 예정 이력으로 남기고, 결과를 못 찾았다는 이유만으로 공식 미공개라고 단정하지 않는다. 날짜가 바뀌면 브라우저 표시도 자동 갱신하지만 원문·사업 상태·명단을 변경하지 않는다.


## LP 발행기관·원기관 키·협회 보조키의 구분 — 2026-11-09

- 문서의 institution_id는 발행기관 표시이며 URL 호스트가 그 기관이라는 보증이 아니다. 농협으로 표시된 공식 KOFIA 재게시도 있을 수 있다. 원기관 목록 대조는 실제 원기관 호스트/경로/게시판 키로만 하고, 검증된 협회 재게시 키는 보조로 분리한다. 협회 키를 원기관 키로 바꾸거나 원기관 DB키0을 공식본문 미확보/공고부재로 단정하지 않는다. 저장 검증 artifact의 본문/첨부 근거도 URL·지문 재생으로 재사용한다.
- 수동 목록 합병의 requests_kind=saved_listing_replay는 신규 공식HTTP 횟수가 아니다. 원래 실패/요청집계와 다른기관의 원래관측을 보존하고 새롭게 대조한 기관·DB조회시점을 명시한다. 수동합병 성공을 원래예약 성공/최신전기관DB재측정/시장수집률로 바꾸지 않는다. 제목후보 집계와 보관 본문 근거의 범위판정은 별도로 기록한다.
