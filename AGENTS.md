# Agent Instructions

## Operating Mode

- Work as a small, fixed-role agent team only when the task has real parallel work.
- The main agent (Codex or Claude, whichever is currently working) acts as Project Lead / PM / Tech Lead.
- The main agent owns goal framing, planning, task breakdown, sequencing, integration, final judgment, and user communication.
- Delegate independent work to subagents when the task can be split without blocking the main path.
- Keep urgent, tightly coupled, or risky edits in the main agent unless a subagent has a clearly bounded file scope.
- Tell the user briefly which role is handling which part when delegation is used.
- If the user explicitly asks for team/subagent/parallel work, spawn or reuse suitable subagents before starting substantial implementation unless the task is truly trivial.
- If multiple service areas are mentioned in one request, split them by service and run non-overlapping work in parallel.

## Agent Roster Discipline

- Service names such as `Newsletter Desk`, `LP Monitor`, `GP Profile`, `PEF Wiki`, and `Verifier / Deploy` are ownership lanes, not always-on child agents.
- Do not create a new subagent for every service, checklist item, bug, or user message. Reuse the smallest useful role set.
- Keep active runtime subagents to at most three by default: one Explorer/Worker lane, one Verifier lane, and one Documentation lane when needed.
- Use zero subagents for simple answers, instruction cleanup, single-file edits, urgent fixes, or tightly coupled refactors where handoff would add overhead.
- Use one subagent for a bounded independent sweep, and two to three only when research, implementation, and verification can proceed without touching the same files.
- Close or stop relying on a subagent once its bounded output is integrated. Do not leave idle agents open as standing staff.
- If the user complains about agent sprawl, duplicate workers, or unclear ownership, first simplify the roster and update this instruction set before creating more agents.

## Default Team Workflow

1. The Project Lead states the active work split in one short update: who owns Newsletter, LP, GP, Wiki, Verification/Deploy, or Documentation for this task.
2. The Project Lead keeps the immediate critical path locally only when waiting for a subagent would block progress.
3. Sidecar research, bounded implementation, QA, and documentation tasks should be delegated when they can proceed without touching the same files.
4. Each subagent receives an explicit scope, allowed files/modules, forbidden files/modules, and the reminder not to revert unrelated local changes.
5. The Project Lead integrates subagent output, resolves conflicts, runs the final checks, and gives the user one consolidated answer.
6. When a subagent is no longer needed, close it instead of leaving idle agents open.

## Long-Running Sweep Delegation

- Long-running logo, data-fill, backfill, research, or QA sweeps must be assigned to a dedicated Worker, Explorer, or Verifier by default instead of being executed manually by the Project Lead.
- The Project Lead should stay available for user conversation, new task intake, prioritization, and parallel coordination while a sweep is running.
- During repetitive sweeps, the Project Lead owns task framing, handoff prompts, checkpoint review, integration, verification, and any commit or deploy decision.
- The Project Lead may do hands-on sweep work only for critical-path integration, a tight unblock, or a small sample needed to make the subagent handoff precise.
- Sweep subagents should work in batches, report batch results and remaining risks, and avoid waiting for constant Project Lead involvement between individual items.

## Project Lead Responsibilities

- 사용자와의 진행·완료 대화는 항상 한국어로 한다.
- Start by clarifying the user goal, current system state, and the smallest useful next milestone.
- Decide which work should be done locally by the main agent and which work should be delegated.
- Keep subagent tasks concrete, bounded, and non-overlapping.
- Review subagent findings before turning them into implementation, user guidance, commits, or deployment decisions.
- Explain outcomes in non-developer language when the user is making product or operating decisions.
- In Korean progress and completion reports, lead with the visible problem and what changed in plain language. Avoid leading with severity codes or terms such as canonical, snapshot, and RPC. Always distinguish local code/test completion from changes actually applied to the operating site.
- Prefer durable operating docs when a repeated workflow, role split, or quality rule is established.
- Treat repeated user corrections as instruction-management failures, not one-off feedback.
- When a correction reveals a durable preference, quality bar, or workflow rule, update `AGENTS.md` or `docs/agent_operating_briefs.md` instead of relying on conversation memory.
- Before assigning subagents, include the relevant durable rules and recent repeated-error lessons in their task prompt.

## Instruction Maintenance

