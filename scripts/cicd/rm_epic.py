"""Epik wydania organizacji (RM) = status najmniej zaawansowanego Release zespolu pod nim (od odciecia).

  wszystkie Release w Ready for Cut (lub dalej)  -> Ready for Cut
  wszystkie Release odciete, ktorys czeka na UAT -> Ready for UAT Deployment
  wszystkie na UAT                               -> In UAT Test
  wszystkie po UAT sign-off                      -> Ready for PROD
  wszystkie na PROD                              -> Done
Epik tylko sledzi zespoly - nic nie odcina ani nie wdraza (odciecie = decyzja kazdego zespolu na jego Release).
Epik nigdy nie wraca do Planning: Planning ustawia RM/PO, a przejscie do Planning uruchamia regule tworzaca
Fix Versions (np. odciecie zespolu zablokowane -> Release wraca do Planning, Epik zostaje w Ready for Cut).
Rollback cofa tez Epik (pokazuje prawde), najwyzej do Ready for Cut.
Release zespolow w statusach z jira.blocked_statuses (np. Rejected) nie licza sie.

Wolane przez orkiestrator po kazdej akcji; recznie: python rm_epic.py --release CCD-15 [--dry-run]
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


def children(jira, cfg: dict, epic: str) -> list:
    """[(klucz, status)] Release zespolow pod Epikiem, bez odrzuconych."""
    rs, skip = cfg["jira"]["release"], set(cfg["jira"].get("blocked_statuses") or [])
    found = jira.search(f'parent = "{epic}" AND issuetype = "{rs["issue_type"]}"', "status")
    return [(c["key"], c["fields"]["status"]["name"]) for c in found if c["fields"]["status"]["name"] not in skip]


def target_status(kids: list, steps: list):
    """Najmniej zaawansowany status (None, gdy brak Release albo nieznany status)."""
    if not kids or any(s not in steps for _, s in kids):
        return None
    return min((s for _, s in kids), key=steps.index)


def move_to(jira, key: str, target: str, steps: list, dry: bool = False) -> list:
    """Do celu (w przod albo w tyl): bezposrednie przejscie, a bez niego krok najblizej celu po wlasciwej stronie."""
    path = []
    for _ in range(len(steps)):
        cur = jira.issue(key, "status")["fields"]["status"]["name"]
        if cur == target:
            return path
        here, goal = (steps.index(cur) if cur in steps else -1), steps.index(target)
        lo, hi = sorted((here, goal))
        ts = [t for t in jira.transitions(key) if t["to"]["name"] in steps and t["to"]["name"] != cur
              and lo <= steps.index(t["to"]["name"]) <= hi]
        if not ts:
            raise RuntimeError(f"{key}: brak przejscia z {cur} w strone {target}")
        best = min(ts, key=lambda t: abs(goal - steps.index(t["to"]["name"])))
        if dry:
            log(f"[dry-run] {key}: {cur} -> {best['to']['name']}")
            return path + [best["to"]["name"]]
        jira.do_transition(key, best["id"])
        path.append(best["to"]["name"])
    return path


def sync(jira, cfg: dict, release_key: str, dry: bool = False) -> str:
    rel = jira.issue(release_key, "parent")
    ek = (((rel or {}).get("fields") or {}).get("parent") or {}).get("key")
    if not ek:
        return f"{release_key}: brak Epika RM (parent) - pomijam"
    steps, rs = order(cfg), cfg["jira"]["release"]["statuses"]
    kids = children(jira, cfg, ek)
    target = target_status(kids, steps)
    summary = ", ".join(f"{k} {s}" for k, s in kids) or "brak"
    if target is None:
        return f"{ek}: nie da sie wyznaczyc statusu (Release: {summary}) - bez zmian"
    if target == rs["planning"]:
        return f"{ek}: nie wszystkie zespoly w {rs['ready_for_cut']} ({summary}) - bez zmian (Epik nie wraca do Planning)"
    path = move_to(jira, ek, target, steps, dry)
    if not path:
        return f"{ek}: juz {target} ({summary})"
    if not dry:
        jira.comment(ek, f"[platform] Epik wydania -> {target} (najmniej zaawansowany Release zespolu). Release: {summary}.")
    return f"{ek}: -> {' -> '.join(path)} ({summary})"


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
