#!/usr/bin/env python3
"""Check cross-service architecture and workflow responsibility contracts."""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SERVICE_BOUNDARY_DIRS = [
    REPO_ROOT / "services" / "lp",
    REPO_ROOT / "services" / "gp",
    REPO_ROOT / "services" / "wiki",
]
NEWSLETTER_WORKFLOWS = [
    REPO_ROOT / ".github" / "workflows" / "deploy-newsletter-pages.yml",
    REPO_ROOT / ".github" / "workflows" / "sync-newsletter-supabase.yml",
    REPO_ROOT / ".github" / "workflows" / "newsletter-watchdog.yml",
    REPO_ROOT / ".github" / "workflows" / "deploy-newsletter-vercel.yml",
    REPO_ROOT / ".github" / "workflows" / "check-newsletter-vercel-readiness.yml",
    REPO_ROOT / ".github" / "workflows" / "apply-newsletter-supabase-migration.yml",
]
DIRECT_NEWSLETTER_SRC_IMPORT_RE = re.compile(
    r"^\s*(?:from|import)\s+services\.newsletter\.src(?:\.|\s|$)"
)
GENERATED_TRACKED_PATTERNS = (
    "services/newsletter/deploy/site/",
    "exports/",
    "public/",
)
LP_SCHEMA_PATH = REPO_ROOT / "schema" / "lp_commitments.sql"
LP_CROSS_SERVICE_FOREIGN_KEY_REFS = (
    "REFERENCES gp_house",
    "REFERENCES news_document",
)


def rel(path: Path) -> str:
    return path.relative_to(REPO_ROOT).as_posix()


def check_no_cross_service_newsletter_src_imports() -> list[str]:
    violations: list[str] = []
    for directory in SERVICE_BOUNDARY_DIRS:
        for path in sorted(directory.rglob("*.py")):
            for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if DIRECT_NEWSLETTER_SRC_IMPORT_RE.search(line):
                    violations.append(f"{rel(path)}:{line_number}:{line.strip()}")
    return violations


def check_lp_schema_is_service_local() -> list[str]:
    schema_text = LP_SCHEMA_PATH.read_text(encoding="utf-8")
    return [
        f"{rel(LP_SCHEMA_PATH)}:{reference}"
        for reference in LP_CROSS_SERVICE_FOREIGN_KEY_REFS
        if reference in schema_text
    ]


def check_web_service_boundaries() -> list[str]:
    """Runtime packages may share static assets, never another service adapter."""
    violations: list[str] = []
    services = {"newsletter", "lp", "gp"}
    adapters = {
        "newsletter": {"newsletter_data", "newsletter_ui"},
        "lp": {"lp_program_data", "lp_review_ui"},
        "gp": {"gp_public_data"},
    }
    for service in sorted(services):
        root = REPO_ROOT / "services" / service / "web"
        if not (root / "app.py").is_file():
            violations.append(f"services/{service}/web/app.py:missing_standalone_app")
            continue
        foreign = services - {service}
        foreign_adapters = set().union(*(adapters[item] for item in foreign))
        for path in sorted(root.rglob("*.py")):
            if "tests" in path.relative_to(root).parts:
                continue
            if path.stem in foreign_adapters:
                violations.append(f"{rel(path)}:foreign_service_adapter")
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                    names.extend(alias.name for alias in node.names)
                else:
                    continue
                for name in names:
                    if any(name == f"services.{other}" or name.startswith(f"services.{other}.") for other in foreign):
                        violations.append(f"{rel(path)}:{node.lineno}:foreign_service_import:{name}")
                    if name.split(".")[0] in foreign_adapters:
                        violations.append(f"{rel(path)}:{node.lineno}:foreign_adapter_import:{name}")
    shared = REPO_ROOT / "services" / "shared" / "web" / "service_assets.py"
    if not shared.is_file():
        violations.append("services/shared/web/service_assets.py:missing_shared_assets")
    else:
        for node in ast.walk(ast.parse(shared.read_text(encoding="utf-8"))):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for name in names:
                if any(name == f"services.{service}" or name.startswith(f"services.{service}.") for service in services):
                    violations.append(f"{rel(shared)}:{node.lineno}:shared_assets_depend_on_service:{name}")
    return violations


