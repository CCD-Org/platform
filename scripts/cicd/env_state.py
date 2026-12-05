"""Stan srodowisk (repo env-state): odczyt, zapis z historia, poprzednia wersja do rollbacku."""
from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, HttpError, config, log  # noqa: E402


def _repo() -> str:
    return config()["github"]["env_state_repo"]


def read(gh: GitHub, env: str, comp: str):
    text, _ = gh.get_file(_repo(), f"{env}/{comp}.json", "main")
    return json.loads(text) if text else None


def version(gh: GitHub, env: str, comp: str):
    return (read(gh, env, comp) or {}).get("version")


def history(gh: GitHub, env: str, comp: str) -> list:
    text, _ = gh.get_file(_repo(), f"history/{env}/{comp}.jsonl", "main")
    return [json.loads(line) for line in (text or "").splitlines() if line.strip()]


def write(gh: GitHub, env: str, comp: str, record: dict, kind: str) -> None:
    repo = _repo()
    for attempt in range(6):
        try:
            _, sha = gh.get_file(repo, f"{env}/{comp}.json", "main")
            gh.put_file(repo, f"{env}/{comp}.json", json.dumps(record, indent=2, ensure_ascii=False) + "\n",
                        f"[platform] {env}/{comp}: {kind} {record.get('version')}", sha=sha)
            htext, hsha = gh.get_file(repo, f"history/{env}/{comp}.jsonl", "main")
            line = json.dumps({**record, "type": kind}, ensure_ascii=False)
            gh.put_file(repo, f"history/{env}/{comp}.jsonl", (htext or "") + line + "\n",
                        f"[platform] history {env}/{comp}: {kind} {record.get('version')}", sha=hsha)
            return
        except HttpError as e:
            if e.status in (409, 422) and attempt < 5:
                log(f"konflikt zapisu env-state ({e.status}), ponawiam")
                time.sleep(2 + attempt * 2)
                continue
            raise


def previous(hist: list, current_version):
    """Ostatni wpis historii z inna wersja niz biezaca (cel rollbacku)."""
    for entry in reversed(hist):
        v = entry.get("version")
        if v and v != "none" and v != current_version:
            return entry
    return None
