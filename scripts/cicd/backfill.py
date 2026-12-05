"""Backfill komponentow Jira dla starych zadan: zmergowane PR (main, release/*) -> klucze z tytulu/galezi -> komponent."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, Jira, catalog, keys_in, log  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["dry-run", "apply"], default="dry-run")
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--out", default="backfill.csv")
    a = ap.parse_args()
    gh, jira = GitHub(), Jira()
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30 * a.months)).isoformat()
    pairs = {}
    for c in catalog():
        comp = c["name"]
        for pr in gh.paginate(f"{gh.repo(comp)}/pulls?state=closed&per_page=100", limit=2000):
            base = pr["base"]["ref"]
            if not pr.get("merged_at") or pr["merged_at"] < since or not (base == "main" or base.startswith("release/")):
                continue
            for k in keys_in(pr["title"] + " " + pr["head"]["ref"]):
                pairs.setdefault((k, comp), pr["html_url"])
    rows = []
    for (key, comp), url in sorted(pairs.items()):
        issue = jira.issue(key, "components,status")
        if issue is None:
            rows.append([key, comp, "missing", url])
            continue
        has = any(x["name"] == comp for x in issue["fields"].get("components") or [])
        action = "skip" if has else "add"
        if action == "add" and a.mode == "apply":
            jira.add_component(key, comp, notify=False)
            action = "added"
        rows.append([key, comp, action, url])
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["issue", "component", "action", "pr"])
        w.writerows(rows)
    log(f"{a.mode}: {sum(1 for r in rows if r[2] in ('add', 'added'))} do dopisania / dopisane, raport: {a.out}")


if __name__ == "__main__":
    main()