def run_python(code: str) -> tuple[int, str, str]:
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def check_import_isolation() -> list[str]:
    checks = {
        "newsletter_bundle": """
import importlib, json, sys
importlib.import_module("scripts.build_newsletter_bundle")
bad = sorted(
    name for name in sys.modules
    if name == "services.lp" or name.startswith("services.lp.")
    or name == "services.gp" or name.startswith("services.gp.")
    or name == "services.wiki" or name.startswith("services.wiki.")
    or name in {"build_service_site", "scripts.build_service_site"}
    or name == "services.lp.src.lp_legacy_service_pages"
)
print(json.dumps(bad, ensure_ascii=False))
raise SystemExit(1 if bad else 0)
""",
        "lp_vercel_app": """
import importlib, json, sys
importlib.import_module("services.lp.web.app")
bad = sorted(
    name for name in sys.modules
    if name == "services.gp" or name.startswith("services.gp.")
    or name == "services.wiki" or name.startswith("services.wiki.")
    or name == "services.newsletter" or name.startswith("services.newsletter.")
)
print(json.dumps(bad, ensure_ascii=False))
raise SystemExit(1 if bad else 0)
""",
        "vercel_app": """
import importlib, json, sys
importlib.import_module("services.newsletter.web.app")
bad = sorted(
    name for name in sys.modules
    if name == "services.lp" or name.startswith("services.lp.")
    or name == "services.gp" or name.startswith("services.gp.")
    or name == "services.wiki" or name.startswith("services.wiki.")
    or name in {"build_service_site", "scripts.build_service_site"}
    or name == "services.newsletter.src.build_newsletter_deploy"
)
print(json.dumps(bad, ensure_ascii=False))
raise SystemExit(1 if bad else 0)
""",
    }
    violations: list[str] = []
    for name, code in checks.items():
        returncode, stdout, stderr = run_python(code)
        if returncode != 0:
            details = (stdout or stderr).strip()
            violations.append(f"{name}:{details}")
    return violations


