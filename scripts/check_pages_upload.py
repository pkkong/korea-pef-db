#!/usr/bin/env python3
"""Try the site's upload key without touching the public address.

  copy     --out DIR   copy the live site to DIR/site, each file matching the site's own list
  issue    --out DIR   add a made-up issue to that copy the automatic way and look at it in a browser; never uploaded
  upload   --out DIR --wrangler PATH
                       put DIR/site, the unchanged copy, on a preview address. Needs CLOUDFLARE_API_TOKEN and
                       CLOUDFLARE_ACCOUNT_ID
  compare  --out DIR   every file at the preview address is the one in DIR/site

The preview branch and the project are fixed here and no option changes them. The upload does not start when
the project's production branch cannot be read or is the preview branch, and afterwards the host itself must
call the deployment a preview. The key's value is never printed: the uploader's words are searched for it first.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import publish_brief_issue as publish  # noqa: E402

SITE_URL = "https://theplaybook-kr.pages.dev"
PROJECT = "theplaybook-kr"
PREVIEW_BRANCH = "key-check"
PREVIEW_URL = re.compile(r"https://[0-9a-f]{6,40}\." + re.escape(PROJECT) + r"\.pages\.dev")
API = "https://api.cloudflare.com/client/v4"
SECRETS = ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID")
Stop = publish.Stop


def copy(out: Path) -> int:
    if out.exists() and any(out.iterdir()):
        raise Stop(f"{out} is not empty")
    (out / "site").mkdir(parents=True)
    publish.copy_live(SITE_URL, out / "site")
    return len(publish.site_files(out / "site"))


def issue(out: Path) -> str:
    """The automatic way of adding an issue, on this machine and with its browser."""
    archive = json.loads((out / "site/brief/archive.json").read_text(encoding="utf-8"))
    day = publish.trial_days(archive[0]["reportDate"])[0]
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "archive.json"
        source.write_text(json.dumps([publish.trial_issue(archive, day), *archive], ensure_ascii=False), encoding="utf-8")
        report = publish.prepare(Path(folder) / "out", str(source), day, base_dir=out / "site")
    if not report["publish"]:
        raise Stop("no issue was added: " + "; ".join(report["notes"]))
    return f"an issue for {day} went onto the copy, {len(report['changed'])} files changed; {report['notes'][-1]}"


def keys() -> dict[str, str]:
    """The two values, or what is wrong with them without saying them."""
    found = {name: os.environ.get(name, "") for name in SECRETS}
    for name, value in found.items():
        if not value:
            raise Stop(f"{name} is not registered; nothing was uploaded")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise Stop(f"{name} holds a space, a line break or another character no key has; nothing was uploaded")
    return found


def hidden(text: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        text = text.replace(value, f"[{name}]")
    return text


def ask(path: str, values: dict[str, str], what: str) -> dict:
    """One answer of the host's API. An error is told by its numbers only."""
    base = os.environ.get("CLOUDFLARE_API_BASE_URL", API).rstrip("/")
    request = Request(f"{base}/accounts/{values['CLOUDFLARE_ACCOUNT_ID']}/pages/projects/{PROJECT}{path}",
                      headers={"Authorization": f"Bearer {values['CLOUDFLARE_API_TOKEN']}", "User-Agent": "site-check/1"})
    for attempt in range(4):
        try:
            with urlopen(request, timeout=60) as reply:
                return dict(json.loads(reply.read())["result"])
        except HTTPError as error:
            if (error.code >= 500 or error.code == 429) and attempt < 3:
                time.sleep(2 ** attempt)
                continue
            try:
                codes = [int(e["code"]) for e in json.loads(error.read())["errors"]]
            except (ValueError, KeyError, TypeError):
                codes = []
            why = {400: "the key is not in a form the host accepts", 401: "the key is refused", 403: "the key is refused or may not see this project",
                   404: "no such project in this account: the account number or the key's account is another one"}.get(error.code, "the host did not answer well")
            raise Stop(f"{what}: {why} (HTTP {error.code}, codes {codes})") from None
        except (URLError, OSError) as error:
            if attempt == 3:
                raise Stop(f"{what}: {type(error).__name__}") from None
            time.sleep(2 ** attempt)
        except (ValueError, KeyError, TypeError):
            raise Stop(f"{what}: the answer cannot be read") from None
    raise AssertionError