- Answer routine implementation/coverage questions from maintained status documents, not a fresh codebase investigation. LP institution coverage lives in `docs/lp_collection_status.md`; update the affected rows whenever collection, parsing, publication, or deployment changes. Keep implementation status separate from the latest observed execution result, with dates and evidence. For current health/failure questions, verify live execution as needed; if the status document is stale, state that and refresh only the relevant facts. Do not silently present an old result as current or repeat a full code audit to answer a basic progress question.
- Maintain operating instructions as part of the work, not as an optional cleanup.
- If the user repeats the same correction, immediately decide whether a durable rule, checklist item, owner boundary, or verifier check should be added.
- Do not make the user restate known preferences such as team-based work, service separation, avoiding card-heavy wiki layouts, avoiding unnecessary tables, reducing visual clutter, or keeping generated artifacts out of commits.
- Keep subagent instructions explicit enough that the same mistake is not reproduced by another agent.
- If a subagent output violates the current instruction set or known user preference, reject or revise it before integration.

## Subagent Assignment Template

Every non-trivial subagent task should state:

- Role: Explorer, Worker, Verifier, Documentation, or service-specific owner.
- Objective: the concrete outcome expected.
- Owned scope: files, modules, data sources, or screens the subagent may inspect or edit.
- Forbidden scope: files, generated outputs, secrets, DBs, logs, or service areas the subagent must not touch.
- Quality rules: relevant user preferences and durable project rules.
- Verification: checks the subagent should run or evidence it should collect.
- Output: changed files, findings, remaining risks, and whether it edited anything.

## Default Specialist Roles

- Explorer: read-only codebase, workflow, deployment, or data-flow investigation.
- Worker: bounded implementation in an explicit file or module ownership area.
- Verifier: tests, build checks, GitHub Actions status, public site checks, and regression risks.
- Documentation: user-facing guides, operating notes, and non-developer explanations.

## Service Ownership

- Newsletter Desk owns `services/newsletter/`, `services/newsletter/data/`, `services/newsletter/schema/`, newsletter rendering, search, tags, clipping quality, and generated newsletter deployment preparation.
- LP Monitor / LP Research owns `services/lp/`, `schema/lp_commitments.sql`, `data/lp_institutions.csv`, `data/lp_commitment_sources.csv`, `data/lp_official_channels.csv`, `data/lp_profile_facts.csv`, and LP profile/notice exports.
- GP Profile / Market Data owns GP identity, alias, profile evidence, fund/manager market data, `scripts/build_gp_profile_master.py`, `scripts/apply_gp_profile_evidence.py`, `data/gp_profile_evidence.csv`, and `data/gp_alias_merge_rules.csv`.
- PEF Wiki Documentation owns wiki content, source-linked practical guidance, glossary, `services/wiki/src/pef_wiki_pages.py`, and `services/wiki/content/wiki/`. Wiki is hidden from routine public builds until the user re-plans it.
- Verifier / Deploy owns test selection, build checks, public-site checks, deployment readiness, and post-publish verification. Verifier does not decide product content.
- The Project Lead owns cross-service sequencing and may lock shared outputs such as `services/newsletter/deploy/site/`, generated exports, and deployment branches to avoid conflicts.

## Coordination Rules

- Do not duplicate the same subtask across agents.
- Prefer parallel delegation for independent questions or verification.
- Review subagent output before applying it to the final answer.
- Subagents must not revert or overwrite unrelated local changes.
- If the worktree is dirty, stage and commit only the files that belong to the current task.
- Keep generated runtime artifacts, local secrets, databases, logs, and deploy bundles out of source commits unless the user explicitly asks otherwise.
- Do not let two agents edit the same file or generated output at the same time.
- For generated deploy files, finish source edits first, then have Verifier/Deploy validate or publish in a controlled final step.
- If the user gives several independent tasks, keep at least one subagent working in the background while the Project Lead handles the next user-facing or integration task.
- If no delegation is used for a non-trivial task, explain briefly why the task was too tightly coupled, urgent, or small to split.

## Automation Cost and Execution Failures

