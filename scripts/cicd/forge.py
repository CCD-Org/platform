"""Deploy aplikacji Atlassian Forge z artefaktu komponentu (komponent = repo z manifest.yml).

Srodowiska platformy -> srodowiska Forge (config forge.environments): test -> development, uat -> staging, prod -> production.
Kazde srodowisko instalowane na tej samej stronie Jira (FORGE_SITE) - w Jira widoczne z etykieta srodowiska.

Wymagane w workflow: FORGE_EMAIL, FORGE_API_TOKEN (konto wlasciciela aplikacji), FORGE_SITE (np. x.atlassian.net).
Zmienne aplikacji: kazda zmienna srodowiskowa FORGE_VAR_<NAZWA> -> `forge variables set --encrypt --read-secret-value <NAZWA>`
(wartosc na stdin - CLI odrzuca sekret w argumentach; nie trafia tez do logu ani listy procesow).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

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
    environ = os.environ if environ is None else environ
    return {k[len(VAR_PREFIX):]: v for k, v in environ.items() if k.startswith(VAR_PREFIX) and v}


def install_args(site: str, fenv: str, product: str, upgrade: bool) -> list:
    return ["install", *(["--upgrade"] if upgrade else []), "--site", site, "--product", product,
            "--environment", fenv, "--non-interactive", "--confirm-scopes"]


def variable_args(fenv: str, name: str) -> list:
    """Sekret podawany na stdin (--read-secret-value), nigdy jako argument."""
    return ["variables", "set", "--encrypt", "--read-secret-value", "--environment", fenv, name]


def has_build(work: Path) -> bool:
    """Aplikacja z krokiem budowania (np. statyczny frontend Custom UI / Frame): skrypt "build" w package.json."""
    pkg = work / "package.json"
    if not pkg.is_file():
        return False
    return bool((json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}).get("build"))


def _run(args: list, cwd: Path, secret: str = "", stdin: str | None = None) -> subprocess.CompletedProcess:
    shown = " ".join(a if a != secret or not secret else "***" for a in args)
    r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, input=stdin)
    out = (r.stdout + r.stderr)
    log(f"$ {shown} -> {r.returncode}\n{(out.replace(secret, '***') if secret else out)[-2500:]}")
    return r


def cli() -> list:
    if shutil.which("forge"):
        return ["forge"]
    ver = ((config().get("forge") or {}).get("cli_version") or "latest")
    return ["npx", "--yes", f"@forge/cli@{ver}"]


def deploy(artifact: Path, env: str) -> None:
    """Rozpakuj artefakt, npm ci (+ npm run build, jesli jest), zmienne aplikacji, forge deploy + install/upgrade na FORGE_SITE. Blad -> fail()."""
    missing = [n for n in ("FORGE_EMAIL", "FORGE_API_TOKEN", "FORGE_SITE") if not os.environ.get(n)]
    if missing:
        fail(f"deploy Forge: brak {', '.join(missing)} (zmienne / sekrety organizacji)")
    cfg = config()
    fenv, product = forge_env(env, cfg), (cfg.get("forge") or {}).get("product", "jira")
    site = os.environ["FORGE_SITE"].replace("https://", "").rstrip("/")
    work = Path(tempfile.mkdtemp())
    with tarfile.open(artifact, "r:gz") as tar:
        tar.extractall(work, filter="data")
    if _run(["npm", "ci", "--no-audit", "--no-fund"], work).returncode != 0:
        fail("npm ci nieudane")
    if has_build(work) and _run(["npm", "run", "build"], work).returncode != 0:   # wynik builda nie jest w artefakcie (git ls-files)
        fail("npm run build nieudany")
    forge = cli()
    os.environ.setdefault("FORGE_DISABLE_ANALYTICS", "1")
    for name, value in app_variables().items():
        if _run([*forge, *variable_args(fenv, name)], work, secret=value, stdin=value).returncode != 0:
            fail(f"forge variables set {name} nieudane")
    if _run([*forge, "deploy", "--environment", fenv, "--non-interactive"], work).returncode != 0:
        fail(f"forge deploy -e {fenv} nieudany")
    if _run([*forge, *install_args(site, fenv, product, upgrade=True)], work).returncode != 0:
        log(f"brak instalacji {fenv} na {site} - pierwsza instalacja")
        if _run([*forge, *install_args(site, fenv, product, upgrade=False)], work).returncode != 0:
            fail(f"forge install -e {fenv} na {site} nieudany")
    log(f"Forge: wdrozono na {fenv} ({site})")
