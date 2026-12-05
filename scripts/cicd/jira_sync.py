"""Synchronizacja zdarzen GitHub -> Jira: PR otwarty, PR zmergowany (komponent), deploy TEST (Ready for Test)."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, Jira, catalog, config, first_line, keys_in, log  # noqa: E402


def eligible(issue, jc) -> bool:
    """Tylko zadania, ktore moga przejsc przez merge (Story/Bug) - spojnie z checkiem jira-link."""
    return bool(issue) and issue["fields"]["issuetype"]["name"] in jc["allowed_issue_types"]


def pr_opened(a, jira, jc):
    for k in keys_in(a.title):
        issue = jira.issue(k, "issuetype,status")
        if not eligible(issue, jc):
            log(f"{k}: pomijam (brak zadania albo typ spoza {', '.join(jc['allowed_issue_types'])})")
            continue
        if issue["fields"]["status"]["name"] == jc["todo"]:
            jira.transition_to(k, jc["in_progress"])


def pr_merged(a, jira, jc):
    if not (a.base == "main" or a.base.startswith("release/")):
        return
    if a.repo not in [c["name"] for c in catalog()]:
        log(f"::warning::{a.repo} nie jest w catalog.yaml - komponent Jira nie bedzie utworzony (drift)")
        return
    for k in keys_in(a.title):
        jira.add_component(k, a.repo)


def test_deployed(a, jira, jc):
    gh = GitHub()
    commits = gh.compare(a.repo, a.base, a.head) if a.base else [gh.commit(a.repo, a.head)]
    keys = []
    for c in commits:
        for k in keys_in(first_line(c["commit"]["message"])):
            if k not in keys:
                keys.append(k)
    for k in keys:
        issue = jira.issue(k, "issuetype,status")
        if eligible(issue, jc) and issue["fields"]["status"]["name"] in (jc["todo"], jc["in_progress"]):
            try:
                jira.transition_to(k, jc["ready_to_test"])
            except RuntimeError as e:  # workflow nie ma przejscia z tego statusu - deploy TEST nie moze przez to failowac
                log(f"::warning::{e}")
    log(f"zadania we wdrozeniu TEST: {', '.join(keys) or 'brak'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pr-opened")
    p.add_argument("--title", required=True)
    p = sub.add_parser("pr-merged")
    p.add_argument("--title", required=True)
    p.add_argument("--repo", required=True)
    p.add_argument("--base", required=True)
    p = sub.add_parser("test-deployed")
    p.add_argument("--repo", required=True)
    p.add_argument("--base", default="")
    p.add_argument("--head", required=True)
    a = ap.parse_args()
    jira, jc = Jira(), config()["jira"]
    {"pr-opened": pr_opened, "pr-merged": pr_merged, "test-deployed": test_deployed}[a.cmd](a, jira, jc)


if __name__ == "__main__":
    main()
