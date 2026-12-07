"""SBOM komponentu (CycloneDX 1.5) z requirements.txt (pip) i package-lock.json (npm, np. aplikacje Forge)
+ podatnosci z GitHub Advisory Database.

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
NPM_LOCK = "package-lock.json"
MANIFESTS = {MANIFEST: "pip", NPM_LOCK: "npm"}   # plik -> ekosystem Advisory DB
PURL_TYPE = {"pip": "pypi", "npm": "npm"}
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


def packages_npm(text: str) -> list:
    """package-lock.json (lockfileVersion 2/3) -> [(nazwa, wersja)] zaleznosci runtime (bez dev), takze zagniezdzone."""
    data = json.loads(text or "{}")
    out = {}
    for path, meta in (data.get("packages") or {}).items():
        if not path or meta.get("dev") or meta.get("link") or not meta.get("version"):
            continue
        out[(path.rsplit("node_modules/", 1)[-1], meta["version"])] = None
    return sorted(out)


def _pkg(p) -> tuple:
    """(nazwa, wersja) = pip z requirements.txt; pelna postac (ekosystem, nazwa, wersja, plik)."""
    return ("pip", p[0], p[1], MANIFEST) if len(p) == 2 else tuple(p)


def read(gh: GitHub, repo: str, ref: str):
    """Wszystkie manifesty komponentu -> ([(ekosystem, nazwa, wersja, plik)], [nieprzypiete])."""
    pkgs, loose = [], []
    for manifest, eco in MANIFESTS.items():
        text, _ = gh.get_file(repo, manifest, ref)
        if not text:
            continue
        if eco == "npm":
            pkgs += [("npm", n, v, manifest) for n, v in packages_npm(text)]
        else:
            pinned, lo = packages(text)
            pkgs += [("pip", n, v, manifest) for n, v in pinned]
            loose += lo
    return pkgs, loose


def purl(name: str, version: str, eco: str = "pip") -> str:
    if eco == "npm":
        return f"pkg:npm/{urllib.parse.quote(name, safe='/')}@{version}"
    return f"pkg:{PURL_TYPE[eco]}/{norm(name)}@{version}"


def cyclonedx(comp: str, version: str, sha: str, pkgs: list) -> dict:
    pkgs = [_pkg(p) for p in pkgs]
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1, "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "metadata": {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "tools": {"components": [{"type": "application", "name": "cicd-platform-sbom"}]},
                     "component": {"type": "application", "bom-ref": comp, "name": comp, "version": version,
                                   "properties": [{"name": "vcs:sha", "value": sha}]}},
        "components": [{"type": "library", "bom-ref": purl(n, v, e), "name": norm(n) if e == "pip" else n, "version": v,
                        "purl": purl(n, v, e), "scope": "required"} for e, n, v, _ in pkgs],
        "dependencies": [{"ref": comp, "dependsOn": [purl(n, v, e) for e, n, v, _ in pkgs]}],
    }


def advisories(gh: GitHub, name: str, version: str, eco: str = "pip", manifest: str = MANIFEST) -> list:
    """Zrecenzowane advisory GitHub dla pip name@version (bez wycofanych). Advisory DB rozroznia wielkosc liter
    i dzieli advisory miedzy pisownie (PyYAML / pyyaml) - pytamy o nazwe z pliku i znormalizowana, bez duplikatow."""
    out, seen = [], set()
    for spelled in dict.fromkeys((name, norm(name)) if eco == "pip" else (name,)):
        q = urllib.parse.urlencode({"ecosystem": eco, "affects": f"{spelled}@{version}", "per_page": 100})
        for a in gh.get(f"/advisories?{q}") or []:
            aid = a.get("cve_id") or a.get("ghsa_id")
            if a.get("withdrawn_at") or aid in seen:
                continue
            seen.add(aid)
            out.append({"tool": "SBOM / GitHub Advisory DB", "severity": (a.get("severity") or "").lower(),
                        "id": aid, "title": f"{name} {version}", "where": manifest, "url": a.get("html_url", "")})
    return out


def vulnerabilities(gh: GitHub, repo: str, sha: str):
    """Podatnosci przypietych zaleznosci komponentu na danym commicie. Zwraca (alerty, nieprzypiete)."""
    pkgs, loose = read(gh, repo, sha)
    return [a for e, n, v, m in pkgs for a in advisories(gh, n, v, e, m)], loose


def snapshot(repo: str, sha: str, ref: str, version: str, pkgs: list) -> dict:
    """Body dla POST /repos/{o}/{r}/dependency-graph/snapshots."""
    pkgs = [_pkg(p) for p in pkgs]
    return {
        "version": 0, "sha": sha, "ref": ref,
        "job": {"correlator": f"cicd-platform-sbom-{repo}", "id": f"{repo}-{version}"},
        "detector": {"name": "cicd-platform-sbom", "version": "1.0", "url": "https://github.com/CCD-Org/platform"},
        "scanned": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifests": {m: {"name": m, "file": {"source_location": m},
                          "resolved": {(norm(n) if e == "pip" else n): {"package_url": purl(n, v, e), "scope": "runtime",
                                                                         "relationship": "direct" if e == "pip" else "indirect"}
                                       for e, n, v, mm in pkgs if mm == m}}
                      for m in dict.fromkeys(p[3] for p in pkgs)},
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
    pkgs, loose = read(gh, a.repo, a.sha)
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
