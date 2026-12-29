"""Tabela zaleznosci wydania: pole "Zaleznosci" na Release (config: jira.release.deps_field).

Zrodla (nic recznie): component.yaml (dependsOn/minVersion), env-state (UAT/PROD), mapa wersji Release
(po odcieciu) albo bramka na main (szkic przed odcieciem). Zadania dostawcy jako [KLUCZ] - Jira renderuje
je z aktualnym statusem. Odswiezanie: orkiestrator (cut/deploy/rollback), push do main komponentu, workflow deps.

  python deps_table.py --release CCD-11          # jeden Release
  python deps_table.py --open                    # wszystkie otwarte Release w projektach z katalogu
  python deps_table.py --release CCD-11 --print  # tylko pokaz (bez zapisu)
"""
from __future__ import annotations

import argparse
import os
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_state  # noqa: E402
import gate  # noqa: E402
from common import (GitHub, Jira, catalog, component_deps, component_project, config, fix_versions,  # noqa: E402
                    key_project, log, now_iso, topo_sort, version_ge)

OK, WAIT, BAD, NONE = "(/)", "(!)", "(x)", "-"


def satisfied(version, minv: str) -> bool:
    return bool(version) and version != "none" and version_ge(version, minv)


def release_components(ctx: gate.Ctx, key: str):
    """-> (zrodlo, {komponent: {version, ref, keys, bad, security}}); bad = {klucz: opis} dla zadan, ktore blokuja (tylko szkic);
    security = gate.security_findings (po odcieciu - dla galezi release/*)."""
    vmap = gate.read_version_map(ctx.jira, key)
    if vmap:
        return "mapa wersji", {c: {"version": v["version"], "ref": v["branch"], "keys": list(v.get("keys") or []), "bad": {},
                                   "security": gate.security_findings(ctx, c, {"mode": "patch", "branch": v["branch"],
                                                                               "sha": v["branch"]})}
                               for c, v in vmap.items()}
    rep = gate.evaluate(ctx, key)
    comps = {}
    for c, p in rep["components"].items():
        bad = {b["key"]: b["detail"] for b in rep["blockers"] if b["component"] == c and b["key"]}
        comps[c] = {"version": p["version"], "ref": p["sha"] or "main", "keys": list(p.get("keys") or []), "bad": bad,
                    "security": rep.get("security", {}).get(c)}
    return "szkic z main (przed odcieciem)", comps


def provider_candidates(ctx: gate.Ctx, prov: str, fv: str) -> dict:
    """Dostawca poza wydaniem i niespelniony: zadania z jego main od ostatniej galezi release (z ocena bramki).
    -> {"keys": [...], "bad": {klucz: opis}}"""
    gh = ctx.gh
    branches = sorted([b for b in gh.branches(prov, "release/") if gate.branch_ver(b)], key=gate.branch_ver, reverse=True)
    items = gate.scan(ctx, gh.compare(prov, branches[0], "main") if branches else gh.commits(prov, "main"))
    text = gh.get_file(prov, "flags.yaml", "main")[0]
    flags = (yaml.safe_load(text) if text else {}) or {}
    keys, bad = [], {}
    for it in items:
        for k in it["keys"]:
            if k in keys:
                continue
            keys.append(k)
            kind, detail = gate.classify(ctx.issue(k), fv, ctx.cfg, flags)
            if kind not in gate.OK_KINDS:
                bad[k] = detail
    return {"keys": keys, "bad": bad}


def task_cell(keys: list, bad: dict) -> str:
    if not keys:
        return NONE
    return ", ".join(f"[{k}] {BAD} {bad[k]}" if k in bad else f"[{k}]" for k in keys)


