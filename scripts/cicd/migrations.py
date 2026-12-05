"""Check migracji (symulacja): nazwy YYYYMMDDHHMM_opis.sql, zmiany destrukcyjne tylko z etykieta contract-phase."""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import fail, log  # noqa: E402

NAME_RE = re.compile(r"^\d{12}_[a-z0-9_]+\.sql$")
DESTRUCTIVE = re.compile(r"\b(DROP|RENAME)\b", re.IGNORECASE)


def changed_files(base: str) -> list:
    r = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], capture_output=True, text=True)
    if r.returncode != 0:
        log(f"::warning::git diff z {base} nieudany - sprawdzam wszystkie migracje")
        return [str(p).replace("\\", "/") for p in Path("migrations").glob("*.sql")]
    return [f for f in r.stdout.splitlines() if f.startswith("migrations/") and f.endswith(".sql")]


def check(labels: list, base: str) -> list:
    if not Path("migrations").exists():
        return []
    files = changed_files(base) if base else [str(p).replace("\\", "/") for p in Path("migrations").glob("*.sql")]
    errors = []
    for f in files:
        p = Path(f)
        if not p.exists():
            continue
        if not NAME_RE.match(p.name):
            errors.append(f"{f}: nazwa musi miec postac YYYYMMDDHHMM_opis.sql")
        if DESTRUCTIVE.search(p.read_text(encoding="utf-8")) and "contract-phase" not in labels:
            errors.append(f"{f}: zmiana destrukcyjna (DROP/RENAME) wymaga etykiety contract-phase (faza contract po expand)")
    return errors


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["check"])
    ap.add_argument("--labels", default="")
    ap.add_argument("--base", default="")
    a = ap.parse_args()
    errors = check([x.strip() for x in a.labels.split(",") if x.strip()], a.base)
    if errors:
        fail("; ".join(errors))
    log("migracje OK")


if __name__ == "__main__":
    main()