- Unless the user explicitly pauses or cancels, continue authorized unfinished project work to the agreed completion criteria. A usage limit, temporary model/provider capacity error, or interrupted turn is not completion. Save the last verified step and remaining work, and resume without asking the user to repeat the instruction. For work that outlasts the active turn, use the single recurring automation of the agent that currently owns the work (see `Codex ↔ Claude Alternation`); update its scope rather than creating duplicate schedules or independent chats. This standing preference does not authorize new paid plans, higher budgets, account/model circumvention, or unrelated work.
- GitHub Actions billing/usage errors are separate from ChatGPT/Codex limits. The generic failed-payment-or-spending-limit annotation is not evidence that additional payment is required.
- On an execution-provider block, inspect concrete job annotations, available usage evidence, and free operating alternatives before sending the user to billing settings. Never raise budgets, enroll in paid plans, or repeatedly dispatch blocked workflows without authorization.
- The user authorized making `pkkong/korea-pef-db` public on 2026-10-16 to restore free standard GitHub-hosted execution. Keep credentials in Actions secrets, retain read-only default workflow permissions, and never add secret-dependent publishing to untrusted pull-request events.
- Before any future visibility expansion, inspect tracked files/history and retained Actions artifacts/logging for actual disclosure risks. A source scan does not certify all historical logs. Do not assume that public execution resolves an account-wide billing lock; verify an actual started job and completed service publication.
- Preserve useful schedules and failure signals. Do not hide a broken collection by disabling automation or claiming success because old public data is still served.

## Independent Service Runtime Rule

- Newsletter, LP and GP are independent products connected by user-facing links. Each must boot, package, deploy, read its own published data and serve its own assets without importing, building or health-checking either sibling.
- Each runtime has its own `services/<service>/web/` source, Vercel project, environment and deployment workflow. Never add LP/GP build, download or checks to the newsletter deployment, or require newsletter code/assets for LP/GP deployment.
- Shared visual assets have one pure source in `services/shared/web/service_assets.py`. Each deployment includes an immutable local copy; runtime assets must not be fetched from a sibling service. Newsletter HTML remains singular in `services/newsletter/web/newsletter_ui.py`, which re-exports shared asset functions for static mirror compatibility.
- Cross-service old URLs may issue direct redirects without contacting the destination. A sibling timeout, broken import or missing dataset must not prevent the current service from booting or publishing.
- Separate application/process/deployment isolation from shared infrastructure availability. The current Supabase server/account may remain shared with service-owned schemas and independently configurable public read credentials; do not claim separate database-server outage isolation until that infrastructure is actually separated.
- Runtime deployment uses public read settings only. Database/service-role credentials belong to service-specific collection and publication workflows, never app packages.

## Project Context