def dep_row(ctx: gate.Ctx, comps: dict, fv: str, owners: dict, project: str, prov: str, minv: str, env: dict,
            release_key: str = None) -> dict:
    """Jedna zaleznosc konsument -> dostawca: gdzie jest dostawca, jakie zadania go niosa, stan."""
    in_rel = comps.get(prov)
    uat, prod = env["uat"].get(prov), env["prod"].get(prov)
    tasks = {"keys": [], "bad": {}}
    sk = sv = None
    if release_key and not in_rel and not satisfied(prod, minv):
        sk, sv, skeys = gate.sibling_version(ctx, release_key, prov, fv)
    if satisfied(prod, minv):
        state = f"{OK} spelnione na PROD ({prod})"
    elif in_rel and satisfied(in_rel["version"], minv):
        tasks = in_rel
        if in_rel["bad"]:
            state = f"{BAD} dostawca w wydaniu, ale jego zadania blokuja odciecie"
        else:
            state = f"{WAIT} spelnione przez to wydanie - {prov} wdrazany wczesniej"
    elif sv and satisfied(sv, minv):
        tasks = {"keys": skeys, "bad": {}} if skeys is not None else provider_candidates(ctx, prov, fv)
        state = (f"{WAIT} spelnione przez wydanie {sk} ({prov} {sv}) - wdrozy sie po nim "
                 f"(can-i-deploy; Deploy na Epiku RM robi to w kolejnosci)")
    elif satisfied(uat, minv):
        state = f"{WAIT} spelnione na UAT ({uat}); przed PROD potrzebny {prov} >= {minv} na PROD (inne wydanie)"
    else:
        tasks = provider_candidates(ctx, prov, fv)
        state = f"{BAD} niespelnione - brak {prov} >= {minv} w wydaniu i na UAT (bramka zablokuje odciecie)"
    team = owners.get(prov)
    where = f"w wydaniu: {in_rel['version'] if in_rel else (f'{sv} ({sk})' if sv else '-')} / UAT: {uat or '-'} / PROD: {prod or '-'}"
    if team and team != project:
        where += f" (zespol {team})"
    return {"requires": f"{prov} >= {minv}", "where": where, "tasks": task_cell(tasks["keys"], tasks["bad"]), "state": state}


def build(ctx: gate.Ctx, key: str) -> dict:
    rel = ctx.jira.issue(key)
    if rel is None:
        raise RuntimeError(f"Release {key} nie istnieje")
    fvs = fix_versions(rel)
    fv = fvs[0] if len(fvs) == 1 else ""
    project = key_project(key)
    owners = {c["name"]: component_project(c) for c in catalog()}
    source, comps = release_components(ctx, key)
    deps = {c: component_deps(ctx.gh, c, v["ref"]) for c, v in comps.items()}
    provs = {p for ds in deps.values() for p, _ in ds} | set(comps)
    env = {e: {p: env_state.version(ctx.gh, e, p) for p in provs} for e in ("uat", "prod")}
    order = topo_sort(list(comps), {c: [p for p, _ in ds] for c, ds in deps.items()})
    rows = []
    for i, c in enumerate(order, 1):
        own = comps[c]
        base = {"n": i, "component": c, "version": own["version"], "own_tasks": task_cell(own["keys"], own["bad"])}
        if not deps[c]:
            rows.append({**base, "requires": NONE, "where": NONE, "tasks": NONE, "state": f"{OK} brak zaleznosci"})
        for prov, minv in deps[c]:
            rows.append({**base, **dep_row(ctx, comps, fv, owners, project, prov, minv, env, key)})
    sec = {c: comps[c].get("security") for c in order if comps[c].get("security")}
    return {"release": key, "fv": fv, "source": source, "order": order, "rows": rows, "security": sec}


def security_lines(sec: dict, cfg: dict) -> list:
    """Sekcja podatnosci pod tabela - informacja, nie blokuje odciecia (security.block_cut: false)."""
    block = [s.lower() for s in (cfg.get("security") or {}).get("block_severities", ["critical", "high"])]
    hard = bool((cfg.get("security") or {}).get("block_cut", False))
    lines = []
    for c, f in sec.items():
        if f.get("error"):
            lines.append(f"* {WAIT} {c}: {f['error']}")
        for top, detail in f.get("rows", []):
            if top in block:
                lines.append(f"* {BAD if hard else WAIT} {c}: {detail}")
        rest = [d for top, d in f.get("rows", []) if top not in block]
        if rest:
            lines.append(f"* {c}: nizsze poziomy - {len(rest)} pakiet(y)/regul(y): {'; '.join(d.split(' - ')[0] if ' [' in d else d.split(':')[0] for d in rest)}")
        if not f.get("error") and not f.get("rows"):
            lines.append(f"* {OK} {c}: brak otwartych podatnosci")
    if not lines:
        return []
    head = "odciecie zablokowane" if hard and any(BAD in l for l in lines) else "nie blokuje odciecia - napraw: Bug z Jira > Development > Vulnerabilities"
    return [f"*Bezpieczenstwo ({head}):*"] + lines


