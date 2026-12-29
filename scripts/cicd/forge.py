"""Deploy aplikacji Atlassian Forge z artefaktu komponentu (komponent = repo z manifest.yml).

Srodowiska platformy -> srodowiska Forge (config forge.environments): test -> development, uat -> staging, prod -> production.
Kazde srodowisko instalowane na stronie Jira z FORGE_SITE - w Jira widoczne z etykieta srodowiska. FORGE_SITE moze byc
lista po przecinku (np. zmienna srodowiska GitHub `prod`: "a.atlassian.net, b.atlassian.net"): jeden `forge deploy`
(kod srodowiska Forge jest wspolny dla wszystkich instalacji) i install --upgrade / pierwszy install na kazdej stronie.

Wymagane w workflow: FORGE_EMAIL, FORGE_API_TOKEN (konto wlasciciela aplikacji), FORGE_SITE (np. x.atlassian.net).
Zmienne aplikacji: workflow udostepnia zmienne FORGE_VAR_<NAZWA> (sekrety organizacji), ale aplikacja dostaje TYLKO te,
ktore deklaruje w component.yaml (`forgeVariables: [NAZWA, ...]`) -> `forge variables set --encrypt --read-secret-value <NAZWA>`
(wartosc na stdin - CLI odrzuca sekret w argumentach; nie trafia tez do logu ani listy procesow). Zmienne platformy, ktorych
aplikacja nie deklaruje, sa z jej srodowiska Forge usuwane (`forge variables unset`) - aplikacja nie przechowuje
niepotrzebnych sekretow (np. klucza QMetry na stronie klienta). Brak deklarowanej zmiennej w workflow = blad deploy.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

from common import config, fail, log

VAR_PREFIX = "FORGE_VAR_"


def is_forge(path: Path) -> bool:
    """Artefakt (.tgz) albo katalog z manifest.yml = aplikacja Forge."""
    if path.is_dir():
        return (path / "manifest.yml").is_file()
    with tarfile.open(path, "r:gz") as tar:
        return "manifest.yml" in tar.getnames()


def forge_env(env: str, cfg: dict | None = None) -> str:
    envs = ((cfg or config()).get("forge") or {}).get("environments") or {}
    if env not in envs:
        fail(f"srodowisko {env} nie ma odpowiednika Forge (config forge.environments)")
    return envs[env]


def app_variables(environ=None) -> dict:
    """Wszystkie zmienne, ktore platforma moze przekazac aplikacjom (FORGE_VAR_*, niepuste)."""
    environ = os.environ if environ is None else environ
    return {k[len(VAR_PREFIX):]: v for k, v in environ.items() if k.startswith(VAR_PREFIX) and v}


def declared_variables(app_dir: Path) -> list:
    """forgeVariables z component.yaml aplikacji (brak pliku / klucza = zadnych zmiennych)."""
    f = app_dir / "component.yaml"
    data = (yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None) or {}
    names = data.get("forgeVariables") or []
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        fail("component.yaml: forgeVariables musi byc lista nazw zmiennych")
    return names


def plan_variables(declared: list, available: dict) -> tuple:
    """-> (do ustawienia {nazwa: wartosc}, do usuniecia [nazwy]). Usuwane tylko zmienne znane platformie."""
    missing = [n for n in declared if n not in available]
    if missing:
        fail(f"aplikacja deklaruje zmienne Forge bez wartosci w workflow: {', '.join(missing)} (FORGE_VAR_<NAZWA>)")
    return {n: available[n] for n in declared}, sorted(n for n in available if n not in declared)


def sites(value: str) -> list:
    """FORGE_SITE -> lista hostow bez https:// i koncowego /, bez duplikatow."""
    out = []
    for s in (value or "").split(","):
        s = s.strip().replace("https://", "").replace("http://", "").rstrip("/")
        if s and s not in out:
            out.append(s)
    return out


def install_args(site: str, fenv: str, product: str, upgrade: bool) -> list:
    return ["install", *(["--upgrade"] if upgrade else []), "--site", site, "--product", product,
            "--environment", fenv, "--non-interactive", "--confirm-scopes"]


