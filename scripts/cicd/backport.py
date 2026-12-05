"""Backport: cherry-pick zmergowanego commita z main na release/X.Y (etykieta 'backport release/X.Y') i PR."""
from __future__ import annotations

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, current_repo_name, log  # noqa: E402


def git(*args, check=False) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    log(f"git {' '.join(args)} -> {r.returncode}\n{r.stdout[-1500:]}{r.stderr[-1500:]}")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} nieudany")
    return r


def main() -> None:
    gh, repo = GitHub(), current_repo_name()
    number, title, sha = os.environ["PR_NUMBER"], os.environ["PR_TITLE"], os.environ["MERGE_SHA"]
    targets = [lbl.split(" ", 1)[1].strip() for lbl in os.environ.get("LABELS", "").split(",") if lbl.startswith("backport ")]
    git("config", "user.name", "platform-bot[bot]", check=True)
    git("config", "user.email", "platform-bot[bot]@users.noreply.github.com", check=True)
    for br in targets:
        if gh.branch_sha(repo, br) is None:
            gh.comment_issue(repo, number, f"Backport: galaz `{br}` nie istnieje - pomijam.")
            continue
        new = f"backport/pr-{number}-{br.replace('/', '-')}"
        git("fetch", "origin", br, check=True)
        git("checkout", "-B", new, f"origin/{br}", check=True)
        if git("cherry-pick", "-x", sha).returncode != 0:
            git("cherry-pick", "--abort")
            gh.req("POST", f"{gh.repo(repo)}/issues/{number}/labels", {"labels": ["backport-conflict"]})
            gh.comment_issue(repo, number, (
                f"Backport do `{br}` ma konflikt - zrob go recznie:\n```\ngit fetch origin\n"
                f"git checkout -b {new} origin/{br}\ngit cherry-pick -x {sha}\n# rozwiaz konflikty, git cherry-pick --continue\n"
                f"git push origin {new}\n```\nPR do `{br}` z tytulem: `{title} [backport {br}]`."))
            continue
        git("push", "--force", "origin", new, check=True)
        pr = gh.req("POST", f"{gh.repo(repo)}/pulls", {
            "title": f"{title} [backport {br}]", "head": new, "base": br,
            "body": f"Automatyczny backport #{number} (`{sha[:7]}`) do `{br}` (upstream first)."})
        gh.comment_issue(repo, number, f"Backport do `{br}`: {pr['html_url']}")
        log(f"PR backportu: {pr['html_url']}")


if __name__ == "__main__":
    main()
