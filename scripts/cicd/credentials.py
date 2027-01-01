"""Sprawdzenie kont CI (FRG-63): czy FORGE_*, JIRA_* i QMETRY_API_KEY dzialaja i maja potrzebne dostepy.

Tylko odczyt. Uruchamiane recznie po zmianie zmiennych/sekretow organizacji i co tydzien (wygasly token = stop deployow).
Nie wypisuje adresow e-mail ani tokenow - tylko accountId.

  python scripts/cicd/credentials.py            # wszystko, kod 1 gdy cos jest bledem
  python scripts/cicd/credentials.py --only jira,forge-sites
"""
import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import HttpError, catalog, component_project, config, http, log  # noqa: E402
import forge  # noqa: E402

OK, WARN, ERR = "ok", "warn", "error"
JIRA_PERMISSIONS = ["BROWSE_PROJECTS", "EDIT_ISSUES", "TRANSITION_ISSUES", "ADD_COMMENTS"]
CHECKS = ["jira", "forge-sites", "forge-spaces", "qmetry"]


def basic(user: str, token: str) -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{token}".encode("utf-8")).decode("ascii"),
            "Accept": "application/json"}


def jira_projects(cfg: dict | None = None, comps: list | None = None) -> list:
    """Projekty, w ktorych platforma pisze do Jira: zespoly z katalogu, projekt domyslny i projekt wydan organizacji."""
    cfg = cfg or config()
    jira = cfg.get("jira") or {}
    keys = {component_project(c) for c in (catalog() if comps is None else comps)}
    keys |= {os.environ.get("JIRA_PROJECT") or jira.get("project"), (jira.get("release") or {}).get("org_project")}
    return sorted(k for k in keys if k)


def check_sites(forge_site: str, cfg: dict | None = None) -> list:
    """Strony z org FORGE_SITE + forge.check_sites (nadpisania w repo, ktorych platforma nie widzi), bez duplikatow."""
    extra = ((cfg or config()).get("forge") or {}).get("check_sites") or []
    return forge.sites(",".join([forge_site or "", *extra]))


def missing_permissions(data: dict, wanted: list) -> list:
    perms = (data or {}).get("permissions") or {}
    return [p for p in wanted if not (perms.get(p) or {}).get("havePermission")]


def space_status(spaces: list, expected: list) -> tuple:
    """(status, opis): oczekiwane przestrzenie po id albo nazwie (id nie zmienia sie przy zmianie nazwy);
    brakujace = ostrzezenie (transfer/zaproszenie moze byc w toku)."""
    have = {str(v).strip().lower() for s in spaces for v in (s.get("id"), s.get("name")) if v}
    miss = [str(e) for e in expected if str(e).strip().lower() not in have]
    shown = ", ".join(s.get("name") or s.get("id") or "?" for s in spaces) or "-"
    if miss:
        return WARN, "brak dostepu do: " + ", ".join(miss) + f" (widoczne: {shown})"
    return OK, "widoczne: " + shown


def parse_spaces(text: str) -> list:
    i = text.find("[")
    if i < 0:
        return []
    try:
        return [{"id": s.get("id", ""), "name": s.get("name", "")} for s in json.loads(text[i:]) if isinstance(s, dict)]
    except ValueError:
        return []


def _get(url: str, headers: dict):
    try:
        _, data, _ = http("GET", url, headers, retries=1)
        return data, None
    except HttpError as e:
        return None, f"HTTP {e.status}"


