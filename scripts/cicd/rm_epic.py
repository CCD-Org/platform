"""Epik wydania organizacji (RM) -> Done, gdy wszystkie Release zespolow pod nim sa Done.

Wolane przez orkiestrator po udanym deployu PROD; recznie: python rm_epic.py --release CCD-15 [--dry-run]
Release zespolow w statusach z jira.blocked_statuses (np. Rejected) nie licza sie. Workflow Epika RM jest liniowy
(bez przejsc globalnych), wiec Epik idzie do Done krok po kroku, zawsze do przodu wg jira.release.statuses.
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Jira, config, log  # noqa: E402


def order(cfg: dict) -> list:
    rs = cfg["jira"]["release"]["statuses"]
    return [rs["planning"], rs["ready_for_cut"], rs["ready_for_uat"], rs["in_uat"], rs["ready_for_prod"], rs["done"]]


def pending_children(jira, cfg: dict, epic: str):
    """-> ([Release zespolow pod Epikiem, ktore nie sa jeszcze Done, bez odrzuconych], liczba wszystkich)."""
    rs, jc = cfg["jira"]["release"], cfg["jira"]
    children = jira.search(f'parent = "{epic}" AND issuetype = "{rs["issue_type"]}"', "status")
    skip = set(jc.get("blocked_statuses") or [])
    return [f"{c['key']} ({c['fields']['status']['name']})" for c in children
            if c["fields"]["status"]["name"] not in skip | {rs["statuses"]["done"]}], len(children)


def walk_forward(jira, key: str, target: str, steps: list, dry: bool = False) -> list:
    """Przejscia krok po kroku do celu; wybiera dostepne przejscie najdalej do przodu (nie dalej niz cel). -> [statusy]"""
    path, goal = [], steps.index(target)
    for _ in range(len(steps)):
        cur = jira.issue(key, "status")["fields"]["status"]["name"]
        if cur == target:
            return path
        here = steps.index(cur) if cur in steps else -1
        ts = jira.transitions(key)
        best = max((t for t in ts if t["to"]["name"] in steps and here < steps.index(t["to"]["name"]) <= goal),
                   key=lambda t: steps.index(t["to"]["name"]), default=None)
        if not best:
            raise RuntimeError(f"{key}: brak przejscia do przodu z {cur} w strone {target}")
        if dry:
            log(f"[dry-run] {key}: {cur} -> {best['to']['name']}")
            path.append(best["to"]["name"])
            return path
        jira.do_transition(key, best["id"])
        path.append(best["to"]["name"])
    return path


def sync(jira, cfg: dict, release_key: str, dry: bool = False) -> str:
    rel = jira.issue(release_key, "parent")
    epic = ((rel or {}).get("fields") or {}).get("parent", {}) or {}
    if not epic.get("key"):
        return f"{release_key}: brak Epika RM (parent) - pomijam"
    ek = epic["key"]
    pending, total = pending_children(jira, cfg, ek)
    if pending:
        return f"{ek}: czeka na {', '.join(pending)} - bez zmian"
    done = cfg["jira"]["release"]["statuses"]["done"]
    path = walk_forward(jira, ek, done, order(cfg), dry)
    if not path:
        return f"{ek}: juz {done}"
    if not dry:
        jira.comment(ek, f"[platform] Wszystkie Release zespolow ({total}) sa {done} - Epik wydania -> {done} "
                         f"(przejscia: {' -> '.join(path)}).")
    return f"{ek}: -> {' -> '.join(path)}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", required=True, action="append")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    jira, cfg = Jira(), config()
    for k in a.release:
        log(sync(jira, cfg, k, a.dry_run))


if __name__ == "__main__":
    main()
