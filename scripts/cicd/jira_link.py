"""Check jira-link: tytul PR musi zawierac klucz istniejacego zadania Story lub Bug."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Jira, config, fail, keys_in, log  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--author", default="")
    a = ap.parse_args()
    if a.author.endswith("[bot]"):
        log(f"PR bota ({a.author}) - pomijam")
        return
    allowed = config()["jira"]["allowed_issue_types"]
    keys = keys_in(a.title)
    if not keys:
        fail(f"Tytul PR musi zawierac klucz zadania ({' lub '.join(allowed)}), np. 'CICD-12 Opis zmiany'")
    jira, errors = Jira(), []
    for k in keys:
        issue = jira.issue(k, "issuetype,status")
        if issue is None:
            errors.append(f"{k}: zadanie nie istnieje")
            continue
        itype = issue["fields"]["issuetype"]["name"]
        if itype not in allowed:
            errors.append(f"{k}: typ {itype} - dozwolone: {', '.join(allowed)}")
        else:
            log(f"{k}: {itype}, {issue['fields']['status']['name']} - OK")
    if errors:
        fail("; ".join(errors))


if __name__ == "__main__":
    main()