def check_workflow_contracts() -> list[str]:
    violations: list[str] = []
    workflow_text = {path.name: path.read_text(encoding="utf-8") for path in NEWSLETTER_WORKFLOWS}
    for name, text in workflow_text.items():
        if "<<'PY'" in text or 'python3 - <<' in text or 'python3 - "' in text:
            violations.append(f"{name}:inline_python")

    mirror = workflow_text["deploy-newsletter-pages.yml"]
    if "sync_newsletter_supabase.py" in mirror:
        violations.append("deploy-newsletter-pages.yml:must_not_sync_supabase")
    if "NEWSLETTER_APP_URL" in mirror:
        violations.append("deploy-newsletter-pages.yml:must_not_verify_vercel")
    for required in [
        "newsletter_public_status.py mirror-freshness",
        "newsletter_public_status.py check-local-artifacts",
        "newsletter_public_status.py verify-public-mirror",
        'gh workflow run "Sync newsletter Supabase read model"',
        "sync_newsletter_canonical_supabase.py",
        "NEWSLETTER_RUNTIME_DIR",
        "--sync-source-registry",
    ]:
        if required not in mirror:
            violations.append(f"deploy-newsletter-pages.yml:missing:{required}")

    sync = workflow_text["sync-newsletter-supabase.yml"]
    if re.search(r"(?m)^  schedule:\s*$", sync):
        violations.append("sync-newsletter-supabase.yml:must_not_have_schedule")
    for forbidden in ["run_daily_news_pipeline.py", "build_newsletter_bundle.py", "vercel deploy"]:
        if forbidden in sync:
            violations.append(f"sync-newsletter-supabase.yml:forbidden:{forbidden}")
    for required in [
        "sync_newsletter_supabase.py",
        "sync_newsletter_canonical_supabase.py",
        "--sync-source-registry",
        "newsletter_public_status.py download-verified-archive",
        "newsletter_public_status.py verify-vercel-app",
        "NEWSLETTER_APP_URL",
    ]:
        if required not in sync:
            violations.append(f"sync-newsletter-supabase.yml:missing:{required}")

    vercel = workflow_text["deploy-newsletter-vercel.yml"]
    for forbidden in ["run_daily_news_pipeline.py", "build_newsletter_bundle.py", "sync_newsletter_supabase.py", "SUPABASE_SERVICE_ROLE_KEY", "services/lp/", "services/gp/", "services.lp.", "services.gp.", "test_lp_", "Verify LP", "Verify Vercel GP"]:
        if forbidden in vercel:
            violations.append(f"deploy-newsletter-vercel.yml:forbidden:{forbidden}")
    if "vercel deploy --prod" not in vercel and not (
        "deploy_service_runtime.py" in vercel and "--service newsletter" in vercel
    ):
        violations.append("deploy-newsletter-vercel.yml:missing:newsletter_runtime_deploy")
    for service in ("lp", "gp"):
        path = REPO_ROOT / ".github" / "workflows" / f"deploy-{service}-vercel.yml"
        if not path.is_file():
            violations.append(f"{path.name}:missing_independent_deploy_workflow")
            continue
        text = path.read_text(encoding="utf-8")
        if "deploy_service_runtime.py" not in text or f"--service {service}" not in text:
            violations.append(f"{path.name}:missing:own_runtime_deploy")
        for other in {"newsletter", "lp", "gp"} - {service}:
            if f"--service {other}" in text or f"services/{other}/" in text:
                violations.append(f"{path.name}:foreign_service_build:{other}")
        if "SUPABASE_SERVICE_ROLE_KEY" in text:
            violations.append(f"{path.name}:runtime_deploy_must_not_have_database_write_key")

    migration = workflow_text["apply-newsletter-supabase-migration.yml"]
    if "SUPABASE_DB_URL" not in migration or "psql" not in migration:
        violations.append("apply-newsletter-supabase-migration.yml:must_apply_db_url_with_psql")
    if "services/newsletter/supabase/migrations/*.sql" not in migration:
        violations.append("apply-newsletter-supabase-migration.yml:must_apply_all_newsletter_migrations")
    if "Skipping GP-owned migration" not in migration:
        violations.append("apply-newsletter-supabase-migration.yml:must_not_apply_gp_owned_migrations")
    if "NEWSLETTER_WATCHDOG_DISPATCH_TOKEN" not in migration:
        violations.append("apply-newsletter-supabase-migration.yml:missing:NEWSLETTER_WATCHDOG_DISPATCH_TOKEN")
    if "newsletter_github_actions_dispatch_token" not in migration:
        violations.append("apply-newsletter-supabase-migration.yml:missing:vault_watchdog_token")
    for forbidden in ["vercel deploy", "run_daily_news_pipeline.py", "build_newsletter_bundle.py"]:
        if forbidden in migration:
            violations.append(f"apply-newsletter-supabase-migration.yml:forbidden:{forbidden}")

    watchdog = workflow_text["newsletter-watchdog.yml"]
    if "newsletter_public_status.py watchdog-freshness" not in watchdog:
        violations.append("newsletter-watchdog.yml:missing:watchdog-freshness")
    if "gh_with_retry()" not in watchdog:
        violations.append("newsletter-watchdog.yml:missing:github_api_retry_wrapper")
    if "later watchdog windows will retry" not in watchdog:
        violations.append("newsletter-watchdog.yml:missing:soft_fail_for_transient_github_api_errors")
    return violations


def check_generated_outputs_untracked() -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        return [f"git_ls_files:{proc.stderr.strip() or proc.returncode}"]
    violations: list[str] = []
    for path in proc.stdout.splitlines():
        if path.startswith(GENERATED_TRACKED_PATTERNS) or re.fullmatch(r"db/.*\.(?:db|sqlite|sqlite3)", path):
            violations.append(path)
    return violations


WORKFLOW_TEST_MODULE_RE = re.compile(r"\b((?:services\.[a-z_]+(?:\.web)?\.tests|scripts\.tests)\.test_[A-Za-z0-9_]+)\b")
WORKFLOW_SCRIPT_PATH_RE = re.compile(r"(?<![\w/.$])((?:services|scripts)/[A-Za-z0-9_/]+\.py)\b")