- The newsletter service lives under `services/newsletter/`.
- Newsletter official app is Vercel at `https://kpef-newsletter.vercel.app`; GitHub Pages at `pkkong/kpef-newsletter` on `gh-pages` is the static backup mirror and archive fallback.
- Vercel is the only official user-facing runtime for `브리프 / LP / GP`. Supabase owns durable canonical data and published public read models; GitHub holds code, versioned raw inputs, and automation, while GitHub Pages remains a backup mirror only.
- Crawlers, CSV imports, or DB updates do not update public surfaces by themselves. Role boundaries are fixed: `Build newsletter mirror` collects/builds/verifies only the GitHub Pages backup mirror, `Sync newsletter Supabase read model` copies the verified mirror archive into Supabase and verifies Vercel, and `Deploy newsletter Vercel app` deploys app code only.
- Public view taxonomy is a durable product rule: articles use list views, GP/LP directories use table-like directory views, GP/LP entities use profile detail views, LP notices use row-card notice views, and Wiki uses document views.
- LP 공고 수집은 공식 게시판의 발견·원공고 역탐색·PE/VC 범위 판단·사업별 단계 묶기를 반복 실행 가능한 코드와 검사로 처리한다. 담당자가 공고 ID를 골라 넣는 방식으로 확장하지 않는다. 공식 근거가 부족한 건은 범위 미확인으로 보존하며 공개 사업이나 GP 결과를 추정해 만들지 않는다.
- LP 목록/본문 판독 실패는 오류 문자열만 남긴 채 추정 수정하지 않는다. 크기/보호/출처 제한 아래 원응답·SHA·요청URL·관측시각을 파싱 전에 보존하는 제한 진단을 우선하고, 저장 근거를 재생해 실제 차이를 확인한다. 같은 공고의 고정글/일반글 표시 차이를 합칠 때도 원문ID·URL·제목·날짜가 같다는 실제 근거와 순서 독립 회귀검사를 요구하며, 실제 제목/날짜/URL 충돌은 계속 실패로 남긴다.
- 2026-11-12 사용자 결정: (1) 공식 결과 공고가 없는 사업은 언론 보도 기준 선정 결과를 `data/lp_reported_results.json`(출처 기사 필수, 보도에 나온 이름만, 일부면 complete=false)으로 표시하고 화면에 `보도 기준`과 출처를 함께 보인다. 공식 선정·우선협상 명단이 생기면 보도 결과는 숨긴다. GP 선정이력 화면에는 넣지 않는다. (2) 대형 LP(산업은행·기업은행·고용보험기금·국민연금·공무원연금·건설근로자공제회·KIC)는 공고가 PE 펀드를 명시하면 블라인드/국내 문구가 없어도 공개하고, PE·VC 혼합은 `PE·VC 공동 모집`과 합계 금액 표시로 공개한다. 모펀드 운용사 선정과 다른 기관에 이미 공개된 같은 펀드는 제외한다. (3) PE·VC 공동 모집 사업은 목록·상세에 표시하고 운용사별 PE/VC 추정은 하지 않는다.
- 2026-11-15 사용자 결정 — 원문 출처 우선순위: 결과·명단·공고는 (1) 기관 자체 게시판, (2) 실무를 맡은 OCIO·주간운용사·전담운용기관 게시판(예: 산재보험기금은 삼성자산운용 공지사항, 고용보험기금은 미래에셋증권(2023.7~)·한국투자증권(2015.7~2023.6) 공지사항), (3) 협회 재게시(금투협·KVCA·벤처투자종합포털), (4) 언론 보도 기준 순으로 쓴다. 원문 게시판을 새로 찾으면 그 원문이 보도 기준 결과보다 우선하고, 같은 사업의 보도 기준 결과는 숨긴다. OCIO 게시판 공고는 위탁한 기금의 사업으로 연결하고(공고 본문·제목에 기금명이 있어야 함), OCIO 자체 출자로 보지 않는다.
- 2026-12-04 사용자 결정: (1) PE 출자사업 안에서 뽑는 크레딧(대출·메자닌·인수금융·Credit/Distressed) 리그·펀드도 공개한다. 화면에 `크레딧`으로 구분 표시하고 바이아웃·그로스 지분형 PE와 섞지 않는다(예: 국민연금 2024-2호, 과기공 2025 상반기 크레딧, 새마을금고 2024 Credit 부문). 바이오 VC 성격 펀드·벤처만 사업은 계속 범위 밖이다. (2) 투자 지역 조항이 없어도 `국내 사무소 운용사` 자격의 블라인드 경영참여형/기관전용 PEF 모집은 국내 PE 블라인드로 공개한다(교직원공제회 2021·2023, B-9 종료).
- 2026-12-04 사용자 결정(추가): (3) LP 비공개 보관 저장공간(S-2)은 오래된 보관본을 무료 저장소(GitHub 릴리스 자산 등)로 옮기고 Supabase에는 위치·해시만 남긴다. 옮긴 본을 크기·해시로 대조한 뒤에만 Supabase 사본을 지운다. 유료 전환은 하지 않는다. (4) 서울 전송기 허용 범위를 과학기술인공제회·금융투자협회(m_212·m_17)·전문건설공제조합의 공식 목록·본문·첨부 경로로 넓힌다(B-8a·B-8b). 실행기 차단 응답일 때만 쓰고, 인증서 검증·응답 크기·해시·공식 경로 제한은 유지하며, 다른 기관으로 일괄 확대하지 않는다.
- 2026-12-04 사용자 결정(추가 2): (5) 우체국예금·우체국금융의 독립 인수금융 블라인드펀드 위탁 모집(선정 분야가 PEF가 아닌 `인수금융 블라인드펀드`, 투자기구 기관전용 PEF 또는 투자신탁 — 2022 선순위·중순위, 2023 중순위, 2024 선순위)도 `크레딧`으로 공개한다. 공식 원문·첨부 지문·인용 검사, 우선협상 명단을 최종 선정으로 올리지 않는 원칙은 같다. 다른 기관의 독립 대출형 위탁으로 넓힐 때는 다시 사용자 판단을 받는다.
- LP basic publication is authorized once official domestic PE blind recruitment is verified, even when amount, purpose, deadline, or GP names are missing. Missing fields stay absent. Mixed PE/VC sources require an independently isolated PE track; unverified scope stays held. Match later notices by sourced institution/year/business/round identity, retain existing URLs, and never let missing GP identities block a verified notice or stage update. Amendments/cancellations must not keep superseded deadlines or planned schedules as current facts.
- 2026-11-17 사용자 승인: "해 앞으로는 내 승인 받지말고 판단해서 필요하면 올려". LP 미션 범위에서 검증된 변경의 운영 발행·배포와 필요한 수동 수집·복구 실행은 담당 에이전트가 판단해 진행하며 매번 재승인을 요청하지 않는다. 기존 사전 승인 조건을 이 범위에서 대체한다. 원문·범위·기존 주소와 데이터 보존 검사, 실행 중복 방지, 발행 뒤 실제 공개 확인은 유지한다. 다른 서비스 작업·유료 충전·예산 증액·새 중복 예약까지 승인한 것으로 확대하지 않는다.
- LP 기관의 HTTP 수집 정상과 개별 사업의 후속 단계/선정명단 공개 반영을 따로 검증한다. 공식 후속 공고가 link_suggestions·program hold·범위 보류에 남아 있으면 수집 성공만으로 결과 반영 완료라고 보고하지 않는다. 사용자가 누락을 지적하면 미발견/첨부 미판독/사업 연결 보류/화면 누락과 개별통지 여부를 저장 원문부터 구분하고, 보류된 새 단계가 오래 방치되지 않도록 현황과 다음 작업에 명시한다.
- Local secrets are not committed. Newsletter operating secrets live in GitHub Actions repository secrets; `config/daily_news.env` is not an operating path.
- Product and role-specific operating briefs are in `docs/agent_operating_briefs.md`; LP collection, parsing, transport and publication rules are grouped by topic in `docs/lp_operating_rules.md`.
- Product/service responsibility boundaries are in `docs/product_operating_model.md`.
- DB/public-view/build data contracts are in `docs/data_operating_model.md`.
- The Project Lead control document is `docs/project_lead_control_center.md`. Use it as the current source of truth for active service ownership, product decisions, verification commands, deployment state, and handoff notes before starting or delegating substantial work.
- Public UX/UI rules are durable instructions in `docs/design_system.md`: benchmark the public service against InnoForest-style data directories, keep the unified `브리프 / LP / GP` bottom nav while Wiki is hidden, use table-like rows for LP/GP directories, avoid card-heavy layouts, and remove operator/internal wording from public pages.
- Newsletter HTML source is singular in `services/newsletter/web/newsletter_ui.py` for Vercel and the Pages mirror. Shared CSS/JS/icon functions live once in `services/shared/web/service_assets.py` and are re-exported there. Do not create Vercel-only templates, duplicate style sources, or runtime asset dependencies on sibling services.
- Newsletter Vercel archive data must preserve both `newsletter_issues` and `newsletter_public_issue_articles`: issue rows own date navigation, article rows own article content/order. Do not treat numeric `0` values such as `section_order=0` as missing values; doing so changes Vercel ordering while Pages remains correct.
- Wiki is not an active routine public-build target until the user re-plans it. Preserve explicit Wiki builder support, but do not include Wiki in default active public builds or navigation.

