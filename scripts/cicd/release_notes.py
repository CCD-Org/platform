"""Opis GitHub Release: FV, klucz Release, korelacja, lista commitow od poprzedniego tagu."""
from __future__ import annotations

import argparse
import subprocess


def git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    for n in ("--version", "--sha", "--fv", "--release-key", "--correlation"):
        ap.add_argument(n, default="")
    a = ap.parse_args()
    prev = git("describe", "--tags", "--abbrev=0", "--match", "v*", f"{a.sha}^")
    prev_tag = prev.stdout.strip() if prev.returncode == 0 else ""
    rng = [f"{prev_tag}..{a.sha}"] if prev_tag else ["-n", "50", a.sha]
    commits = git("log", "--format=- %h %s", *rng).stdout.strip()
    print(f"FV: {a.fv}\nRelease (Jira): {a.release_key}\nCorrelation: {a.correlation}\nCommit: {a.sha}\n"
          f"Poprzedni tag: {prev_tag or '-'}\n\nCommity:\n{commits or '- (brak)'}")


if __name__ == "__main__":
    main()