def production(values: dict[str, str]) -> str:
    """The deployment the public address shows. It stops when this script's branch could be the public one."""
    project = ask("", values, "reading the project")
    branch = project.get("production_branch")
    if not isinstance(branch, str) or not branch or branch == PREVIEW_BRANCH:
        raise Stop("the project's production branch cannot be told from the preview branch; nothing was uploaded")
    return str((project.get("canonical_deployment") or {}).get("id") or "")


def upload(out: Path, wrangler: Path) -> str:
    values = keys()
    site = out / "site"
    if publish.build_manifest(site) != (site / publish.MANIFEST).read_bytes():
        raise Stop("the copy is not the live site any more; nothing was uploaded")
    before = production(values)
    with tempfile.TemporaryDirectory() as folder:           # an empty folder: the uploader finds no settings there
        told = Path(folder) / "told.json"
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "CI", "CLOUDFLARE_API_BASE_URL")}
        env.update(values, WRANGLER_SEND_METRICS="false", WRANGLER_OUTPUT_FILE_PATH=str(told), WRANGLER_LOG_PATH=str(Path(folder) / "logs"))
        try:
            done = subprocess.run([str(wrangler.resolve()), "pages", "deploy", str(site.resolve()), "--project-name", PROJECT, "--branch", PREVIEW_BRANCH,
                                   "--commit-dirty=true", "--commit-message", "Upload key check"],
                                  cwd=folder, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise Stop(f"the uploader did not run to its end: {type(error).__name__}") from None
        words = done.stdout + done.stderr
        print(hidden(words, values))
        if values["CLOUDFLARE_API_TOKEN"] in words:
            raise Stop("the uploader printed the key; it was taken out here, but use a new key")
        if done.returncode:
            raise Stop(f"the uploader ended with {done.returncode}")
        rows = [json.loads(line) for line in told.read_text(encoding="utf-8").splitlines() if line.strip()] if told.exists() else []
    made = next((r for r in rows if r.get("type") == "pages-deploy-detailed"), {})
    number, address = str(made.get("deployment_id") or ""), str(made.get("url") or "")
    if not re.fullmatch(r"[0-9a-f-]{8,40}", number):
        raise Stop("the uploader did not say what it made; look at the project's deployments")
    kind = ask(f"/deployments/{number}", values, "reading the deployment").get("environment")
    after = production(values)
    if kind != "preview" or after == number:
        raise Stop(f"the host calls the upload '{kind}', not a preview: LOOK AT THE PUBLIC ADDRESS NOW")
    if not PREVIEW_URL.fullmatch(address):
        raise Stop("the preview is at an address of another form")
    (out / "preview.json").write_text(json.dumps({"url": address}) + "\n", encoding="utf-8")
    print("the public address shows the same deployment as before" if after == before else "someone else published meanwhile; this upload is a preview")
    return address


def compare(out: Path, wait: int = 300) -> int:
    address = json.loads((out / "preview.json").read_text(encoding="utf-8"))["url"]
    if not PREVIEW_URL.fullmatch(address):
        raise Stop("not a preview address")
    return same_files(out / "site", address, wait)


def same_files(site: Path, address: str, wait: int) -> int:
    files = {n: p for n, p in publish.site_files(site).items() if n not in publish.SETTINGS}
    until, names = time.monotonic() + wait, list(files)
    while True:
        def differs(name):
            try:
                return publish.fetch(publish.address(address, name), tries=2) != files[name].read_bytes()
            except Stop:
                return True
        with ThreadPoolExecutor(8) as pool:
            names = [n for n, bad in zip(names, pool.map(differs, names)) if bad]
        if not names:
            return len(files)
        if time.monotonic() >= until:
            raise Stop(f"{len(names)} of {len(files)} files at the preview address are not the uploaded ones: {', '.join(names[:5])}")
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("copy", "issue", "upload", "compare"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        if name == "upload":
            sub.add_argument("--wrangler", type=Path, required=True, help="the uploader's program")
    args = parser.parse_args(argv)
    try:
        if args.command == "copy":
            print(f"{copy(args.out)} live files copied")
        elif args.command == "issue":
            print(issue(args.out))
        elif args.command == "upload":
            print(f"uploaded to {upload(args.out, args.wrangler)}")
        else:
            print(f"all {compare(args.out)} files at the preview address are the uploaded ones")
    except Stop as error:
        print(f"STOPPED: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
