"""Bramka gotowosci (Release -> Ready for Cut): zakres commitow per komponent, klasyfikacja zadan, zaleznosci.

Uzycie reczne (bez zmian w Jira): python gate.py --release CICD-5
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import env_state  # noqa: E402
import sbom  # noqa: E402
from common import (GitHub, HttpError, Jira, catalog, component_deps, component_project, config, first_line,  # noqa: E402
                    fix_versions, key_project, keys_in, parse_semver, version_ge)

MAP_MARKER = "[platform:version-map]"
OK_KINDS = ("ok", "flag")
KIND_GROUP = {
    "not_ready": "Niegotowe (dokoncz albo revert na main)",
    "out_of_scope": "Spoza zakresu FV (revert, flaga albo dopisanie do FV)",
    "missing": "Techniczne", "wrong_type": "Techniczne", "no_key": "Techniczne", "dependency": "Techniczne",
    "foreign_project": "Techniczne",
    "security": "Bezpieczenstwo (napraw - Bug z widoku Vulnerabilities - albo odrzuc alert w GitHub z uzasadnieniem)",
}


def branch_ver(name: str):
    m = re.match(r"^release/(\d+)\.(\d+)$", name or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


def last_tag(tags: list, branch: str):
    bv = branch_ver(branch)
    if not bv:
        return None
    best = None
    for t in tags:
        p = parse_semver(t)
        if t.startswith("v") and p and p[3] is None and (p[0], p[1]) == bv:
            if best is None or p[2] > parse_semver(best)[2]:
                best = t
    return best


def next_patch(tag: str) -> str:
    p = parse_semver(tag)
    return f"{p[0]}.{p[1]}.{p[2] + 1}"


def flag_off(flags: dict, key: str) -> bool:
    for f in ((flags or {}).get("flags") or {}).values():
        if isinstance(f, dict) and f.get("issue") == key:
            return not f.get("uat", False) and not f.get("prod", False)
    return False


def shipped_in(issue, in_prod: str) -> str:
    """Zadanie juz wdrozone na PROD innym wydaniem (np. poprawka z main przeniesiona backportem na release/X.Y):
    status Done i wydana (released) Fix Version -> nazwa tej wersji, inaczej ""."""
    f = (issue or {}).get("fields") or {}
    if (f.get("status") or {}).get("name") != in_prod:
        return ""
    return next((v["name"] for v in f.get("fixVersions") or [] if v.get("released")), "")


def classify(issue, fv: str, cfg: dict, flags: dict):
    """-> (rodzaj, opis); rodzaj in ok | flag | shipped | not_ready | out_of_scope | missing | wrong_type."""
    jc = cfg["jira"]
    if issue is None:
        return "missing", "zadanie nie istnieje w Jira"
    f = issue["fields"]
    itype, status = f["issuetype"]["name"], f["status"]["name"]
    if itype not in jc["allowed_issue_types"]:
        return "wrong_type", f"typ {itype} (dozwolone: {', '.join(jc['allowed_issue_types'])})"
    order = jc["issue_statuses"]
    ready = order.index(jc["ready_for_uat"])
    idx = order.index(status) if status in order else -1
    fvs = fix_versions(issue)
    if fv in fvs:
        if idx >= ready:
            return "ok", status
        return "not_ready", f"status {status} (wymagane >= {jc['ready_for_uat']})"
    done_in = shipped_in(issue, jc["in_prod"])
    if done_in:
        return "shipped", f"juz wdrozone na PROD w {done_in} (backport) - commit na main to oryginal poprawki"
    if "behind-flag" in (f.get("labels") or []):
        if flag_off(flags, issue["key"]):
            return "flag", "za flaga (wylaczona na uat i prod)"
        return "out_of_scope", "etykieta behind-flag, ale flaga nie jest wylaczona dla uat i prod w flags.yaml"
    return "out_of_scope", f"FV zadania: {', '.join(fvs) or 'brak'}"


class Ctx:
    def __init__(self, gh: GitHub, jira: Jira, cfg: dict):
        self.gh, self.jira, self.cfg = gh, jira, cfg
        self._issues, self._tags = {}, {}

    def issue(self, key: str):
        if key not in self._issues:
            self._issues[key] = self.jira.issue(key)
        return self._issues[key]

    def tags(self, comp: str) -> list:
        if comp not in self._tags:
            self._tags[comp] = self.gh.tags(comp)
        return self._tags[comp]


REVERT_RE = re.compile(r'^Revert "(.+)"(?: \(#\d+\))?$')


def drop_reverted(items: list) -> list:
    """Commit i jego revert znosza sie: bramka nie ocenia zadnego z nich (S3: 'po revercie cut przechodzi').
    Para po pierwszej linii: 'Revert "<linia oryginalu>"' (format git revert i przycisku Revert w GitHub, opcjonalnie ' (#PR)').
    Revert dopasowuje najnowszy wczesniejszy commit o tej linii; revert revertu przywraca oryginal (para revertow tez sie znosi)."""
    out = list(items)
    for i in range(len(out) - 1, -1, -1):
        if i >= len(out):
            continue
        m = REVERT_RE.match(out[i]["msg"])
        if not m:
            continue
        for j in range(i - 1, -1, -1):
            if out[j]["msg"] == m.group(1):
                del out[i], out[j]
                break
    return out


def scan(ctx: Ctx, commits: list) -> list:
    """Commity do oceny bramki. Pomija commity bota platformy: z prefiksem [platform] albo autorstwa
    github.platform_bot_login BEZ klucza zgloszenia (np. 'Initial commit' z szablonu przy onboardingu - inaczej blokowalby
    pierwsze wydanie). FRG-42: commit bota z kluczem (backport PR otwarty przez workflow backport) jest zmiana zgloszenia."""
    gc = ctx.cfg["github"]
    prefix, bot, out = gc["bot_commit_prefix"], gc.get("platform_bot_login", ""), []
    for c in commits:
        msg = first_line(c["commit"]["message"])
        by_bot = bool(bot) and (c.get("author") or {}).get("login") == bot
        if msg.startswith(prefix) or (by_bot and not keys_in(msg)):
            continue
        out.append({"sha": c["sha"], "msg": msg, "keys": keys_in(msg)})
    return drop_reverted(out)


def has_fv(ctx: Ctx, items: list, fv: str) -> bool:
    return any(fv in fix_versions(ctx.issue(k)) for it in items for k in it["keys"])


def plan_component(ctx: Ctx, comp: str, fv: str, mapped, manual: list):
    """Plan komponentu: cut (nowa release/X.Y z main), patch (nowy tag na release/X.Y), none (bez zmian) albo None (poza Release)."""
    gh, window = ctx.gh, int(ctx.cfg["github"].get("release_branches_window", 2))
    branches = sorted([b for b in gh.branches(comp, "release/") if branch_ver(b)], key=branch_ver, reverse=True)
    if mapped:
        br = mapped["branch"]
        last = last_tag(ctx.tags(comp), br) or "v" + mapped["version"]
        items = scan(ctx, gh.compare(comp, last, br))
        mode, version = ("patch", next_patch(last)) if items else ("none", mapped["version"])
        return {"mode": mode, "branch": br, "version": version, "sha": gh.branch_sha(comp, br), "items": items}
    for br in branches[:window]:
        last = last_tag(ctx.tags(comp), br)
        if not last:
            continue
        items = scan(ctx, gh.compare(comp, last, br))
        if items and has_fv(ctx, items, fv):
            return {"mode": "patch", "branch": br, "version": next_patch(last), "sha": gh.branch_sha(comp, br), "items": items}
    items = scan(ctx, gh.compare(comp, branches[0], "main") if branches else gh.commits(comp, "main"))
    if (items and has_fv(ctx, items, fv)) or comp in manual:
        head = gh.branch_sha(comp, "main")
        text, _ = gh.get_file(comp, "VERSION", head)
        mm = (text or "").strip()
        if not re.match(r"^\d+\.\d+$", mm):
            raise RuntimeError(f"{comp}: nieprawidlowy plik VERSION ({mm!r})")
        return {"mode": "cut", "branch": f"release/{mm}", "version": f"{mm}.0", "sha": head, "items": items}
    return None


def sibling_releases(ctx: Ctx, release_key: str) -> list:
    """Release innych zespolow pod tym samym Epikiem RM (parent), bez odrzuconych."""
    rel = ctx.jira.issue(release_key, "parent")
    epic = (((rel or {}).get("fields") or {}).get("parent") or {}).get("key")
    if not epic:
        return []
    jc = ctx.cfg["jira"]
    skip = set(jc.get("blocked_statuses") or [])
    found = ctx.jira.search(f'parent = "{epic}" AND issuetype = "{jc["release"]["issue_type"]}"', "status")
    return [c["key"] for c in found if c["key"] != release_key and c["fields"]["status"]["name"] not in skip]


def sibling_version(ctx: Ctx, release_key: str, prov: str, fv: str):
    """Dostawca z wydania innego zespolu pod tym samym Epikiem RM -> (Release, wersja, klucze zadan albo None).
    Odciety: z mapy wersji; przed odcieciem: plan z main (ta sama nazwa FV w kazdym projekcie). (None, None, None) gdy brak."""
    owner = next((component_project(c) for c in catalog() if c["name"] == prov), None)
    for sk in sibling_releases(ctx, release_key):
        if key_project(sk) != owner:
            continue
        vm = read_version_map(ctx.jira, sk)
        if prov in vm:
            return sk, vm[prov]["version"], list(vm[prov].get("keys") or [])
        plan = plan_component(ctx, prov, fv, None, [])
        if plan:
            return sk, plan["version"], None
    return None, None, None


def security_error(comp: str, e: HttpError) -> str:
    """Powod braku alertow: wylaczone w repo (403 "... alerts are disabled") albo brak uprawnien App."""
    if "osv.dev" in (e.url or ""):
        return f"nie mozna sprawdzic SBOM w OSV.dev (HTTP {e.status}) - sprobuj ponownie pozniej"
    if e.status == 403 and "alerts are disabled" in (e.body or "").lower():
        return (f"Dependabot alerts wylaczone w repo {comp} - wlacz: Settings > Advanced Security > Dependabot alerts "
                f"(onboarding wlacza je dla nowych komponentow)")
    return (f"nie mozna odczytac alertow bezpieczenstwa (HTTP {e.status}) - App platformy potrzebuje "
            f"uprawnien Dependabot alerts i Code scanning alerts: read")


def security_findings(ctx: Ctx, comp: str, plan: dict) -> dict:
    """Otwarte podatnosci komponentu: Dependabot / code scanning + SBOM commita vs GitHub Advisory DB.
    -> {"rows": [(poziom, opis)] od najgorszych - jedna pozycja na pakiet albo regule, "loose": [nieprzypiete], "error": str|None}"""
    sc = ctx.cfg.get("security") or {}
    block = [s_.lower() for s_ in sc.get("block_severities", ["critical", "high"])]
    out = {"rows": [], "loose": [], "error": None}
    if plan.get("mode") == "none":
        return out
    ref = "main" if plan.get("mode") == "cut" else plan.get("branch") or "main"
    try:
        alerts = ctx.gh.security_alerts(comp, ref)
        if plan.get("sha"):   # SBOM odcinanego commita - od razu, bez czekania na Dependabot
            found, out["loose"] = sbom.vulnerabilities(ctx.gh, comp, plan["sha"])
            seen = {a["id"] for a in alerts}
            alerts += [a for a in found if a["id"] not in seen and not seen.add(a["id"])]
    except HttpError as e:
        out["error"] = security_error(comp, e)
        return out
    order = list(dict.fromkeys(block + list(sbom.SEVERITIES)))
    groups = {}
    for a in alerts:
        dep = a["where"].endswith(tuple(sbom.MANIFESTS))
        key = ("dep", sbom.norm(a["title"].split(" ")[0])) if dep else ("code", a["id"])
        groups.setdefault(key, []).append(a)
    rows = []
    for (kind, name), items in groups.items():
        items.sort(key=lambda a: (order.index(a["severity"]) if a["severity"] in order else 99, a["id"]))
        top = items[0]["severity"]
        counts = ", ".join(f"{sum(i['severity'] == s_ for i in items)} {s_.capitalize()}" for s_ in order
                           if any(i["severity"] == s_ for i in items))
        ids = [i["id"] for i in items if i["severity"] in block] or [i["id"] for i in items]
        shown = ", ".join(ids[:3]) + (f" +{len(ids) - 3}" if len(ids) > 3 else "")
        what = f"{items[0]['title']}: {counts} ({shown})" if kind == "dep" else \
            f"{name} - {items[0]['title']} [{items[0]['tool']}: {', '.join(sorted({i['where'] for i in items}))}]"
        rows.append((order.index(top) if top in order else 99, top, f"{top.upper()} {what}"))
    out["rows"] = [(top, detail) for _, top, detail in sorted(rows) if top]
    return out


def security_check(ctx: Ctx, comp: str, plan: dict, rep: dict) -> None:
    """security.block_cut: true - poziomy z block_severities blokuja odciecie; false (domyslnie) - tylko ostrzezenia
    (widoczne tez w tabeli zaleznosci). Akceptacja ryzyka = odrzucenie alertu w GitHub z uzasadnieniem."""
    sc = ctx.cfg.get("security") or {}
    block = [s_.lower() for s_ in sc.get("block_severities", ["critical", "high"])]
    hard = bool(sc.get("block_cut", False))
    f = security_findings(ctx, comp, plan)
    rep.setdefault("security", {})[comp] = f
    rep["warnings"] += [f"{comp}: {n} bez przypietej wersji w {sbom.MANIFEST} - poza SBOM i skanem podatnosci" for n in f["loose"]]
    if f["error"]:
        if hard and sc.get("on_unavailable", "block") == "block":
            rep["blockers"].append(_blocker(comp, None, None, "security", f["error"]))
        else:
            rep["warnings"].append(f"{comp}: {f['error']}")
        return
    for top, detail in f["rows"]:
        if top in block and hard:
            rep["blockers"].append(_blocker(comp, None, None, "security", detail))
        elif top in block or sc.get("warn_other", True):
            rep["warnings"].append(f"{comp}: podatnosci {detail}")


def _blocker(comp, item, key, kind, detail) -> dict:
    return {"component": comp, "sha": (item or {}).get("sha", ""), "msg": (item or {}).get("msg", ""), "key": key or "", "kind": kind, "detail": detail}


def evaluate(ctx: Ctx, release_key: str) -> dict:
    rel = ctx.jira.issue(release_key)
    if rel is None:
        raise RuntimeError(f"Release {release_key} nie istnieje")
    fvs = fix_versions(rel)
    if len(fvs) != 1:
        raise RuntimeError(f"Release {release_key} musi miec dokladnie jedna Fix Version (ma: {fvs or 'brak'})")
    fv = fvs[0]
    project = key_project(release_key)
    manual = [c["name"] for c in rel["fields"].get("components") or []]
    vmap = read_version_map(ctx.jira, release_key)
    owners = {c["name"]: component_project(c) for c in catalog()}
    names = [n for n, p in owners.items() if p == project]   # Release wydaje tylko komponenty swojego zespolu
    rep = {"release": release_key, "project": project, "fv": fv, "components": {}, "blockers": [], "warnings": []}
    for m in manual:
        if m not in owners:
            rep["warnings"].append(f"komponent {m} z pola Components nie jest w katalogu platformy")
        elif owners[m] != project:
            rep["warnings"].append(f"komponent {m} nalezy do projektu {owners[m]} - pominiety (wydaje go Release z {owners[m]})")
    for comp in names:
        plan = plan_component(ctx, comp, fv, vmap.get(comp), manual)
        if not plan:
            continue
        rep["components"][comp] = plan
        flags_text = ctx.gh.get_file(comp, "flags.yaml", plan["sha"])[0] if plan["sha"] else None
        flags = (yaml.safe_load(flags_text) if flags_text else {}) or {}
        plan["keys"] = []
        for it in plan["items"]:
            if not it["keys"]:
                rep["blockers"].append(_blocker(comp, it, None, "no_key", "commit bez klucza Jira"))
                continue
            for k in it["keys"]:
                if key_project(k) != project:
                    rep["blockers"].append(_blocker(comp, it, k, "foreign_project",
                                                    f"zadanie z projektu {key_project(k)}, komponent nalezy do {project}"))
                    continue
                kind, detail = classify(ctx.issue(k), fv, ctx.cfg, flags)
                if kind == "shipped":   # nie blokuje i nie trafia do zadan tego wydania - juz dostarczone
                    note = f"{comp}: {k} {detail}"
                    if note not in rep["warnings"]:
                        rep["warnings"].append(note)
                    continue
                if k not in plan["keys"]:
                    plan["keys"].append(k)
                if kind not in OK_KINDS:
                    rep["blockers"].append(_blocker(comp, it, k, kind, detail))
        security_check(ctx, comp, plan, rep)
        if comp in manual and not plan["items"] and plan["mode"] != "none":
            rep["warnings"].append(f"{comp}: wskazany recznie w Release, brak zmian od ostatniego wydania")
    for comp, plan in rep["components"].items():
        for prov, minv in component_deps(ctx.gh, comp, plan["sha"] or "main"):
            planned = (rep["components"].get(prov) or {}).get("version") or env_state.version(ctx.gh, "uat", prov)
            if planned and planned != "none" and version_ge(planned, minv):
                continue
            # dostawca innego zespolu w tym samym wydaniu organizacji: nie blokuje - kolejnosc pilnuje can-i-deploy
            sk, sv, _ = sibling_version(ctx, release_key, prov, rep["fv"])
            if sv and version_ge(sv, minv):
                rep["warnings"].append(f"{comp} wymaga {prov} >= {minv}: dostarcza wydanie {sk} ({prov} {sv}) - "
                                       f"{comp} wdrozy sie po nim (can-i-deploy)")
                continue
            rep["blockers"].append(_blocker(comp, None, None, "dependency",
                                            f"wymaga {prov} >= {minv}, dostepne: {planned or 'brak'} "
                                            f"(ani w Release, ani na UAT, ani w wydaniu innego zespolu pod tym samym Epikiem RM)"))
    if not rep["components"]:
        rep["blockers"].append(_blocker("-", None, None, "no_key", "brak komponentow z commitami zadan tej FV"))
    seen = {k for p in rep["components"].values() for k in p.get("keys", [])}
    types = ", ".join(ctx.cfg["jira"]["allowed_issue_types"])
    for i in ctx.jira.search(f'project = "{project}" AND fixVersion = "{fv}" AND issuetype in ({types})', "summary,status"):
        if i["key"] not in seen:
            rep["warnings"].append(f"{i['key']} ({i['fields']['status']['name']}) ma FV {fv}, ale nie ma commitow w zadnym komponencie")
    return rep


def render(rep: dict) -> str:
    lines = [f"h3. [platform] Bramka gotowosci - {rep['fv']}"]
    if rep["blockers"]:
        lines.append(f"*Wynik: ZABLOKOWANE* ({len(rep['blockers'])}) - Release wraca do Planning.")
    else:
        lines.append("*Wynik: OK* - odcinam wydanie.")
    if rep["components"]:
        lines.append("||Komponent||Tryb||Galaz||Wersja||Commity||Zadania||")
        for comp, p in rep["components"].items():
            lines.append(f"|{comp}|{p['mode']}|{p['branch']}|{p['version']}|{len(p['items'])}|{', '.join(p.get('keys', [])) or '-'}|")
    groups = {}
    for b in rep["blockers"]:
        groups.setdefault(KIND_GROUP.get(b["kind"], "Inne"), []).append(b)
    for g, items in groups.items():
        lines.append(f"*{g}:*")
        for b in items:
            where = f"{b['component']} {b['sha'][:7]} {b['msg']}".strip()
            lines.append(f"* {b['key'] or '-'} - {b['detail']} ({where})")
    if rep["warnings"]:
        lines.append("*Ostrzezenia:*")
        lines += [f"* {w}" for w in rep["warnings"]]
    return "\n".join(lines)


def read_version_map(jira: Jira, key: str) -> dict:
    for c in reversed(jira.comments(key)):
        body = c.get("body") or ""
        if MAP_MARKER in body:
            m = re.search(r"\{code(?::json)?\}(.*?)\{code\}", body, re.S)
            if m:
                return json.loads(m.group(1))
    return {}


def write_version_map(jira: Jira, key: str, vmap: dict) -> None:
    """Jeden komentarz z mapa wersji na Release - aktualizowany w miejscu (cut kolejnych komponentow, patch)."""
    body = json.dumps(vmap, indent=2, ensure_ascii=False)
    text = f"{MAP_MARKER}\nMapa wersji (komponent -> wersja):\n{{code:json}}\n{body}\n{{code}}"
    existing = [c for c in jira.comments(key) if MAP_MARKER in (c.get("body") or "")]
    if existing:
        jira.update_comment(key, existing[-1]["id"], text)
    else:
        jira.comment(key, text)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", required=True)
    a = ap.parse_args()
    ctx = Ctx(GitHub(), Jira(), config())
    rep = evaluate(ctx, a.release)
    print(render(rep))
    sys.exit(1 if rep["blockers"] else 0)


if __name__ == "__main__":
    main()