def check_jira(rows: list) -> None:
    base, user, token = os.environ.get("JIRA_BASE_URL", "").rstrip("/"), os.environ.get("JIRA_USER"), os.environ.get("JIRA_API_TOKEN")
    if not (base and user and token):
        rows.append(("jira", "konto", ERR, "brak JIRA_BASE_URL / JIRA_USER / JIRA_API_TOKEN"))
        return
    h = basic(user, token)
    me, err = _get(f"{base}/rest/api/3/myself", h)
    if err:
        rows.append(("jira", "konto", ERR, f"logowanie nieudane ({err}) - token wygasl albo zly JIRA_USER"))
        return
    rows.append(("jira", "konto", OK, f"accountId {me.get('accountId')}"))
    for key in jira_projects():
        data, err = _get(f"{base}/rest/api/3/mypermissions?projectKey={key}&permissions={','.join(JIRA_PERMISSIONS)}", h)
        miss = [err] if err else missing_permissions(data, JIRA_PERMISSIONS)
        rows.append(("jira", key, ERR if miss else OK, ("brak: " + ", ".join(miss)) if miss else "uprawnienia ok"))


def check_forge_sites(rows: list) -> None:
    user, token = os.environ.get("FORGE_EMAIL"), os.environ.get("FORGE_API_TOKEN")
    if not (user and token):
        rows.append(("forge-sites", "konto", ERR, "brak FORGE_EMAIL / FORGE_API_TOKEN"))
        return
    h = basic(user, token)
    for site in check_sites(os.environ.get("FORGE_SITE", "")):
        data, err = _get(f"https://{site}/rest/api/3/mypermissions?permissions=ADMINISTER", h)
        if err:
            rows.append(("forge-sites", site, ERR, f"brak dostepu ({err})"))
        else:
            adm = not missing_permissions(data, ["ADMINISTER"])
            rows.append(("forge-sites", site, OK if adm else ERR, "admin strony" if adm else "nie jest adminem (forge install nie zadziala)"))


def check_forge_spaces(rows: list) -> None:
    if not (os.environ.get("FORGE_EMAIL") and os.environ.get("FORGE_API_TOKEN")):
        rows.append(("forge-spaces", "konto", ERR, "brak FORGE_EMAIL / FORGE_API_TOKEN"))
        return
    env = {**os.environ, "FORGE_DISABLE_ANALYTICS": "1"}
    r = subprocess.run([*forge.cli(), "developer-spaces", "list", "--json", "--non-interactive"],
                       capture_output=True, text=True, env=env)
    if r.returncode != 0:
        rows.append(("forge-spaces", "CLI", ERR, f"forge developer-spaces list -> {r.returncode} (token albo CLI)"))
        return
    expected = (config().get("forge") or {}).get("developer_spaces") or []
    st, msg = space_status(parse_spaces(r.stdout), expected)
    rows.append(("forge-spaces", "przestrzenie", st, msg))


def check_qmetry(rows: list) -> None:
    key = os.environ.get("QMETRY_API_KEY")
    if not key:
        rows.append(("qmetry", "klucz", ERR, "brak QMETRY_API_KEY"))
        return
    q = config().get("qmetry") or {}
    base = q.get("api", "").rstrip("/")
    for name, pid in (q.get("projects") or {}).items():
        _, err = _get(f"{base}/projects/{pid}/testcycle-folders", {"apiKey": key, "Accept": "application/json"})
        rows.append(("qmetry", name, ERR if err else OK, f"odczyt nieudany ({err})" if err else "odczyt ok"))


RUN = {"jira": check_jira, "forge-sites": check_forge_sites, "forge-spaces": check_forge_spaces, "qmetry": check_qmetry}


def report(rows: list) -> str:
    icon = {OK: "✅", WARN: "⚠️", ERR: "❌"}
    lines = ["| Sprawdzenie | Cel | Wynik | Szczegoly |", "|---|---|---|---|"]
    lines += [f"| {c} | {t} | {icon[s]} {s} | {m} |" for c, t, s, m in rows]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="", help="lista: " + ",".join(CHECKS))
    a = ap.parse_args(argv)
    want = [x.strip() for x in a.only.split(",") if x.strip()] or CHECKS
    rows: list = []
    for name in want:
        RUN[name](rows)
    text = report(rows)
    log(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## Konta CI\n\n" + text + "\n")
    errors = [r for r in rows if r[2] == ERR]
    for c, t, _, m in errors:
        print(f"::error::{c} {t}: {m}", flush=True)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
