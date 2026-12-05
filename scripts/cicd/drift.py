"""Drift check: czy repo komponentow maja deklarowane rulesets, environments i ustawienia; issue przy odchyleniu."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, HttpError, catalog, config, log  # noqa: E402

RULESETS = ("platform-main", "platform-release")


def check_component(gh: GitHub, comp: str) -> list:
    cfg, problems = config(), []
    r = gh.repo(comp)
    try:
        repo = gh.get(r)
    except HttpError as e:
        return [f"repo niedostepne ({e.status})"]
    if repo.get("private"):
        problems.append("repo prywatne (na GitHub Free rulesets i environments dzialaja tylko w publicznych)")
    if repo.get("allow_merge_commit") or repo.get("allow_rebase_merge") or not repo.get("allow_squash_merge"):
        problems.append("dozwolone metody merge inne niz squash")
    if "platform-component" not in (gh.get(f"{r}/topics") or {}).get("names", []):
        problems.append("brak topicu platform-component")
    names = {x["name"] for x in gh.get(f"{r}/rulesets") or []}
    problems += [f"brak rulesetu {n}" for n in RULESETS if n not in names]
    for env, branches in cfg["environments"].items():
        try:
            e = gh.get(f"{r}/environments/{env}")
        except HttpError:
            problems.append(f"brak environment {env}")
            continue
        pol = gh.get(f"{r}/environments/{env}/deployment-branch-policies") or {}
        have = {p["name"] for p in pol.get("branch_policies", [])}
        problems += [f"{env}: brak reguly galezi {b}" for b in branches if b not in have]
        if env == "prod" and cfg["github"].get("prod_reviewers"):
            if not any(x.get("type") == "required_reviewers" for x in e.get("protection_rules", [])):
                problems.append("prod: brak wymaganych zatwierdzajacych")
    return problems


def main() -> None:
    gh, plat = GitHub(), config()["github"]["platform_repo"]
    open_issues = {i["title"]: i for i in gh.paginate(f"{gh.repo(plat)}/issues?labels=drift&state=open&per_page=100")}
    for c in catalog():
        comp = c["name"]
        problems = check_component(gh, comp)
        title = f"Drift: {comp}"
        if problems:
            body = "Odchylenia od deklaracji platformy:\n" + "\n".join(f"- {p}" for p in problems) + \
                   f"\n\nNaprawa: `python scripts/cicd/onboard.py protect --repo {comp}` (workflow onboard / lokalnie)."
            if title in open_issues:
                gh.comment_issue(plat, open_issues[title]["number"], body)
            else:
                gh.req("POST", f"{gh.repo(plat)}/issues", {"title": title, "body": body, "labels": ["drift"]})
            log(f"{comp}: DRIFT - {'; '.join(problems)}")
        else:
            if title in open_issues:
                gh.comment_issue(plat, open_issues[title]["number"], "Brak odchylen - zamykam.")
                gh.req("PATCH", f"{gh.repo(plat)}/issues/{open_issues[title]['number']}", {"state": "closed"})
            log(f"{comp}: OK")


if __name__ == "__main__":
    main()