def check_workflow_references_exist() -> list[str]:
    """Every test module and script a workflow names must exist.

    Deleting a module without updating the workflow that runs it breaks the
    scheduled job (e.g. a stale unittest name fails the LP collection run).
    """
    errors: list[str] = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        for module in sorted(set(WORKFLOW_TEST_MODULE_RE.findall(text))):
            if not (REPO_ROOT / (module.replace(".", "/") + ".py")).exists():
                errors.append(f"{path.name}: missing test module {module}")
        for script in sorted(set(WORKFLOW_SCRIPT_PATH_RE.findall(text))):
            if not (REPO_ROOT / script).exists():
                errors.append(f"{path.name}: missing script {script}")
    return errors


EVIDENCE_MODULE = "lp_evidence_offload"
EVIDENCE_CIPHER = "cryptography=="


def _lp_src_imports() -> dict[str, set[str]]:
    """Module stem -> stems of services/lp/src modules it imports."""
    src = REPO_ROOT / "services" / "lp" / "src"
    stems = {path.stem for path in src.glob("*.py")}
    graph: dict[str, set[str]] = {}
    for path in src.glob("*.py"):
        names: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                if node.module:
                    names.add(node.module.rsplit(".", 1)[-1])
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                names.update(alias.name.rsplit(".", 1)[-1] for alias in node.names)
        graph[path.stem] = names & stems
    return graph


def evidence_hydrating_modules() -> set[str]:
    """LP modules that may hydrate offloaded evidence, directly or through an import."""
    graph = _lp_src_imports()
    found = {EVIDENCE_MODULE}
    changed = True
    while changed:
        changed = False
        for stem, imports in graph.items():
            if stem not in found and imports & found:
                found.add(stem)
                changed = True
    return found - {EVIDENCE_MODULE, "lp_report_offload"}


def _workflow_jobs(text: str) -> dict[str, str]:
    match = re.search(r"^jobs:\n", text, re.M)
    if not match:
        return {}
    body = text[match.end():]
    starts = list(re.finditer(r"^  ([A-Za-z0-9_-]+):\s*$", body, re.M))
    return {m.group(1): body[m.start():(starts[i + 1].start() if i + 1 < len(starts) else len(body))]
            for i, m in enumerate(starts)}


def check_evidence_cipher_installed() -> list[str]:
    """A job that reaches the LP database through an evidence-hydrating module
    must install the cipher; otherwise reading an offloaded row fails at runtime.
    """
    modules = evidence_hydrating_modules()
    errors: list[str] = []
    for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")):
        for job, text in _workflow_jobs(path.read_text(encoding="utf-8")).items():
            if "psycopg" not in text or EVIDENCE_CIPHER in text:
                continue
            used = sorted(m for m in modules if re.search(rf"(?<![A-Za-z0-9_]){re.escape(m)}(?![A-Za-z0-9_])", text))
            if used:
                errors.append(f"{path.name} job {job}: uses {', '.join(used[:3])} without installing cryptography")
    return errors


# Start-of-work documents that both agents read before every task. Keep them
# short; dated entries move to docs/history/<doc>/YYYY-MM.md.
START_DOCS = (
    "docs/project_lead_control_center.md",
    "docs/lp_collection_status.md",
    "docs/lp_resume_checkpoint.md",
    "docs/service_quality_backlog.md",
)
START_DOC_MAX_BYTES = 40_000


def check_start_docs_size() -> list[str]:
    errors = []
    for name in START_DOCS:
        path = REPO_ROOT / name
        if not path.exists():
            errors.append(f"{name} is missing")
            continue
        size = path.stat().st_size
        if size > START_DOC_MAX_BYTES:
            errors.append(
                f"{name} is {size} bytes (limit {START_DOC_MAX_BYTES}); "
                f"move older dated entries to docs/history/{path.stem}/YYYY-MM.md"
            )
    return errors


SHARED_STYLESHEET = REPO_ROOT / "services" / "shared" / "web" / "kpef_base.css"
SHARED_STYLE_BASELINE = REPO_ROOT / "scripts" / "shared_style_baseline.json"
SHARED_STYLE_CONSUMERS = (REPO_ROOT / "services" / "lp", REPO_ROOT / "services" / "gp")
# Modifier and state classes are combined with shared classes, not components.
SHARED_STYLE_MODIFIERS = {"active", "mono", "small", "action", "num", "search-open"}
CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_CLASS_RE = re.compile(r"\.([A-Za-z][\w-]*)")
CSS_TOKEN_DECLARATION_RE = re.compile(r"(?<![\w-])(--[A-Za-z][\w-]*)\s*:")


