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

Srodowiska wykluczajace sie (FRG-32): aplikacja z app.connect.key moze byc zainstalowana na stronie tylko raz, w jednym
srodowisku. `forgeExclusiveEnvironments: [uat, prod]` w component.yaml: przed instalacja srodowiska na stronie platforma
odinstalowuje z tej strony pozostale srodowiska z listy (deploy UAT usuwa PROD z tej strony i odwrotnie).
CLI konczy odmowe instalacji ("is already installed") kodem 0 - platforma traktuje ja jako blad.

Aplikacje platne (FRG-36): przy `app.licensing.enabled: true` w manifest.yml Atlassian nie pozwala instalowac srodowiska
production z CLI (INSTALL_REJECTED "Installing a licensed app is not permitted") - instalacje i aktualizacje u klientow
robi Marketplace. Deploy PROD takiej aplikacji = tylko `forge deploy -e production`, instalacja na FORGE_SITE pominieta.
TEST/UAT (development/staging) instalowane jak dotad.
"""
from __future__ import annotations

import json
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


def exclusive_environments(app_dir: Path, cfg: dict | None = None) -> list:
    """forgeExclusiveEnvironments z component.yaml (srodowiska platformy) -> nazwy srodowisk Forge. Brak = []."""
    f = app_dir / "component.yaml"
    data = (yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None) or {}
    names = data.get("forgeExclusiveEnvironments") or []
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        fail("component.yaml: forgeExclusiveEnvironments musi byc lista srodowisk platformy (np. [uat, prod])")
    return [forge_env(n, cfg) for n in names]


def licensed(app_dir: Path) -> bool:
    """app.licensing.enabled w manifest.yml (aplikacja platna)."""
    f = app_dir / "manifest.yml"
    data = (yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None) or {}
    lic = ((data.get("app") or {}).get("licensing") or {}) if isinstance(data, dict) else {}
    return isinstance(lic, dict) and lic.get("enabled") is True


def products(app_dir: Path, default: str = "jira") -> list:
    """Produkty do instalacji: app.compatibility z manifestu (aplikacja dla wielu produktow, np. Jira + makro Confluence) -
    najpierw wymagany, potem opcjonalne (Forge instaluje opcjonalny produkt dopiero przy wymaganym); bez niej `default`."""
    f = app_dir / "manifest.yml"
    data = (yaml.safe_load(f.read_text(encoding="utf-8")) if f.is_file() else None) or {}
    comp = ((data.get("app") or {}).get("compatibility") or {}) if isinstance(data, dict) else {}
    if not isinstance(comp, dict) or not comp:
        return [default]
    known = [p for p in comp if p in ("jira", "confluence") and isinstance(comp[p], dict)]
    required = [p for p in known if comp[p].get("required") is True]
    return (required + [p for p in known if p not in required]) if required else [default]


def marketplace_installs(fenv: str, is_licensed: bool) -> bool:
    """Produkcje aplikacji platnej instaluje tylko Marketplace - platforma jej nie instaluje."""
    return is_licensed and fenv == "production"


def parse_installations(text: str) -> list:
    """Wyjscie `forge install list --json` (moze miec przed JSON-em komunikaty CLI) -> lista instalacji."""
    start = (text or "").find("[")
    if start < 0:
        return []
    try:
        data = json.loads(text[start:text.rfind("]") + 1])
    except ValueError:
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def to_uninstall(installations: list, site: str, product: str, fenv: str, exclusive: list) -> list:
    """Srodowiska do odinstalowania z `site` przed instalacja `fenv`: inne srodowiska z grupy wykluczajacej sie."""
    if fenv not in exclusive:
        return []
    out = []
    for x in installations:
        env = x.get("environment") or ""
        if (sites(x.get("site") or "") == [site] and (x.get("product") or "").lower() == product.lower()
                and env in exclusive and env != fenv and env not in out):
            out.append(env)
    return out


REFUSED = "is already installed"


def install_ok(r: subprocess.CompletedProcess) -> bool:
    """Kod 0 i brak odmowy (CLI konczy "Your app is already installed ..." kodem 0)."""
    return r.returncode == 0 and REFUSED not in (r.stdout + r.stderr).lower()


def uninstall_args(site: str, fenv: str, product: str) -> list:
    return ["uninstall", "--site", site, "--product", product, "--environment", fenv, "--non-interactive"]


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
    fenv, default_product = forge_env(env, cfg), (cfg.get("forge") or {}).get("product", "jira")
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
    if marketplace_installs(fenv, licensed(work)):
        msg = (f"Forge: wdrozono na {fenv} - aplikacja platna (app.licensing.enabled): instalacje i aktualizacje przez "
               f"Marketplace, instalacja na {', '.join(targets)} pominieta")
        print(f"::notice::{msg}")
        log(msg)
        return
    prods = products(work, default_product)
    exclusive = exclusive_environments(work, cfg)
    installed = []
    if fenv in exclusive:
        r = _run([*forge, "install", "list", "--json", "--non-interactive"], work)
        if r.returncode != 0:
            fail("forge install list nieudane - nie wiadomo, ktore srodowiska odinstalowac")
        installed = parse_installations(r.stdout)
    failed = []
    def install(site: str, product: str) -> bool:
        other = to_uninstall(installed, site, product, fenv, exclusive)
        if any(_run([*forge, *uninstall_args(site, env, product)], work).returncode != 0 for env in other):
            return False
        if other:
            log(f"{site}/{product}: odinstalowano {', '.join(other)} (forgeExclusiveEnvironments) - instalacja {fenv}")
        if install_ok(_run([*forge, *install_args(site, fenv, product, upgrade=True)], work)):
            return True
        log(f"brak instalacji {fenv} na {site} ({product}) - pierwsza instalacja")
        return install_ok(_run([*forge, *install_args(site, fenv, product, upgrade=False)], work))

    for site in targets:   # kazda strona osobno; blad jednej nie zatrzymuje pozostalych, deploy konczy sie bledem
        for product in prods:   # wymagany produkt pierwszy; jego blad pomija opcjonalne na tej stronie
            if not install(site, product):
                failed.append(f"{site} ({product})")
                break
    if failed:
        fail(f"forge install -e {fenv} nieudany na: {', '.join(failed)} (kod wdrozony; pozostale strony: "
             f"{', '.join(s for s in targets if not any(f.startswith(s) for f in failed)) or '-'})")
    log(f"Forge: wdrozono na {fenv} ({', '.join(targets)}; {', '.join(prods)})")
