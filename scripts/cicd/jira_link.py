"""Check jira-link: tytul PR musi zawierac klucz istniejacego zadania Story lub Bug, ktore nie jest odrzucone.

Zwolniony jest tylko bot platformy (github.platform_bot_login) - inne boty (np. dependabot) tez potrzebuja zadania.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Jira, config, fail, key_project, keys_in, log, owner_of  # noqa: E402


def evaluate(title: str, author: str, cfg: dict, lookup, project: str = "") -> tuple:
    """Zwraca (skip, errors, ok_lines). lookup(key) -> issue (fields issuetype, status) albo None.
    project = projekt Jira wlasciciela komponentu (catalog.yaml); klucze z innych projektow sa odrzucane."""
    bot = cfg["github"].get("platform_bot_login", "")
    if bot and author == bot:
        return True, [], [f"PR bota platformy ({author}) - pomijam"]
    allowed = cfg["jira"]["allowed_issue_types"]
    blocked = cfg["jira"].get("blocked_statuses") or []
    keys = keys_in(title)
    if not keys:
        return False, [f"Tytul PR musi zawierac klucz zadania ({' lub '.join(allowed)}), np. 'CCD-12 Opis zmiany'"], []
    errors, ok = [], []
    for k in keys:
        if project and key_project(k) != project:
            errors.append(f"{k}: zadanie z projektu {key_project(k)} - komponent nalezy do zespolu {project} (uzyj zadania z {project})")
            continue
        issue = lookup(k)
        if issue is None:
            errors.append(f"{k}: zadanie nie istnieje")
            continue
        itype = issue["fields"]["issuetype"]["name"]
        status = issue["fields"]["status"]["name"]
        if itype not in allowed:
            errors.append(f"{k}: typ {itype} - dozwolone: {', '.join(allowed)}")
        elif status in blocked:
            errors.append(f"{k}: status {status} - zadanie odrzucone, potrzebne aktywne zadanie")
        else:
            ok.append(f"{k}: {itype}, {status} - OK")
    return False, errors, ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", required=True)
    ap.add_argument("--author", default="")
    ap.add_argument("--repo", default="", help="nazwa repo komponentu - klucze musza byc z jego projektu Jira")
    a = ap.parse_args()
    cfg = config()
    bot = cfg["github"].get("platform_bot_login", "")
    jira = None if (bot and a.author == bot) else Jira()
    project = owner_of(a.repo) if a.repo else None
    if a.repo and project is None:
        log(f"::warning::{a.repo} nie jest w catalog.yaml - bez sprawdzenia projektu klucza")
    skip, errors, ok = evaluate(a.title, a.author, cfg, lambda k: jira.issue(k, "issuetype,status"), project or "")
    for line in ok:
        log(line)
    if errors:
        fail("; ".join(errors))


if __name__ == "__main__":
    main()