def shared_style_names() -> tuple[set[str], set[str]]:
    """Component classes and tokens that only kpef_base.css may declare."""
    css = CSS_COMMENT_RE.sub("", SHARED_STYLESHEET.read_text(encoding="utf-8"))
    css = re.sub(r"url\([^)]*\)", "", css)
    classes: set[str] = set()
    for prelude in re.findall(r"([^{}]*)\{", css):
        if not prelude.strip().startswith("@"):
            classes.update(CSS_CLASS_RE.findall(prelude))
    return classes - SHARED_STYLE_MODIFIERS, set(CSS_TOKEN_DECLARATION_RE.findall(css))


def shared_style_redeclarations() -> dict[str, dict[str, int]]:
    """Count LP/GP style rules that re-declare a shared class or token, by file."""
    classes, tokens = shared_style_names()
    found: dict[str, dict[str, int]] = {}
    for root in SHARED_STYLE_CONSUMERS:
        for path in sorted([*root.rglob("*.py"), *root.rglob("*.css")]):
            if "tests" in path.relative_to(root).parts:
                continue
            text = path.read_text(encoding="utf-8").replace("{{", "{").replace("}}", "}")
            text = CSS_COMMENT_RE.sub("", re.sub(r"url\([^)]*\)", "", text))
            counts: dict[str, int] = {}
            for prelude in re.findall(r"([^{};]*)\{", text):
                for name in set(CSS_CLASS_RE.findall(prelude)) & classes:
                    counts["." + name] = counts.get("." + name, 0) + 1
            for token in CSS_TOKEN_DECLARATION_RE.findall(text):
                if token in tokens:
                    counts[token] = counts.get(token, 0) + 1
            if counts:
                found[rel(path)] = dict(sorted(counts.items()))
    return found


def check_shared_style_contract() -> list[str]:
    """kpef_base.css is the one place for shared styles.

    service_assets.py must carry it byte for byte, and LP/GP may not add rules
    that re-declare its classes or tokens. Rules that existed when the shared
    sheet was introduced are listed in shared_style_baseline.json; each service
    removes its entries when it moves onto the shared sheet, and none may grow.
    """
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        import sync_shared_styles
    finally:
        sys.path.pop(0)
    violations: list[str] = []
    assets = sync_shared_styles.ASSETS.read_text(encoding="utf-8")
    try:
        if sync_shared_styles.synced_assets(assets, SHARED_STYLESHEET.read_text(encoding="utf-8")) != assets:
            violations.append("services/shared/web/service_assets.py:kpef_base_css_out_of_sync")
    except ValueError as error:
        violations.append(f"services/shared/web/service_assets.py:{error}")
    baseline = json.loads(SHARED_STYLE_BASELINE.read_text(encoding="utf-8"))
    for path, counts in shared_style_redeclarations().items():
        allowed = baseline.get(path, {})
        for name, count in counts.items():
            if count > allowed.get(name, 0):
                violations.append(f"{path}:redeclares_shared_style:{name}:{count}>{allowed.get(name, 0)}")
    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description="Check repository architecture contracts")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable result JSON")
    args = parser.parse_args()

    sections = {
        "cross_service_newsletter_src_imports": check_no_cross_service_newsletter_src_imports(),
        "lp_schema_service_local": check_lp_schema_is_service_local(),
        "web_service_boundaries": check_web_service_boundaries(),
        "import_isolation": check_import_isolation(),
        "workflow_contracts": check_workflow_contracts(),
        "generated_outputs_untracked": check_generated_outputs_untracked(),
        "start_docs_size": check_start_docs_size(),
        "workflow_references_exist": check_workflow_references_exist(),
        "evidence_cipher_installed": check_evidence_cipher_installed(),
        "shared_style_contract": check_shared_style_contract(),
    }
    failures = {name: values for name, values in sections.items() if values}
    if args.json:
        print(json.dumps({"status": "fail" if failures else "ok", "failures": failures}, ensure_ascii=False, indent=2))
    else:
        if failures:
            print("FAIL architecture contracts")
            for name, values in failures.items():
                print(f"- {name}:")
                for value in values:
                    print(f"  - {value}")
        else:
            print("OK architecture contracts")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
