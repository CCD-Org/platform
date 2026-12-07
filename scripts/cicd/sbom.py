"""SBOM komponentu (CycloneDX 1.5) z requirements.txt + podatnosci z GitHub Advisory Database.

- bramka (gate.py): vulnerabilities() dla commita, ktory bedzie odciety - wynik od razu, bez czekania na Dependabot
- cut (release-cut.yml): plik SBOM jako asset GitHub Release (+ attestation) i snapshot do dependency graph
  (zasila alerty Dependabot i widok Jira > Development > Vulnerabilities)

    python sbom.py --repo app-api --sha <sha> --ref refs/heads/main --version 0.4.0 --out dist/sbom.cdx.json [--submit]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.parse
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, HttpError  # noqa: E402

MANIFEST = "requirements.txt"
PIN_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?\s*==\s*([^\s;#]+)")
NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)")
SEVERITIES = ("critical", "high", "medium", "low")


def norm(name: str) -> str:
    """Nazwa pakietu wg PEP 503 (PyYAML -> pyyaml)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def packages(text: str):
    """requirements.txt -> ([(nazwa jak w pliku, wersja)], [nieprzypiete nazwy]). Komentarze, opcje (-r, --index-url) pomijane."""
    pinned, loose = [], []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = PIN_RE.match(line)
        if m:
            pinned.append((m.group(1), m.group(2)))
        elif NAME_RE.match(line):
            loose.append(NAME_RE.match(line).group(1))
    return pinned, loose


def purl(name: str, version: str) -> str:
    return f"pkg:pypi/{norm(name)}@{version}"


def cyclonedx(comp: str, version: str, sha: str, pkgs: list) -> dict:
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "metadata": {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "tools": {"components": [{"type": "application", "name": "cicd-platform-sbom"}]},
                     "component": {"type": "application", "bom-ref": comp, "name": comp, "version": version,
                                   "properties": [{"name": "vcs:sha", "value": sha}]}},
        "components": [{"type": "library", "bom-ref": purl(n, v), "name": norm(n), "version": v, "purl": purl(n, v),
                        "scope": "required"} for n, v in pkgs],
        "dependencies": [{"ref": comp, "dependsOn": [purl(n, v) for n, v in pkgs]}],
    }


def advisories(gh: GitHub, name: str, version: str) -> list:
    """Zrecenzowane advisory GitHub dla pip name@version (bez wycofanych). Advisory DB rozroznia wielkosc liter
    i dzieli advisory miedzy pisownie (PyYAML / pyyaml) - pytamy o nazwe z pliku i znormalizowana, bez duplikatow."""
    out, seen = [], set()
    for spelled in dict.fromkeys((name, norm(name))):
        q = urllib.parse.urlencode({"ecosystem": "pip", "affects": f"{spelled}@{version}", "per_page": 100})
        for a in gh.get(f"/advisories?{q}") or []:
            aid = a.get("cve_id") or a.get("ghsa_id")
            if a.get("withdrawn_at") or aid in seen:
                continue
            seen.add(aid)
            out.append({"tool": "SBOM / GitHub Advisory DB", "severity": (a.get("severity") or "").lower(),
                        "id": aid, "title": f"{name} {version}", "where": MANIFEST, "url": a.get("html_url", "")})
    return out


def vulnerabilities(gh: GitHub, repo: str, sha: str):
    """Podatnosci przypietych zaleznosci komponentu na danym commicie. Zwraca (alerty, nieprzypiete)."""
    text, _ = gh.get_file(repo, MANIFEST, sha)
    if not text:
        return [], []
    pinned, loose = packages(text)
    return [a for n, v in pinned for a in advisories(gh, n, v)], loose


def snapshot(repo: str, sha: str, ref: str, version: str, pkgs: list) -> dict:
    """Body dla POST /repos/{o}/{r}/dependency-graph/snapshots."""
    return {
        "version": 0, "sha": sha, "ref": ref,
        "job": {"correlator": f"cicd-platform-sbom-{repo}", "id": f"{repo}-{version}"},
        "detector": {"name": "cicd-platform-sbom", "version": "1.0", "url": "https://github.com/CCD-Org/platform"},
        "scanned": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifests": {MANIFEST: {"name": MANIFEST, "file": {"source_location": MANIFEST},
                                 "resolved": {norm(n): {"package_url": purl(n, v), "relationship": "direct", "scope": "runtime"}
                                              for n, v in pkgs}}},
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--sha", required=True)
    ap.add_argument("--ref", required=True, help="np. refs/heads/main (cut) albo refs/heads/release/0.4 (patch)")
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--submit", action="store_true", help="wyslij snapshot do dependency graph")
    a = ap.parse_args()
    gh = GitHub()
    text, _ = gh.get_file(a.repo, MANIFEST, a.sha)
    pkgs, loose = packages(text or "")
    for n in loose:
        print(f"::warning::{a.repo}: {n} bez przypietej wersji w {MANIFEST} - poza SBOM i skanem podatnosci")
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(cyclonedx(a.repo, a.version, a.sha, pkgs), f, indent=1)
    print(f"SBOM {a.out}: {len(pkgs)} pakietow")
    if a.submit and pkgs:
        try:
            r = gh.req("POST", f"{gh.repo(a.repo)}/dependency-graph/snapshots", snapshot(a.repo, a.sha, a.ref, a.version, pkgs))
            print(f"dependency graph snapshot: {(r or {}).get('result', 'ok')}")
        except HttpError as e:   # SBOM i release nie zaleza od dependency graph
            print(f"::warning::snapshot dependency graph nieudany: HTTP {e.status}")


if __name__ == "__main__":
    main()
