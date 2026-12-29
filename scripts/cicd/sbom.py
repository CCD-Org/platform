"""SBOM komponentu (CycloneDX 1.5) z requirements.txt (pip) i package-lock.json (npm, np. aplikacje Forge)
+ podatnosci z GitHub Advisory Database (przez OSV.dev, zapytania zbiorcze).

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
from common import GitHub, HttpError, http  # noqa: E402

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


# Podatnosci: OSV.dev (zawiera GitHub Advisory DB) - zapytania zbiorcze, do OSV_BATCH pakietow na zapytanie, poza limitem
# API GitHub App platformy (wczesniej 1 zapytanie /advisories na pakiet - aplikacja Forge ma ~700 pakietow npm).
OSV = "https://api.osv.dev/v1"
OSV_ECO = {"pip": "PyPI", "npm": "npm"}
OSV_BATCH = 1000
OSV_SEVERITY = {"moderate": "medium"}


def _osv(method: str, path: str, body=None):
    """Wywolanie OSV.dev; blad sieci/HTTP -> HttpError (bramka pokazuje go jako brak wyniku skanu)."""
    try:
        return http(method, f"{OSV}{path}", body=body)[1] or {}
    except HttpError:
        raise
    except Exception as e:   # noqa: BLE001 - URLError, timeout
        raise HttpError(0, f"OSV.dev niedostepne: {e}", f"{OSV}{path}") from None


def _cve(v: dict) -> str:
    return next((a for a in v.get("aliases") or [] if a.startswith("CVE-")), v.get("id", ""))


def osv_vulnerabilities(pkgs: list) -> list:
    """[(ekosystem, nazwa, wersja, plik)] -> alerty z zrecenzowanych advisory GitHub (GHSA) w OSV.dev, bez wycofanych.
    Jedno advisory = jeden alert na pakiet; id = CVE (jak w Dependabot), inaczej GHSA."""
    pkgs = [_pkg(p) for p in pkgs]
    queries = [{"package": {"ecosystem": OSV_ECO[e], "name": norm(n) if e == "pip" else n}, "version": v} for e, n, v, _ in pkgs]
    hits = {}
    for start in range(0, len(queries), OSV_BATCH):
        res = _osv("POST", "/querybatch", {"queries": queries[start:start + OSV_BATCH]}).get("results") or []
        for i, r in enumerate(res):
            ids = [x["id"] for x in r.get("vulns") or [] if x.get("id", "").startswith("GHSA-")]
            if ids:
                hits[start + i] = ids
    details = {vid: _osv("GET", f"/vulns/{urllib.parse.quote(vid)}") for vid in sorted({i for ids in hits.values() for i in ids})}
    out = []
    for idx, ids in sorted(hits.items()):
        e, n, v, m = pkgs[idx]
        seen = set()
        for vid in ids:
            d = details[vid]
            ds = d.get("database_specific") or {}
            if d.get("withdrawn") or ds.get("github_reviewed") is False:
                continue
            aid = _cve(d)
            if aid in seen:
                continue
            seen.add(aid)
            sev = str(ds.get("severity") or "").lower()
            out.append({"tool": "SBOM / GitHub Advisory DB (OSV.dev)", "severity": OSV_SEVERITY.get(sev, sev), "id": aid,
                        "title": f"{n} {v}", "where": m, "url": f"https://github.com/advisories/{vid}"})
    return out


def vulnerabilities(gh: GitHub, repo: str, sha: str):
    """Podatnosci przypietych zaleznosci komponentu na danym commicie. Zwraca (alerty, nieprzypiete)."""
    pkgs, loose = read(gh, repo, sha)
    return osv_vulnerabilities(pkgs), loose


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