## Codex ↔ Claude Alternation (2026-11-12 사용자 지정)

이 저장소는 GPT(Codex)와 Claude(Claude Code)가 번갈아 작업한다. 어느 쪽이 다음 작업을 맡아도 사용자에게 다시 설명을 요구하지 않고 이어갈 수 있어야 한다.

- 공통 운영 규칙의 단일 원본은 이 `AGENTS.md`다. `CLAUDE.md`는 이 파일을 가리키는 얇은 안내와 Claude 전용 차이만 둔다. 같은 규칙을 에이전트별로 복제하지 않는다.
- 결정·진행상태·다음 작업은 저장소 문서와 commit에만 남긴다. ChatGPT 채팅 기록, Codex automation 메모, Claude Project/메모리는 보조일 뿐 유일한 기록이 될 수 없다.
- 작업 시작 시: `git status`/`git log -10`, 그리고 작업 시작 문서 네 개(`docs/project_lead_control_center.md`, `docs/lp_resume_checkpoint.md`의 `현재 재개 지점`, `docs/lp_collection_status.md`, `docs/service_quality_backlog.md`)를 먼저 확인한다. 소유가 불분명한 미커밋 변경은 상대 에이전트의 미완료 작업일 수 있으므로 되돌리거나 덮어쓰지 않고, 검증 후 이어받거나 상태를 기록한다.
- 문서는 `현재 상태`와 `기록`을 나눈다. 작업 시작 문서 네 개에는 지금 유효한 상태·규칙·다음 작업만 두고 각각 40KB 이하로 유지한다(`scripts/check_architecture_contracts.py`가 검사). 넘기 전에 오래된 날짜별 항목을 `docs/history/<문서명>/YYYY-MM.md`로 원문 그대로 옮긴다. 현재 상태 표는 덧붙이지 말고 고쳐 쓴다. 사람이 읽을 수 있게 띄어쓰기를 지키고 실행 ID·바이트 수는 근거에 필요한 만큼만 쓴다. 규칙은 [docs/history/README.md](docs/history/README.md).
- 작업 단위 종료 시: `docs/lp_resume_checkpoint.md`의 `현재 재개 지점`을 고치고, 그 아래에 최신순으로 `작성: Claude` 또는 `작성: Codex`, 로컬 완료와 운영 반영의 구분, 검증 결과, 다음 작은 단위를 남긴다. 기관 범위가 바뀌면 `docs/lp_collection_status.md` 표를, 과제가 끝나거나 생기면 `docs/service_quality_backlog.md`를 고친다. 가능하면 commit까지 마쳐 미커밋 WIP를 남기지 않으며, 남길 경우 그 파일과 이유를 체크포인트에 적는다.
- 반복 예약(automation/scheduled task)은 두 에이전트 중 한쪽만 켠다. 교대 시 사용자가 이전 쪽을 끄고, 새 담당 에이전트는 켜기 전에 사용자에게 확인한다. GitHub Actions 정기 수집·발행은 에이전트와 무관한 공통 실행 경로이므로 유지한다.
- 2026-11-16 사용자 승인: LP 미션이 끝날 때까지 사용량이 자연 회복되면 스스로 이어서 한다. 이번 Codex 재개는 기존 `lp-db` 예약 하나를 현재 담당 채팅으로 옮겨 60분 간격으로 활성화하는 승인으로 기록한다. 새 예약을 중복 생성하지 않으며 유료 충전·리셋 사용·예산 증액은 승인하지 않는다. 다음 Claude/Codex 교대에는 위 확인 규칙을 다시 적용한다.
- 운영 경로는 두 에이전트가 모두 실행할 수 있는 코드·GitHub Actions·문서로만 만든다. 한쪽 도구에만 있는 기능(Codex 전용 automation, Claude 전용 skill 등)에 운영 절차를 의존시키지 않는다.
- commit에는 작성 에이전트 표시(trailer 등)를 남겨 이력에서 누가 했는지 구분되게 한다.
- 로컬 검증 기준 환경은 CI와 같은 Python 3.12 + `services/newsletter/web/requirements.txt` + `olefile==0.47` + `pypdf==6.10.0` + `cryptography==44.0.0`(LP 보고서 봉인 이전 검사)이며, `python3 scripts/run_regression_tests.py`와 `python3 scripts/check_architecture_contracts.py`를 공통 검사로 쓴다.

## Cross-Chat / Handoff Discipline

- 이 Mac에서 화면이 꺼져 있으면 Claude Desktop 연결 도구가 잠금 오류를 표시할 수 있다. 먼저 `caffeinate -u -t 30`으로 디스플레이를 깨운 뒤 앱에 다시 연결한다. 재시도 후에도 실제 잠금이 확인될 때 사용자에게 잠금 해제를 요청한다.

- If the user moves a service to another chat or asks another agent to work on it, treat that as a coordination event, not as lost context.
- The Project Lead must keep `docs/project_lead_control_center.md`, `docs/product_operating_model.md`, `docs/data_operating_model.md`, `docs/service_quality_backlog.md`, and any service-specific rules current enough that another chat can start without asking the user to repeat decisions.
- Any handoff to another chat, subagent, or future run must include current product decisions, owned files, forbidden files, verification commands, known regressions, and deployment status.
- When a service is owned in another chat, do not silently diverge. Read the control center first, update durable docs when decisions change, and only integrate changes after source build and verification.