def render(t: dict) -> str:
    lines = [f"*Zaleznosci wydania {t['fv'] or t['release']}* - zrodlo: {t['source']}; odswiezono {now_iso()} (platforma, nie edytuj).",
             "||#||Komponent||Wersja||Zadania komponentu||Wymaga||Dostawca||Zadania dostawcy||Stan||"]
    if not t["rows"]:
        lines.append("|-|brak komponentow w wydaniu|-|-|-|-|-|-|")
    for r in t["rows"]:
        lines.append(f"|{r['n']}|{r['component']}|{r['version']}|{r['own_tasks']}|{r['requires']}|{r['where']}|{r['tasks']}|{r['state']}|")
    if t["order"]:
        lines.append(f"Kolejnosc wdrozenia: {' -> '.join(t['order'])}; rollback w odwrotnej kolejnosci.")
    lines += security_lines(t.get("security") or {}, config())
    lines.append(f"Legenda: {OK} spelnione, {WAIT} zalezy od kolejnosci / innego wydania albo ostrzezenie, {BAD} blokuje.")
    return "\n".join(lines)


def refresh(ctx: gate.Ctx, key: str, write: bool = True) -> str:
    try:
        text = render(build(ctx, key))
    except Exception as e:  # noqa: BLE001 - tabela nie moze zatrzymac akcji platformy
        text = f"*Zaleznosci wydania* - nie udalo sie wyliczyc ({now_iso()}): {e}"
    field = ctx.cfg["jira"]["release"].get("deps_field")
    if write and field:
        ctx.jira.set_field(key, field, text)
        log(f"Jira {key}: odswiezono pole {field}")
    else:
        log(text)
    return text


def open_releases(jira: Jira, cfg: dict, skip=()) -> list:
    projects = sorted({component_project(c) for c in catalog()} | {cfg["jira"]["project"]})
    rs = cfg["jira"]["release"]
    closed = ", ".join(f'"{s}"' for s in [rs["statuses"]["done"]] + list(cfg["jira"].get("blocked_statuses") or []))
    jql = f'project in ({", ".join(projects)}) AND issuetype = "{rs["issue_type"]}" AND status not in ({closed})'
    return [i["key"] for i in jira.search(jql, "status") if i["key"] not in skip]


def refresh_safe(ctx: gate.Ctx, keys: list) -> None:
    """Dla hookow (orkiestrator, push do main): bledy tylko w logu."""
    for k in keys:
        try:
            refresh(ctx, k)
        except Exception as e:  # noqa: BLE001
            log(f"::warning::tabela zaleznosci {k}: {e}")


DEPS_WORKFLOW = "deps.yml"


def dispatch(gh: GitHub, cfg: dict, release_key: str = "") -> None:
    """Odswiezenie przez workflow deps platformy (debounce + cache ETag) zamiast liczenia w miejscu - seria zdarzen
    = jedno odswiezenie. Pusty klucz = wszystkie otwarte Release."""
    gh.dispatch(cfg["github"]["platform_repo"], DEPS_WORKFLOW, "main", {"release_key": release_key})
    log(f"tabela zaleznosci: zlecono odswiezenie ({release_key or 'otwarte Release'})")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", action="append", default=[])
    ap.add_argument("--open", action="store_true", help="wszystkie otwarte Release")
    ap.add_argument("--print", action="store_true", help="bez zapisu do Jira")
    ap.add_argument("--dispatch", action="store_true", help="zlec workflow deps (podane --release albo otwarte Release)")
    a = ap.parse_args()
    cfg = config()
    if a.dispatch:
        for k in a.release or [""]:
            dispatch(GitHub(), cfg, k)
        return
    ctx = gate.Ctx(GitHub(), Jira(), cfg)
    keys = list(a.release) + (open_releases(ctx.jira, cfg, skip=a.release) if a.open else [])
    if not keys:
        log("brak Release do odswiezenia")
    for k in keys:
        refresh(ctx, k, write=not a.print)


if __name__ == "__main__":
    main()
