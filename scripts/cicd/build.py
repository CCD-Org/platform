"""Build artefaktu komponentu (symulacja): dist/<komponent>-<wersja>.tgz + .sha256."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import current_repo_name, fail, now_iso, set_output  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", help="pelna wersja (release-cut)")
    ap.add_argument("--suffix", help="sufiks dla buildow z main, np. main.42")
    ap.add_argument("--out", default="dist")
    a = ap.parse_args()
    name = current_repo_name()
    if a.version:
        version = a.version
    else:
        mm = Path("VERSION").read_text(encoding="utf-8").strip()
        if mm.count(".") != 1:
            fail(f"VERSION musi miec postac MAJOR.MINOR, jest: {mm!r}")
        version = f"{mm}.0" + (f"-{a.suffix}" if a.suffix else "")
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.splitlines()
    files = [f for f in files if f and not f.startswith(".github/")]
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    fname = f"{name}-{version}.tgz"
    path = out / fname
    info = json.dumps({"component": name, "version": version, "sha": sha, "builtAt": now_iso()}, indent=2).encode("utf-8")
    with tarfile.open(path, "w:gz") as tar:
        for f in sorted(files):
            tar.add(f, arcname=f)
        ti = tarfile.TarInfo("BUILD_INFO.json")
        ti.size = len(info)
        tar.addfile(ti, io.BytesIO(info))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    (out / f"{fname}.sha256").write_text(f"{digest}  {fname}\n", encoding="utf-8")
    set_output("version", version)
    set_output("file", fname)
    set_output("digest", "sha256:" + digest)


if __name__ == "__main__":
    main()
