"""Fake testy kontraktowe: dostawca weryfikuje, ze jego api.json spelnia contracts/<dostawca>.json konsumentow."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, catalog, fail, log  # noqa: E402


def operations(data) -> set:
    ops = (data or {}).get("operations")
    if not isinstance(ops, list):
        raise ValueError("brak listy 'operations'")
    return set(map(str, ops))


def verify_provider(me: str) -> list:
    api_path = Path("api.json")
    provided = operations(json.loads(api_path.read_text(encoding="utf-8"))) if api_path.exists() else set()
    gh, errors = GitHub(), []
    for c in catalog():
        consumer = c["name"]
        if consumer == me:
            continue
        text, _ = gh.get_file(consumer, "component.yaml", "main")
        deps = [d.get("component") for d in ((yaml.safe_load(text) or {}).get("dependsOn") or []) if isinstance(d, dict)] if text else []
        if me not in deps:
            continue
        ctext, _ = gh.get_file(consumer, f"contracts/{me}.json", "main")
        if not ctext:
            log(f"{consumer} zalezy od {me}, ale nie ma contracts/{me}.json - pomijam")
            continue
        missing = operations(json.loads(ctext)) - provided
        if missing:
            errors.append(f"{consumer} wymaga operacji, ktorych {me} nie udostepnia: {', '.join(sorted(missing))}")
        else:
            log(f"kontrakt {consumer} -> {me}: OK")
    return errors


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["verify-provider"])
    ap.add_argument("--repo", required=True)
    a = ap.parse_args()
    errors = verify_provider(a.repo)
    if errors:
        fail("; ".join(errors))
    log("kontrakty OK")


if __name__ == "__main__":
    main()
