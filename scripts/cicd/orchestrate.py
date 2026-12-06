"""Orkiestrator Release, uruchamiany zdarzeniem z Jira (automation): akcja + klucz Release.

  cut      : Release w Ready for Cut      -> bramka gotowosci, release/*, tagi, artefakty -> Ready for UAT Deployment
  deploy   : Ready for UAT Deployment     -> wdrozenie UAT  -> In UAT Test   (zadania komponentow -> In UAT Test)
             Ready for PROD               -> wdrozenie PROD -> Done          (zadania -> Done, FV released, evidence)
  rollback : In UAT Test                  -> UAT do poprzednich wersji -> Ready for UAT Deployment
             Done                         -> PROD do poprzednich wersji -> Ready for PROD (FV z powrotem unreleased)

Status Release opisuje tylko stan; akcje sa idempotentne: decyzja wynika ze statusu w chwili startu,
komponenty juz w docelowej wersji sa pomijane. Nieudany deploy cofa komponenty wdrozone w tym przebiegu,
status Release sie nie zmienia (przycisk Deploy mozna nacisnac ponownie). Zadania tylko do przodu.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deps_table  # noqa: E402
import env_state  # noqa: E402
import gate  # noqa: E402
import rm_epic  # noqa: E402
from common import GitHub, Jira, component_deps, config, fix_versions, key_project, log, run_url, topo_sort  # noqa: E402

ACTIONS = ("cut", "deploy", "rollback")


def plan(action: str, status: str, rs: dict):
    """(akcja, status Release) -> (operacja, srodowisko) albo None = nic do zrobienia."""
    table = {
        ("cut", rs["ready_for_cut"]): ("cut", ""),
        ("deploy", rs["ready_for_uat"]): ("deploy", "uat"),
        ("deploy", rs["ready_for_prod"]): ("deploy", "prod"),
        ("rollback", rs["in_uat"]): ("rollback", "uat"),
        ("rollback", rs["done"]): ("rollback", "prod"),
    }
    return table.get((action, status))


def allowed_statuses(action: str, rs: dict) -> list:
    return [s for (a, s) in [("cut", rs["ready_for_cut"]), ("deploy", rs["ready_for_uat"]), ("deploy", rs["ready_for_prod"]),
                             ("rollback", rs["in_uat"]), ("rollback", rs["done"])] if a == action]


def component_keys(vmap: dict) -> list:
    """Klucze zadan z commitow komponentow Release (z mapy wersji); [] gdy mapa ich nie zawiera (starsze odciecia)."""
    keys = []
    for v in vmap.values():
        for k in v.get("keys") or []:
            if k not in keys:
                keys.append(k)
    return keys


class Orchestrator:
    def __init__(self, dry_run: bool = False):
        self.cfg, self.gh, self.jira, self.dry = config(), GitHub(), Jira(), dry_run
        self.jc = self.cfg["jira"]
        self.rs = self.jc["release"]["statuses"]
        self.timeouts = self.cfg["orchestrator"]["timeout_minutes"]

    def run(self, key: str, action: str) -> None:
        rel = self.jira.issue(key, "summary,status,fixVersions,labels,components,issuetype")
        if rel is None:
            raise SystemExit(f"{key}: nie ma takiego zadania")
        itype = rel["fields"]["issuetype"]["name"]
        if itype != self.jc["release"]["issue_type"]:
            log(f"{key}: typ {itype}, nie {self.jc['release']['issue_type']} - pomijam")
            return
        status = rel["fields"]["status"]["name"]
        op = plan(action, status, self.rs)
        if not op:
            msg = (f"[platform] {action.capitalize()}: nic do zrobienia w statusie *{status}* "
                   f"(dziala w: {', '.join(allowed_statuses(action, self.rs))}).")
            log(msg)
            if action != "cut":   # cut startuje tylko z przejscia do Ready for Cut - bez szumu
                self.comment(key, msg)
            return
        kind, env = op
        log(f"=== {key} ({status}) -> {kind} {env}")
        try:
            if kind == "cut":
                self.do_cut(rel)
            elif kind == "deploy":
                self.do_deploy(rel, env)
            else:
                self.do_rollback(rel, env)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            if self.dry:
                return
            self.jira.comment(key, f"[platform] Blad akcji *{kind} {env}*: {e}\nRun: {run_url()}")
            if kind == "cut":   # zostawienie w Ready for Cut nic nie da - decyzja wraca do Planning
                self.jira.transition_to(key, self.rs["planning"])
            raise SystemExit(1)
        finally:
            self.refresh_deps(key, kind)

    def refresh_deps(self, key: str, kind: str) -> None:
        """Tabela zaleznosci po akcji: ten Release; po deploy/rollback tez pozostale otwarte (zmienil sie UAT/PROD).
        Nigdy nie przerywa akcji."""
        try:
            if self.dry or not self.jc["release"].get("deps_field"):
                return
            others = deps_table.open_releases(self.jira, self.cfg, skip=[key]) if kind != "cut" else []
            deps_table.refresh_safe(gate.Ctx(self.gh, self.jira, self.cfg), [key] + others)
        except Exception as e:  # noqa: BLE001
            log(f"::warning::tabela zaleznosci: {e}")

    def comment(self, key: str, text: str) -> None:
        if self.dry:
            log(f"[dry-run] komentarz {key}:\n{text}")
        else:
            self.jira.comment(key, text)

    def transition(self, key: str, status: str) -> None:
        if self.dry:
            log(f"[dry-run] {key} -> {status}")
        else:
            self.jira.transition_to(key, status)

    def fv(self, rel) -> str:
        fvs = fix_versions(rel)
        if len(fvs) != 1:
            raise RuntimeError(f"Release musi miec dokladnie jedna Fix Version (ma: {fvs or 'brak'})")
        return fvs[0]

    def dispatch(self, comp: str, workflow: str, ref: str, inputs: dict, timeout_key: str, key: str):
        corr = f"{key}-{timeout_key}-{comp}-{int(time.time())}"
        inputs = {k: str(v) for k, v in {**inputs, "correlation_id": corr}.items()}
        if self.dry:
            log(f"[dry-run] dispatch {comp}/{workflow}@{ref} {inputs}")
            return "success", ""
        self.gh.dispatch(comp, workflow, ref, inputs)
        r = self.gh.find_run(comp, workflow, corr)
        log(f"{comp}: {workflow} -> {r.get('html_url')}")
        return self.gh.wait_run(comp, r["id"], int(self.timeouts[timeout_key]) * 60)

    # ---------------------------------------------------------------- cut
    def do_cut(self, rel) -> None:
        key = rel["key"]
        rep = gate.evaluate(gate.Ctx(self.gh, self.jira, self.cfg), key)
        self.comment(key, gate.render(rep))
        if rep["blockers"]:
            self.transition(key, self.rs["planning"])
            return
        vmap = gate.read_version_map(self.jira, key)
        for comp, p in rep["components"].items():
            if p["mode"] == "none":
                continue
            concl, url = self.dispatch(comp, "release-cut.yml", "main", {
                "mode": p["mode"], "branch": p["branch"], "sha": p["sha"], "version": p["version"],
                "fv": rep["fv"], "release_key": key}, "cut", key)
            if concl != "success":
                raise RuntimeError(f"release-cut {comp} v{p['version']}: {concl} {url}")
            if not self.dry and not self.gh.release_by_tag(comp, "v" + p["version"]):
                raise RuntimeError(f"{comp}: brak GitHub Release v{p['version']} po release-cut")
            keys = list(dict.fromkeys((vmap.get(comp) or {}).get("keys", []) + p.get("keys", [])))
            vmap[comp] = {"version": p["version"], "branch": p["branch"], "mode": p["mode"], "run": url, "keys": keys}
            if not self.dry:
                gate.write_version_map(self.jira, key, vmap)
        self.transition(key, self.rs["ready_for_uat"])

    # ---------------------------------------------------------------- deploy / rollback
    def order(self, vmap: dict) -> list:
        deps = {c: [p for p, _ in component_deps(self.gh, c, v["branch"])] for c, v in vmap.items()}
        return topo_sort(list(vmap), deps)

    def vmap(self, key: str) -> dict:
        vmap = gate.read_version_map(self.jira, key)
        if not vmap:
            raise RuntimeError("brak mapy wersji - Release nie byl odciety")
        return vmap

    def rollback_components(self, comps: list, vmap: dict, env: str, key: str) -> list:
        """Rollback komponentow (kolejnosc odwrotna); pomija te, ktore nie maja juz wersji z Release. -> [(comp, wynik)]"""
        res = []
        for comp in comps:
            cur = env_state.version(self.gh, env, comp)
            if cur != vmap[comp]["version"]:
                res.append((comp, f"pominiety ({env} ma {cur or 'brak'})"))
                continue
            concl, url = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": "", "release_key": key, "mode": "rollback", "simulate_failure": "false"}, env, key)
            res.append((comp, f"{concl} {url}".strip()))
        return res

    def deploy_components(self, rel, env: str, vmap: dict) -> bool:
        key = rel["key"]
        labels, done = rel["fields"].get("labels") or [], []
        for comp in self.order(vmap):
            target = vmap[comp]["version"]
            if env_state.version(self.gh, env, comp) == target:
                log(f"{comp}: {env} ma juz v{target}")
                continue
            sim = "true" if f"simulate-failure-{comp}" in labels else "false"
            concl, url = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": target, "release_key": key, "mode": "deploy", "simulate_failure": sim}, env, key)
            if concl != "success":
                rb = self.rollback_components(list(reversed(done)), vmap, env, key)
                self.comment(key, f"[platform] Deploy {env.upper()}: {comp} v{target} nieudany ({concl}): {url}\n"
                                  f"{comp}: automatyczny rollback w workflow deploy. Pozostale wdrozone w tym przebiegu: "
                                  f"{', '.join(f'{c} {r}' for c, r in rb) or 'brak'}.\n"
                                  f"Status Release bez zmian - po naprawie nacisnij Deploy ponownie. Run: {run_url()}")
                return False
            done.append(comp)
        return True

    def fv_issues(self, project: str, fv: str) -> list:
        """Zadania FV w projekcie Release (ta sama nazwa FV istnieje w kazdym projekcie zespolu)."""
        types = ", ".join(self.jc["allowed_issue_types"])
        return self.jira.search(f'project = "{project}" AND fixVersion = "{fv}" AND issuetype in ({types})', "summary,status,issuetype")

    def release_issues(self, project: str, fv: str, vmap: dict) -> list:
        """Zadania wydania: z commitow komponentow (mapa wersji); dla starszych map - wszystkie z Fix Version."""
        keys = component_keys(vmap)
        issues = self.fv_issues(project, fv)
        return [i for i in issues if i["key"] in keys] if keys else issues

    def move_forward(self, issues: list, frm: str, to: str) -> list:
        moved = []
        for i in issues:
            if i["fields"]["status"]["name"] == frm:
                self.transition(i["key"], to)
                moved.append(i["key"])
        return moved

    def do_deploy(self, rel, env: str) -> None:
        key, fv = rel["key"], self.fv(rel)
        vmap = self.vmap(key)
        issues = self.release_issues(key_project(key), fv, vmap)
        if env == "prod":
            ok = {self.jc["ready_for_prod"], self.jc["in_prod"]}
            notready = [f"{i['key']} ({i['fields']['status']['name']})" for i in issues if i["fields"]["status"]["name"] not in ok]
            if notready:
                self.comment(key, f"[platform] Deploy PROD wstrzymany - zadania bez UAT sign-off ({self.jc['ready_for_prod']}): "
                                  f"{', '.join(notready)}")
                return
        versions = ", ".join(f"{c} v{v['version']}" for c, v in vmap.items())
        self.comment(key, f"[platform] Deploy {env.upper()} start: {versions}. Run: {run_url()}")
        if not self.deploy_components(rel, env, vmap):
            return
        if env == "uat":
            moved = self.move_forward(issues, self.jc["ready_for_uat"], self.jc["in_uat"])
            self.comment(key, f"[platform] Deploy UAT OK: {versions}. Zadania -> {self.jc['in_uat']}: {', '.join(moved) or 'brak'}.")
            self.transition(key, self.rs["in_uat"])
        else:
            self.move_forward(issues, self.jc["ready_for_prod"], self.jc["in_prod"])
            if not self.dry:
                self.jira.release_version(key_project(key), fv)
            self.comment(key, self.evidence(fv, vmap, issues))
            self.transition(key, self.rs["done"])
            self.sync_rm_epic(key)

    def sync_rm_epic(self, key: str) -> None:
        """Epik wydania (RM) -> Done, gdy wszystkie Release zespolow pod nim sa Done. Nigdy nie przerywa akcji."""
        try:
            log(rm_epic.sync(self.jira, self.cfg, key, self.dry))
        except Exception as e:  # noqa: BLE001
            log(f"::warning::Epik RM dla {key}: {e}")

    def do_rollback(self, rel, env: str) -> None:
        key = rel["key"]
        vmap = self.vmap(key)
        self.comment(key, f"[platform] Rollback {env.upper()} start. Run: {run_url()}")
        res = self.rollback_components(list(reversed(self.order(vmap))), vmap, env, key)
        failed = [c for c, r in res if not (r.startswith("success") or r.startswith("pominiety"))]
        summary = ", ".join(f"{c}: {r}" for c, r in res)
        if failed:
            self.comment(key, f"[platform] Rollback {env.upper()} niepelny ({', '.join(failed)}): {summary}. "
                              f"Status bez zmian - nacisnij Rollback ponownie.")
            return
        back = self.rs["ready_for_uat"] if env == "uat" else self.rs["ready_for_prod"]
        if env == "prod" and not self.dry:
            self.jira.unrelease_version(key_project(key), self.fv(rel))
        self.comment(key, f"[platform] Rollback {env.upper()} OK: {summary}. Release -> {back} (zadania bez zmian).")
        self.transition(key, back)

    def evidence(self, fv: str, vmap: dict, issues: list) -> str:
        lines = [f"h3. [platform:evidence] Pakiet dowodowy - {fv}", f"Run orkiestratora: {run_url()}", "",
                 "||Komponent||Wersja||Digest||Wdrozyl||Kiedy||Run||Release||"]
        for comp, v in vmap.items():
            s = env_state.read(self.gh, "prod", comp) or {}
            rel_url = f"https://github.com/{self.gh.owner}/{comp}/releases/tag/v{v['version']}"
            lines.append(f"|{comp}|v{v['version']}|{s.get('digest', '-')}|{s.get('deployedBy', '-')}|{s.get('deployedAt', '-')}|{s.get('run', '-')}|{rel_url}|")
        lines += ["", "*Zadania i historia statusow:*"]
        for i in issues:
            f = i["fields"]
            lines.append(f"* {i['key']} ({f['issuetype']['name']}) {f['summary']}")
            for when, who, frm, to in self.jira.status_history(i["key"]):
                lines.append(f"** {when[:16]} {who}: {frm} -> {to}")
        return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", required=True)
    ap.add_argument("--action", required=True, choices=ACTIONS)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    Orchestrator(dry_run=a.dry_run).run(a.release, a.action)


if __name__ == "__main__":
    main()
