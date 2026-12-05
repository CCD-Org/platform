"""Orkiestrator Release: polling Jira -> bramka i cut / deploy UAT / deploy PROD / rollback, statusy i komentarze w Jira."""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_state  # noqa: E402
import gate  # noqa: E402
from common import GitHub, Jira, component_deps, config, fix_versions, jira_project, log, run_url, topo_sort  # noqa: E402

FALLBACK = {"cut": "planning", "uat": "cut", "prod": "in_uat"}


class Orchestrator:
    def __init__(self, dry_run: bool = False):
        self.cfg, self.gh, self.jira, self.dry = config(), GitHub(), Jira(), dry_run
        self.jc = self.cfg["jira"]
        self.rs = self.jc["release"]["statuses"]
        self.timeouts = self.cfg["orchestrator"]["timeout_minutes"]

    def actions(self) -> dict:
        return {self.rs["ready_for_cut"]: "cut", self.rs["deploy_uat"]: "uat", self.rs["ready_for_prod"]: "prod"}

    def run(self, release: str = "") -> None:
        acts = self.actions()
        fields = "summary,status,fixVersions,labels,components"
        if release:
            rels = [self.jira.issue(release, fields)]
        else:
            st = ", ".join(f'"{s}"' for s in acts)
            rels = self.jira.search(f'project = "{jira_project()}" AND issuetype = "{self.jc["release"]["issue_type"]}" '
                                    f'AND status in ({st}) ORDER BY created ASC', fields)
        if not release:
            self.release_done()
        if not rels or rels == [None]:
            log("brak Release do obsluzenia")
            return
        for rel in rels:
            key, status = rel["key"], rel["fields"]["status"]["name"]
            action = acts.get(status)
            if not action:
                log(f"{key}: status {status} - nic do zrobienia")
                continue
            log(f"=== {key} ({status}) -> {action}")
            try:
                getattr(self, "do_" + action)(rel)
            except Exception as e:  # noqa: BLE001 - kazdy blad konczy akcje powrotem statusu
                traceback.print_exc()
                if self.dry:
                    continue
                self.jira.comment(key, f"[platform] Blad akcji *{action}*: {e}\nRun: {run_url()}")
                self.jira.transition_to(key, self.rs[FALLBACK[action]])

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

    def dispatch(self, comp: str, workflow: str, ref: str, inputs: dict, action: str, key: str):
        corr = f"{key}-{action}-{comp}-{int(time.time())}"
        inputs = {k: str(v) for k, v in {**inputs, "correlation_id": corr}.items()}
        if self.dry:
            log(f"[dry-run] dispatch {comp}/{workflow}@{ref} {inputs}")
            return "success", ""
        self.gh.dispatch(comp, workflow, ref, inputs)
        r = self.gh.find_run(comp, workflow, corr)
        log(f"{comp}: {workflow} -> {r.get('html_url')}")
        return self.gh.wait_run(comp, r["id"], int(self.timeouts[action]) * 60)

    def do_cut(self, rel) -> None:
        key = rel["key"]
        rep = gate.evaluate(gate.Ctx(self.gh, self.jira, self.cfg), key)
        self.comment(key, gate.render(rep))
        if rep["blockers"]:
            self.transition(key, self.rs["planning"])
            return
        vmap = gate.read_version_map(self.jira, key)
        for comp, plan in rep["components"].items():
            if plan["mode"] == "none":
                continue
            concl, url = self.dispatch(comp, "release-cut.yml", "main", {
                "mode": plan["mode"], "branch": plan["branch"], "sha": plan["sha"], "version": plan["version"],
                "fv": rep["fv"], "release_key": key}, "cut", key)
            if concl != "success":
                raise RuntimeError(f"release-cut {comp} v{plan['version']}: {concl} {url}")
            if not self.dry and not self.gh.release_by_tag(comp, "v" + plan["version"]):
                raise RuntimeError(f"{comp}: brak GitHub Release v{plan['version']} po release-cut")
            vmap[comp] = {"version": plan["version"], "branch": plan["branch"], "mode": plan["mode"], "run": url}
            if not self.dry:
                gate.write_version_map(self.jira, key, vmap)
        self.transition(key, self.rs["cut"])

    def order(self, vmap: dict) -> list:
        deps = {c: [p for p, _ in component_deps(self.gh, c, v["branch"])] for c, v in vmap.items()}
        return topo_sort(list(vmap), deps)

    def rollback(self, done: list, vmap: dict, env: str, key: str, action: str) -> str:
        res = []
        for comp in reversed(done):
            concl, _ = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": "", "release_key": key, "mode": "rollback", "simulate_failure": "false"}, action, key)
            res.append(f"{comp}: {concl}")
        return ", ".join(res)

    def deploy_release(self, rel, env: str, action: str):
        key = rel["key"]
        vmap = gate.read_version_map(self.jira, key)
        if not vmap:
            raise RuntimeError("brak mapy wersji - Release nie byl odciety (Cut)")
        labels, done = rel["fields"].get("labels") or [], []
        for comp in self.order(vmap):
            target = vmap[comp]["version"]
            if env_state.version(self.gh, env, comp) == target:
                log(f"{comp}: {env} ma juz v{target}")
                continue
            sim = "true" if f"simulate-failure-{comp}" in labels else "false"
            concl, url = self.dispatch(comp, "deploy.yml", vmap[comp]["branch"], {
                "environment": env, "version": target, "release_key": key, "mode": "deploy", "simulate_failure": sim}, action, key)
            if concl != "success":
                rb = self.rollback(done, vmap, env, key, action)
                self.comment(key, f"[platform] Wdrozenie {comp} v{target} na {env.upper()} nieudane ({concl}): {url}\n"
                                  f"{comp}: automatyczny rollback w workflow deploy. Rollback pozostalych: {rb or 'brak'}")
                self.transition(key, self.rs["rolled_back"])
                return None
            done.append(comp)
        return vmap

    def fv_issues(self, fv: str) -> list:
        types = ", ".join(self.jc["allowed_issue_types"])
        return self.jira.search(f'project = "{jira_project()}" AND fixVersion = "{fv}" AND issuetype in ({types})', "summary,status,issuetype")

    def move_issues(self, fv: str, frm: str, to: str) -> list:
        moved = []
        for i in self.fv_issues(fv):
            if i["fields"]["status"]["name"] == frm:
                self.transition(i["key"], to)
                moved.append(i["key"])
        return moved

    def do_uat(self, rel) -> None:
        key, fv = rel["key"], self.fv(rel)
        vmap = self.deploy_release(rel, "uat", "uat")
        if vmap is None:
            return
        moved = self.move_issues(fv, self.jc["ready_for_uat"], self.jc["in_uat"])
        versions = ", ".join(f"{c} v{v['version']}" for c, v in vmap.items())
        self.comment(key, f"[platform] UAT: {versions}. Zadania -> {self.jc['in_uat']}: {', '.join(moved) or 'brak'}. Run: {run_url()}")
        self.transition(key, self.rs["in_uat"])

    def do_prod(self, rel) -> None:
        key, fv = rel["key"], self.fv(rel)
        ok = {self.jc["ready_for_prod"], self.jc["in_prod"]}
        notready = [f"{i['key']} ({i['fields']['status']['name']})" for i in self.fv_issues(fv) if i["fields"]["status"]["name"] not in ok]
        if notready:
            self.comment(key, f"[platform] PROD wstrzymany - zadania bez UAT sign-off ({self.jc['ready_for_prod']}): {', '.join(notready)}")
            self.transition(key, self.rs["in_uat"])
            return
        vmap = self.deploy_release(rel, "prod", "prod")
        if vmap is None:
            return
        self.move_issues(fv, self.jc["ready_for_prod"], self.jc["in_prod"])
        if not self.dry:
            self.jira.release_version(jira_project(), fv)
        self.comment(key, self.evidence(fv, vmap))
        self.transition(key, self.rs["done"])

    def release_done(self) -> None:
        """Done = wydana Fix Version: Release przestawione na Done recznie -> FV oznaczana jako released."""
        jql = (f'project = "{jira_project()}" AND issuetype = "{self.jc["release"]["issue_type"]}" '
               f'AND status = "{self.rs["done"]}" AND fixVersion in unreleasedVersions()')
        for rel in self.jira.search(jql, "fixVersions"):
            for fv in fix_versions(rel):
                log(f"{rel['key']}: status {self.rs['done']} -> wydanie FV {fv}")
                if not self.dry:
                    self.jira.release_version(jira_project(), fv)

    def evidence(self, fv: str, vmap: dict) -> str:
        lines = [f"h3. [platform:evidence] Pakiet dowodowy - {fv}", f"Run orkiestratora: {run_url()}", "",
                 "||Komponent||Wersja||Digest||Wdrozyl||Kiedy||Run||Release||"]
        for comp, v in vmap.items():
            s = env_state.read(self.gh, "prod", comp) or {}
            rel_url = f"https://github.com/{self.gh.owner}/{comp}/releases/tag/v{v['version']}"
            lines.append(f"|{comp}|v{v['version']}|{s.get('digest', '-')}|{s.get('deployedBy', '-')}|{s.get('deployedAt', '-')}|{s.get('run', '-')}|{rel_url}|")
        lines += ["", "*Zadania i historia statusow:*"]
        for i in self.fv_issues(fv):
            f = i["fields"]
            lines.append(f"* {i['key']} ({f['issuetype']['name']}) {f['summary']}")
            for when, who, frm, to in self.jira.status_history(i["key"]):
                lines.append(f"** {when[:16]} {who}: {frm} -> {to}")
        return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", default="")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    Orchestrator(dry_run=a.dry_run).run(a.release)


if __name__ == "__main__":
    main()
