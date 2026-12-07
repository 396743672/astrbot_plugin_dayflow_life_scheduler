"""Merge upstream into a tested review branch. Never push the deployment branch."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent.parent


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check)


def api(path: str, token: str, body: dict | None = None):
    request = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(body).encode() if body is not None else None,
        method="POST" if body is not None else "GET",
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "AstrBot-maintenance-sync"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-only", action="store_true",
                        help="Fetch, merge and test in this checkout, without pushing or creating a PR")
    parser.add_argument("--upstream-url", help="Test override; permitted only with --local-only")
    args = parser.parse_args()
    if args.upstream_url and not args.local_only:
        parser.error("--upstream-url requires --local-only")
    config = json.loads((ROOT / ".maintenance/upstream.json").read_text(encoding="utf-8"))
    if git("status", "--porcelain").stdout.strip():
        raise RuntimeError("The checkout has uncommitted changes; use a clean isolated checkout")
    upstream_url = args.upstream_url or "https://github.com/" + config["repository"] + ".git"
    upstream_branch = config["branch"]
    remote = "maintenance-upstream"
    if git("remote", "get-url", remote, check=False).returncode == 0:
        git("remote", "set-url", remote, upstream_url)
    else:
        git("remote", "add", remote, upstream_url)
    git("fetch", "--no-tags", remote,
        "+refs/heads/" + upstream_branch + ":refs/remotes/" + remote + "/" + upstream_branch)
    upstream_ref = remote + "/" + upstream_branch
    upstream_sha = git("rev-parse", upstream_ref).stdout.strip()
    if git("merge-base", "--is-ancestor", upstream_ref, "HEAD", check=False).returncode == 0:
        print("Already contains upstream " + upstream_sha)
        return 0
    token = os.environ.get("GITHUB_TOKEN", "")
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    marker = "<!-- upstream-sync:" + upstream_sha + " -->"
    if not args.local_only:
        if not token or not repository:
            raise RuntimeError("GITHUB_TOKEN and GITHUB_REPOSITORY are required for PR publication")
        query = urllib.parse.urlencode({"state": "open", "base": config["maintained_branch"], "per_page": 100})
        for pull in api("/repos/" + repository + "/pulls?" + query, token):
            if marker in (pull.get("body") or ""):
                print("Review the existing upstream PR: " + pull["html_url"])
                return 0
    suffix = os.environ.get("GITHUB_RUN_ID", "local")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "1")
    branch = "sync/upstream-" + upstream_sha[:12] + "-" + suffix + "-" + attempt
    git("switch", "--create", branch)
    git("config", "user.name", "AstrBot maintenance bot")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    merge = git("merge", "--no-edit", "--no-ff", upstream_ref, check=False)
    if merge.returncode:
        conflicts = git("diff", "--name-only", "--diff-filter=U").stdout.strip()
        git("merge", "--abort", check=False)
        raise RuntimeError("Upstream merge failed. No branch was pushed. Resolve manually: " + (conflicts or merge.stderr.strip()))
    # One pass in the initiating workflow is required: GITHUB_TOKEN PRs do not
    # necessarily trigger another Actions run, so validation happens before push.
    interpreters = [item.strip() for item in os.environ.get("MAINTENANCE_PYTHONS", sys.executable).splitlines() if item.strip()]
    if not interpreters:
        raise RuntimeError("MAINTENANCE_PYTHONS must contain at least one Python interpreter")
    if not args.local_only:
        versions = set()
        for interpreter in interpreters:
            version = subprocess.run([interpreter, "-c", "import sys; print(str(sys.version_info.major)+'.'+str(sys.version_info.minor))"], check=True, capture_output=True, text=True)
            versions.add(version.stdout.strip())
        if not {"3.11", "3.12"}.issubset(versions):
            raise RuntimeError("CI must validate the merged candidate using both Python 3.11 and 3.12 before publication")
    for interpreter in interpreters:
        subprocess.run([interpreter, "-B", ".maintenance/check.py"], cwd=ROOT, check=True)
    if args.local_only:
        print("Local-only merge verified at " + git("rev-parse", "HEAD").stdout.strip())
        return 0
    git("push", "origin", "HEAD:refs/heads/" + branch)
    body = ("同步上游 " + config["repository"] + " 的提交 " + upstream_sha + ".\n\n"
            "维护分支的源码检查及回归测试已在本次同步工作流运行；请审阅差异。"
            "本流程只推送此 PR 分支，不合并、不更新生产部署分支。\n\n" + marker)
    pull = api("/repos/" + repository + "/pulls", token,
               {"title": "同步上游 " + upstream_sha[:12], "head": branch,
                "base": config["maintained_branch"], "body": body})
    print("Review upstream changes: " + pull["html_url"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print("Maintenance command failed: " + " ".join(str(part) for part in exc.cmd), file=sys.stderr)
        print((exc.stderr or "").strip(), file=sys.stderr)
        raise SystemExit(1)
    except (RuntimeError, urllib.error.URLError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
