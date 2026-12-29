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
from common import (GitHub, Jira, catalog, component_deps, config, fix_versions, key_project, log, run_url,  # noqa: E402
                    topo_sort, version_ge)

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
        if self.is_org_epic(key, itype):
            return self.run_epic(rel, action)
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
            self.sync_rm_epic(key)
            self.refresh_deps(key, kind)

    def refresh_deps(self, key: str, kind: str) -> None:
        """Tabela zaleznosci po akcji: ten Release; po deploy/rollback tez pozostale otwarte (zmienil sie UAT/PROD).
        Przez workflow deps (debounce, cache ETag) - nie zuzywa limitu API w akcji. Nigdy nie przerywa akcji."""
        try:
            if self.dry or not self.jc["release"].get("deps_field"):
                return
            deps_table.dispatch(self.gh, self.cfg, key)
            if kind != "cut":
                deps_table.dispatch(self.gh, self.cfg, "")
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

    # ---------------------------------------------------------------- can-i-deploy / can-i-rollback
    def can_deploy(self, comp: str, ref: str, env: str) -> list:
        """can-i-deploy: zaleznosci komponentu (component.yaml na ref) niespelnione na srodowisku -> [(dostawca, min, jest)]."""
        missing = []
        for prov, minv in component_deps(self.gh, comp, ref):
            have = env_state.version(self.gh, env, prov)
            if not have or have == "none" or not version_ge(have, minv):
                missing.append((prov, minv, have or "brak"))
        return missing

    def can_rollback(self, comp: str, env: str) -> list:
        """can-i-rollback: konsumenci na srodowisku, ktorym po rollbacku zabrakloby wersji -> [(konsument, min, po rollbacku)].
        Zaleznosci konsumenta czytane z jego wdrozonego commita (env-state sha)."""
        cur = env_state.version(self.gh, env, comp)
        prev = (env_state.previous(env_state.history(self.gh, env, comp), cur) or {}).get("version") or "none"
        blocked = []
        for c in catalog():
            name = c["name"]
            st = {} if name == comp else (env_state.read(self.gh, env, name) or {})
            if not st.get("version") or st["version"] == "none":
                continue
            for prov, minv in component_deps(self.gh, name, st.get("sha") or "main"):
                if prov == comp and (prev == "none" or not version_ge(prev, minv)):
                    blocked.append((name, minv, prev))
        return blocked

    @staticmethod
    def fmt_wait(comp: str, missing: list, env: str) -> str:
        """'app-web wymaga app-billing >= 0.1.0 (na uat: brak)'."""
        return f"{comp} wymaga " + ", ".join(f"{p} >= {m} (na {env}: {h})" for p, m, h in missing)

    def rollback_components(self, comps: list, vmap: dict, env: str, key: str) -> list:
        """Rollback komponentow (kolejnosc odwrotna); pomija te, ktore nie maja juz wersji z Release; nie cofa dostawcy,
        ktorego wersji potrzebuje konsument na srodowisku (can-i-rollback). -> [(comp, wynik)]"""
        res = []
        for comp in comps:
            cur = env_state.version(self.gh, env, comp)
            if cur != vmap[comp]["version"]:
                res.append((comp, f"pominiety ({env} ma {cur or 'brak'})"))
                continue
            blocked = self.can_rollback(comp, env)
            if blocked:
                res.append((comp, "czeka: " + "; ".join(f"{c} na {env} wymaga {comp} >= {m} (po rollbacku {p})"
                                                         for c, m, p in blocked)))
                continue
            concl, url = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": "", "release_key": key, "mode": "rollback", "simulate_failure": "false"}, env, key)
            res.append((comp, f"{concl} {url}".strip()))
        return res

    def deploy_components(self, rel, env: str, vmap: dict) -> dict:
        """Deploy w kolejnosci zaleznosci. Komponent bez spelnionych zaleznosci na srodowisku (can-i-deploy) czeka -
        pozostale ida dalej. Nieudany deploy cofa komponenty wdrozone w tym przebiegu.
        -> {"deployed": [...], "waiting": {komponent: [(dostawca, min, jest)]}, "failed": bool}"""
        key = rel["key"]
        labels, res = rel["fields"].get("labels") or [], {"deployed": [], "waiting": {}, "failed": False}
        for comp in self.order(vmap):
            target = vmap[comp]["version"]
            if env_state.version(self.gh, env, comp) == target:
                log(f"{comp}: {env} ma juz v{target}")
                continue
            missing = self.can_deploy(comp, vmap[comp]["branch"], env)
            if missing:
                log(f"czeka (can-i-deploy): {self.fmt_wait(comp, missing, env)}")
                res["waiting"][comp] = missing
                continue
            sim = "true" if f"simulate-failure-{comp}" in labels else "false"
            concl, url = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": target, "release_key": key, "mode": "deploy", "simulate_failure": sim}, env, key)
            if concl != "success":
                rb = self.rollback_components(list(reversed(res["deployed"])), vmap, env, key)
                self.comment(key, f"[platform] Deploy {env.upper()}: {comp} v{target} nieudany ({concl}): {url}\n"
                                  f"{comp}: automatyczny rollback w workflow deploy. Pozostale wdrozone w tym przebiegu: "
                                  f"{', '.join(f'{c} {r}' for c, r in rb) or 'brak'}.\n"
                                  f"Status Release bez zmian - po naprawie nacisnij Deploy ponownie. Run: {run_url()}")
                res["failed"] = True
                return res
            res["deployed"].append(comp)
        return res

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

    def at_target(self, vmap: dict, env: str) -> set:
        return {c for c, v in vmap.items() if env_state.version(self.gh, env, c) == v["version"]}

    @staticmethod
    def issue_complete(key: str, vmap: dict, ready: set) -> bool:
        """Zadanie jest na srodowisku, gdy wszystkie komponenty z jego commitami maja wersje z Release."""
        comps = [c for c, v in vmap.items() if key in (v.get("keys") or [])] or list(vmap)
        return all(c in ready for c in comps)

    def do_deploy(self, rel, env: str):
        """-> wynik deploy_components (None, gdy wstrzymany przed startem). Zadania ida dalej, gdy wszystkie ich
        komponenty sa na srodowisku; Release - gdy caly Release. Czesciowy deploy (can-i-deploy) nie zmienia statusu."""
        key, fv = rel["key"], self.fv(rel)
        vmap = self.vmap(key)
        issues = self.release_issues(key_project(key), fv, vmap)
        if env == "prod":
            ok = {self.jc["ready_for_prod"], self.jc["in_prod"]}
            notready = [f"{i['key']} ({i['fields']['status']['name']})" for i in issues if i["fields"]["status"]["name"] not in ok]
            if notready:
                self.comment(key, f"[platform] Deploy PROD wstrzymany - zadania bez UAT sign-off ({self.jc['ready_for_prod']}): "
                                  f"{', '.join(notready)}")
                return None
        versions = ", ".join(f"{c} v{v['version']}" for c, v in vmap.items())
        self.comment(key, f"[platform] Deploy {env.upper()} start: {versions}. Run: {run_url()}")
        res = self.deploy_components(rel, env, vmap)
        if res["failed"]:
            return res
        ready = self.at_target(vmap, env) if not self.dry else set(vmap) - set(res["waiting"])
        done_issues = [i for i in issues if self.issue_complete(i["key"], vmap, ready)]
        frm, to = (self.jc["ready_for_uat"], self.jc["in_uat"]) if env == "uat" else (self.jc["ready_for_prod"], self.jc["in_prod"])
        moved = self.move_forward(done_issues, frm, to)
        if res["waiting"]:
            waiting = "; ".join(self.fmt_wait(c, m, env) for c, m in res["waiting"].items())
            self.comment(key, f"[platform] Deploy {env.upper()} czesciowy (can-i-deploy). Wdrozone teraz: "
                              f"{', '.join(res['deployed']) or 'brak'}. Czeka: {waiting}.\n"
                              f"Najpierw wdroz wydanie zespolu dostawcy (albo Deploy na Epiku RM - robi to w kolejnosci), "
                              f"potem nacisnij Deploy ponownie. Zadania -> {to}: {', '.join(moved) or 'brak'}. "
                              f"Status Release bez zmian.")
            return res
        if env == "uat":
            self.comment(key, f"[platform] Deploy UAT OK: {versions}. Zadania -> {self.jc['in_uat']}: {', '.join(moved) or 'brak'}.")
            self.transition(key, self.rs["in_uat"])
        else:
            if not self.dry:
                self.jira.release_version(key_project(key), fv)
            self.comment(key, self.evidence(fv, vmap, issues))
            self.transition(key, self.rs["done"])
        return res

    def sync_rm_epic(self, key: str) -> None:
        """Epik wydania (RM) = najmniej zaawansowany Release zespolu (rm_epic.py). Nigdy nie przerywa akcji."""
        try:
            log(rm_epic.sync(self.jira, self.cfg, key, self.dry))
        except Exception as e:  # noqa: BLE001
            log(f"::warning::Epik RM dla {key}: {e}")

    def do_rollback(self, rel, env: str) -> dict:
        """-> {"rolled": [...], "waiting": [...], "failed": [...]}. Czekajacy (can-i-rollback) albo nieudany = status bez zmian."""
        key = rel["key"]
        vmap = self.vmap(key)
        self.comment(key, f"[platform] Rollback {env.upper()} start. Run: {run_url()}")
        res = self.rollback_components(list(reversed(self.order(vmap))), vmap, env, key)
        out = {"rolled": [c for c, r in res if r.startswith("success")],
               "waiting": [c for c, r in res if r.startswith("czeka")],
               "failed": [c for c, r in res if not r.startswith(("success", "pominiety", "czeka"))]}
        summary = ", ".join(f"{c}: {r}" for c, r in res)
        if out["failed"]:
            self.comment(key, f"[platform] Rollback {env.upper()} niepelny ({', '.join(out['failed'])}): {summary}. "
                              f"Status bez zmian - nacisnij Rollback ponownie.")
            return out
        if out["waiting"]:
            self.comment(key, f"[platform] Rollback {env.upper()} czesciowy (can-i-rollback): {summary}.\n"
                              f"Najpierw cofnij wydanie zespolu konsumenta (albo Rollback na Epiku RM - robi to w kolejnosci), "
                              f"potem nacisnij Rollback ponownie. Status bez zmian.")
            return out
        back = self.rs["ready_for_uat"] if env == "uat" else self.rs["ready_for_prod"]
        if env == "prod" and not self.dry:
            self.jira.unrelease_version(key_project(key), self.fv(rel))
        self.comment(key, f"[platform] Rollback {env.upper()} OK: {summary}. Release -> {back} (zadania bez zmian).")
        self.transition(key, back)
        return out

    # ---------------------------------------------------------------- Epik wydania organizacji (RM)
    def is_org_epic(self, key: str, itype: str) -> bool:
        rc = self.jc["release"]
        return itype == rc.get("org_issue_type", "Epic") and key_project(key) == rc.get("org_project", "RM")

    def run_epic(self, epic, action: str) -> None:
        """Deploy / Rollback na Epiku RM = wygoda, nie lockstep: naciska Deploy / Rollback kazdego Release zespolu,
        w przebiegach, az nic sie nie zmienia. Kolejnosc miedzy zespolami wynika z can-i-deploy / can-i-rollback
        (np. app-api -> app-billing -> app-web). Kazdy zespol zachowuje wlasne statusy i rollback; bez cofania innych zespolow."""
        key, rc = epic["key"], self.jc["release"]
        if action not in ("deploy", "rollback"):
            log(f"{key}: akcja {action} na Epiku RM nie jest obslugiwana - pomijam")
            return
        skip = set(self.jc.get("blocked_statuses") or [])
        kids = [c["key"] for c in self.jira.search(f'parent = "{key}" AND issuetype = "{rc["issue_type"]}"', "status")
                if c["fields"]["status"]["name"] not in skip]
        if not kids:
            self.comment(key, f"[platform] {action.capitalize()} na Epiku: brak Release zespolow pod Epikiem.")
            return
        self.comment(key, f"[platform] {action.capitalize()} wydania organizacji: {', '.join(kids)} - przebiegi az do braku "
                          f"postepu; kolejnosc miedzy zespolami wg zaleznosci (can-i-{action}). Run: {run_url()}")
        log_lines = []
        try:
            for n in range(1, 2 * len(kids) + 2):
                progress = False
                for k in kids:
                    rel = self.jira.issue(k, "summary,status,fixVersions,labels,components,issuetype")
                    op = plan(action, rel["fields"]["status"]["name"], self.rs)
                    if not op:
                        continue
                    kind, env = op
                    r = self.do_deploy(rel, env) if kind == "deploy" else self.do_rollback(rel, env)
                    moved = (r or {}).get("deployed") or (r or {}).get("rolled") or []
                    log_lines.append(f"przebieg {n}: {k} {kind} {env} -> {', '.join(moved) or 'nic'}")
                    if (r or {}).get("failed"):
                        log_lines.append(f"przebieg {n}: {k} - blad, zatrzymuje (inne zespoly bez zmian)")
                        raise StopIteration
                    progress = progress or bool(moved)
                if not progress:
                    break
        except StopIteration:
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            log_lines.append(f"blad: {e}")
            if not self.dry:
                raise SystemExit(1)
        finally:
            states = [f"{k} {self.jira.issue(k, 'status')['fields']['status']['name']}" for k in kids]
            self.comment(key, f"[platform] {action.capitalize()} wydania organizacji - koniec.\n" +
                         "\n".join(f"* {line}" for line in log_lines) + f"\nStan: {', '.join(states)}.")
            self.sync_rm_epic(kids[0])
            self.refresh_deps(kids[0], action)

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