def variable_args(fenv: str, name: str) -> list:
    """Sekret podawany na stdin (--read-secret-value), nigdy jako argument."""
    return ["variables", "set", "--encrypt", "--read-secret-value", "--environment", fenv, name]


def unset_args(fenv: str, name: str) -> list:
    return ["variables", "unset", "--environment", fenv, name]


def _run(args: list, cwd: Path, secret: str = "", stdin: str | None = None) -> subprocess.CompletedProcess:
    shown = " ".join(a if a != secret or not secret else "***" for a in args)
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, input=stdin)
    out = (r.stdout + r.stderr)
    log(f"$ {shown} -> {r.returncode}\n{(out.replace(secret, '***') if secret else out)[-2500:]}")
    return r


# Reguly walidacji Forge zatwierdzane automatycznie przy lint (CI) i deploy. MAJOR_VERSION_RULE: zmiana scope'ow
# daje nowa wersje glowna - CLI wymaga zgody; bramka to review manifestu w PR, a install --upgrade i tak
# potwierdza scope'y (--confirm-scopes).
APPROVE_RULES = ["MAJOR_VERSION_RULE"]


def deploy_args(fenv: str) -> list:
    return ["deploy", "--environment", fenv, "--non-interactive", "--approve", *APPROVE_RULES]


def cli() -> list:
    if shutil.which("forge"):
        return ["forge"]
    ver = ((config().get("forge") or {}).get("cli_version") or "latest")
    return ["npx", "--yes", f"@forge/cli@{ver}"]


def deploy(artifact: Path, env: str) -> None:
    """Rozpakuj artefakt, npm ci, zmienne aplikacji, forge deploy + install/upgrade na FORGE_SITE. Blad -> fail()."""
    missing = [n for n in ("FORGE_EMAIL", "FORGE_API_TOKEN", "FORGE_SITE") if not os.environ.get(n)]
    if missing:
        fail(f"deploy Forge: brak {', '.join(missing)} (zmienne / sekrety organizacji)")
    cfg = config()
    fenv, product = forge_env(env, cfg), (cfg.get("forge") or {}).get("product", "jira")
    targets = sites(os.environ["FORGE_SITE"])
    if not targets:
        fail("deploy Forge: FORGE_SITE bez strony")
    work = Path(tempfile.mkdtemp())
    with tarfile.open(artifact, "r:gz") as tar:
        tar.extractall(work, filter="data")
    if _run(["npm", "ci", "--no-audit", "--no-fund"], work).returncode != 0:
        fail("npm ci nieudane")
    forge = cli()
    os.environ.setdefault("FORGE_DISABLE_ANALYTICS", "1")
    to_set, to_unset = plan_variables(declared_variables(work), app_variables())
    for name, value in to_set.items():
        if _run([*forge, *variable_args(fenv, name)], work, secret=value, stdin=value).returncode != 0:
            fail(f"forge variables set {name} nieudane")
    for name in to_unset:
        # niezadeklarowana zmienna platformy: usun, jesli zostala z wczesniejszych deployow (brak zmiennej = tylko log)
        if _run([*forge, *unset_args(fenv, name)], work).returncode != 0:
            log(f"{name}: brak w srodowisku {fenv} - nic do usuniecia")
    if _run([*forge, *deploy_args(fenv)], work).returncode != 0:
        fail(f"forge deploy -e {fenv} nieudany")
    failed = []
    for site in targets:   # kazda strona osobno; blad jednej nie zatrzymuje pozostalych, deploy konczy sie bledem
        if _run([*forge, *install_args(site, fenv, product, upgrade=True)], work).returncode == 0:
            continue
        log(f"brak instalacji {fenv} na {site} - pierwsza instalacja")
        if _run([*forge, *install_args(site, fenv, product, upgrade=False)], work).returncode != 0:
            failed.append(site)
    if failed:
        fail(f"forge install -e {fenv} nieudany na: {', '.join(failed)} (kod wdrozony; pozostale strony: "
             f"{', '.join(s for s in targets if s not in failed) or '-'})")
    log(f"Forge: wdrozono na {fenv} ({', '.join(targets)})")
