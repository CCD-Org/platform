"""Wyniki testow automatycznych (JUnit XML) -> QMetry: dzienny cykl komponentu (nightly-tests.yml).

    python qmetry_report.py matrix [--only app-api,app-web]       # komponenty z katalogu z projektem QMetry (JSON)
    python qmetry_report.py push --component app-api --reports reports [--date 2026-12-08] [--sha abc] [--dry-run]

Konwencja (jak dotychczasowe przypadki automatyczne):
  przypadek  "AT <komponent> <id testu>"     folder przypadkow "Automated/<komponent>", isAutomated
  cykl       "Daily <komponent> - <data>"     folder cykli "Daily automated/<komponent>", srodowisko CI, build "main"
Cykl dnia nalezy w calosci do tego skryptu: ponowne uruchomienie tego samego dnia nadpisuje wyniki,
przypadki, ktorych nie ma w raporcie (usuniete testy), sa z cyklu odpinane. Klucz: QMETRY_API_KEY (Open API).
Aplikacja Test trends (FRG-4) czyta cykle "Daily ..." i liczy przyrost wzgledem poprzednich dni.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from common import HttpError, catalog, component_project, config, fail, http, log, run_url, set_output

RESULT = {"pass": "Pass", "failure": "Fail", "error": "Fail", "skipped": "Not Executed"}


# ---------- czesc czysta (testy jednostkowe)
def parse_junit(text: str) -> list:
    """JUnit XML (unittest przez junit.py albo node --test-reporter=junit) -> [(id, wynik, komunikat)].
    id: "classname.name"; node (classname "test") -> "<describe> > name" albo samo "name"."""
    out = []

    def walk(el, suites):
        for ch in el:
            if ch.tag == "testsuite":
                name = ch.get("name") or ""
                walk(ch, suites + ([name] if name and name != "tests" else []))
            elif ch.tag == "testcase":
                cls, name = ch.get("classname") or "", ch.get("name") or ""
                tid = f"{cls}.{name}" if cls and cls != "test" else " > ".join([*suites, name])
                outcome, msg = "pass", ""
                for kind in ("failure", "error", "skipped"):
                    sub = ch.find(kind)
                    if sub is not None:
                        outcome, msg = kind, (sub.get("message") or sub.text or "").strip()
                        break
                out.append((tid, outcome, msg))
    root = ET.fromstring(text)
    walk([root] if root.tag == "testsuite" else root, [])
    return out


def merge(results: list) -> dict:
    """id -> (wynik, komunikat); ten sam test w kilku raportach - gorszy wynik wygrywa."""
    rank = {"pass": 0, "skipped": 1, "error": 2, "failure": 2}
    out = {}
    for tid, outcome, msg in results:
        if tid not in out or rank[outcome] > rank[out[tid][0]]:
            out[tid] = (outcome, msg)
    return out


def case_name(comp: str, tid: str) -> str:
    return f"AT {comp} {tid}"[:255]


def cycle_name(comp: str, day: str) -> str:
    return f"Daily {comp} - {day}"


def qmetry_project(comp: str):
    """Id projektu QMetry komponentu (projekt Jira zespolu z katalogu) albo None."""
    entry = next((c for c in catalog() if c["name"] == comp), None)
    if entry is None:
        return None
    return (config().get("qmetry") or {}).get("projects", {}).get(component_project(entry))


def matrix(only: str = "") -> list:
    want = {x.strip() for x in only.split(",") if x.strip()}
    return [c["name"] for c in catalog() if (not want or c["name"] in want) and qmetry_project(c["name"])]


# ---------- QMetry Open API
class QMetry:
    def __init__(self, key: str, dry: bool = False):
        self.base = (config().get("qmetry") or {}).get("api", "https://eu-qtm4j-cloud.qmetry.com/rest/api/latest")
        self.key, self.dry = key, dry

    def call(self, method, path, body=None):
        _, data, _ = http(method, self.base + path, {"apiKey": self.key}, body)
        return data if data is not None else {}

    def write(self, method, path, body, what):
        if self.dry:
            log(f"  [dry] {what}")
            return {"id": -1, "key": "DRY"}
        r = self.call(method, path, body)
        log(f"  + {what}")
        return r.get("data", r) if isinstance(r, dict) else r

    @staticmethod
    def lst(r):
        return r if isinstance(r, list) else (r or {}).get("data", [])

    def folder(self, project, kind, path):
        """Folder po sciezce ("Automated/app-api"), brakujace poziomy tworzone."""
        tree = self.lst(self.call("GET", f"/projects/{project}/{kind}-folders"))
        parent = -1
        for name in path.split("/"):
            node = next((n for n in tree if (n.get("name") or n.get("folderName")) == name), None)
            if node is None:
                r = self.write("POST", f"/projects/{project}/{kind}-folders",
                               {"folderName": name, "parentId": parent, "description": "nightly-tests (platforma)"},
                               f"folder {kind} '{name}'")
                node = {"id": r.get("id"), "children": []}
            parent, tree = node["id"], node.get("children") or []
        return parent

    def search(self, kind, project) -> dict:
        out, start = {}, 0
        while True:
            r = self.call("POST", f"/{kind}/search?startAt={start}&maxResults=100&fields=key,summary,version",
                          {"filter": {"projectId": project}})
            for d in r.get("data", []):
                d.setdefault("versionNo", (d.get("version") or {}).get("versionNo", 1))
                out[d["summary"]] = d
            start += 100
            if start >= r.get("total", 0):
                return out

    def named(self, project, kind, name, desc):
        """Srodowisko / build po nazwie (tworzone, gdy brak)."""
        for x in self.lst(self.call("GET", f"/projects/{project}/{kind}")):
            if x["name"] == name:
                return x["id"]
        if self.dry:
            return -1
        self.call("POST", f"/projects/{project}/{kind}", {"name": name, "description": desc})
        return next(x["id"] for x in self.lst(self.call("GET", f"/projects/{project}/{kind}")) if x["name"] == name)

    def cycle_cases(self, cid) -> dict:
        r = self.call("POST", f"/testcycles/{cid}/testcases/search?maxResults=500&fields=key,id,summary,version,executionResult",
                      {"filter": {}})
        return {c.get("summary"): c for c in r.get("data", [])}


def push(comp: str, reports: Path, day: str, sha: str, dry: bool) -> dict:
    project = qmetry_project(comp)
    if not project:
        fail(f"{comp}: brak projektu QMetry (catalog.yaml jira_project + config.yaml qmetry.projects)")
    results = []
    for f in sorted(reports.glob("*.xml")):
        rows = parse_junit(f.read_text(encoding="utf-8"))
        log(f"{f.name}: {len(rows)} testow")
        results += rows
    tests = merge(results)
    if not tests:
        log(f"{comp}: brak wynikow testow - cykl nie powstaje")
        return {"tests": 0}
    key = os.environ.get("QMETRY_API_KEY")
    if not key and not dry:
        fail("brak QMETRY_API_KEY")
    q = QMetry(key or "", dry)
    run = run_url()
    # przypadki
    tc_folder = q.folder(project, "testcase", f"Automated/{comp}")
    existing = q.search("testcases", project)
    cases, new = {}, []
    for tid in sorted(tests):
        name = case_name(comp, tid)
        if name in existing:
            cases[tid] = existing[name]
            continue
        d = q.write("POST", "/testcases", {
            "projectId": project, "folderId": tc_folder, "summary": name, "isAutomated": True,
            "description": f"Test automatyczny w CI repo {comp} (nightly-tests, JUnit). Pierwsze uruchomienie: {day}.",
            "steps": [{"stepDetails": "Uruchomienie w pipeline CI (nightly-tests)", "testData": tid,
                       "expectedResult": "test zielony"}]}, f"testcase '{name}'")
        d.setdefault("versionNo", 1)
        cases[tid], new = d, new + [tid]
    # cykl dnia
    cy_folder = q.folder(project, "testcycle", f"Daily automated/{comp}")
    cname = cycle_name(comp, day)
    counts = {r: sum(1 for o, _ in tests.values() if RESULT[o] == r) for r in ("Pass", "Fail", "Not Executed")}
    desc = (f"Nocny przebieg testow automatycznych {comp} (main{' @ ' + sha[:7] if sha else ''}). "
            f"Uruchomione: {len(tests)}, Pass {counts['Pass']}, Fail {counts['Fail']}, pominiete {counts['Not Executed']}. "
            f"Nowe przypadki w tym przebiegu: {len(new)}." + (f" Run: {run}" if run else ""))
    cycles = q.search("testcycles", project)
    if cname in cycles:
        cyc = cycles[cname]
        if not dry:
            q.call("PUT", f"/testcycles/{cyc['id']}", {"description": desc})
        log(f"  = testcycle {cyc.get('key')} '{cname}'")
    else:
        cyc = q.write("POST", "/testcycles", {"projectId": project, "folderId": cy_folder, "summary": cname,
                                             "description": desc, "isAutomated": True}, f"testcycle '{cname}'")
    summary = {"component": comp, "cycle": cyc.get("key"), "tests": len(tests), "new": len(new), **counts}
    if dry:
        log(json.dumps(summary))
        return summary
    cid = cyc["id"]
    have = q.cycle_cases(cid)
    wanted = {case_name(comp, t) for t in tests}
    todo = [{"id": c["id"], "versionNo": c.get("versionNo", 1)} for t, c in cases.items() if case_name(comp, t) not in have]
    for i in range(0, len(todo), 50):
        q.write("POST", f"/testcycles/{cid}/testcases", {"testCases": todo[i:i + 50]}, f"{len(todo[i:i + 50])} testcases -> {cyc.get('key')}")
    stale = [{"id": c["id"], "versionNo": (c.get("version") or {}).get("versionNo", 1)} for n, c in have.items() if n not in wanted]
    if stale:
        q.write("DELETE", f"/testcycles/{cid}/testcases", {"testCases": stale}, f"odpiete {len(stale)} (brak w raporcie)")
    res = {x["name"]: x["id"] for x in q.lst(q.call("GET", f"/projects/{project}/execution-results"))}
    env = q.named(project, "environments", "CI", "Pipeline CI (GitHub Actions) - testy automatyczne")
    build = q.named(project, "builds", "main", "Galaz main komponentow (nightly-tests)")
    have = q.cycle_cases(cid)
    for tid, (outcome, msg) in sorted(tests.items()):
        c = have.get(case_name(comp, tid))
        if not c:
            continue
        body = {"executionResultId": res[RESULT[outcome]], "environmentId": env, "buildId": build,
                "comment": (f"{msg[:500]} - " if msg else "") + (f"{sha[:7]} {run}" if run else sha[:7])}
        q.call("PUT", f"/testcycles/{cid}/testcase-executions/{c['testCaseExecutionId']}", body)
    sts = {x["name"]: x["id"] for x in q.lst(q.call("GET", f"/projects/{project}/testcycle-statuses"))}
    d = _dt.date.fromisoformat(day).strftime("%d/%b/%Y")
    upd = {"plannedStartDate": f"{d} 00:00", "plannedEndDate": f"{d} 23:59"}
    if "Done" in sts:
        upd["status"] = sts["Done"]
    q.call("PUT", f"/testcycles/{cid}", upd)
    log(json.dumps(summary))
    return summary


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("matrix")
    m.add_argument("--only", default="")
    p = sub.add_parser("push")
    p.add_argument("--component", required=True)
    p.add_argument("--reports", required=True)
    p.add_argument("--date", default=_dt.datetime.now(_dt.timezone.utc).date().isoformat())
    p.add_argument("--sha", default="")
    p.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "matrix":
        set_output("components", json.dumps(matrix(a.only)))
        return 0
    try:
        s = push(a.component, Path(a.reports), a.date, a.sha, a.dry_run)
    except HttpError as e:
        fail(f"QMetry: {e}")
    if s.get("Fail"):
        print(f"::warning::{a.component}: {s['Fail']} testow nie przeszlo ({s.get('cycle')})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
