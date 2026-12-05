"""Po odcieciu release/X.Y podbija VERSION na main do X.(Y+1) (commit bota)."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, config, fail, log, parse_semver  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--version", required=True)
    a = ap.parse_args()
    p = parse_semver(a.version)
    if not p:
        fail(f"nieprawidlowa wersja {a.version}")
    cut, new = f"{p[0]}.{p[1]}", f"{p[0]}.{p[1] + 1}"
    gh = GitHub()
    text, sha = gh.get_file(a.repo, "VERSION", "main")
    cur = (text or "").strip()
    if cur != cut:
        log(f"VERSION na main = {cur!r} (nie {cut}) - bez zmian")
        return
    prefix = config()["github"]["bot_commit_prefix"]
    gh.put_file(a.repo, "VERSION", new + "\n", f"{prefix} bump VERSION do {new} po odcieciu release/{cut}", sha=sha)
    log(f"VERSION na main: {cut} -> {new}")


if __name__ == "__main__":
    main()
