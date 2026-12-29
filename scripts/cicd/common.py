"""Wspolne narzedzia platformy CI/CD (symulacja): konfiguracja, HTTP, klienci GitHub i Jira."""
from __future__ import annotations

import atexit
import base64
import datetime as _dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

PLATFORM_DIR = Path(__file__).resolve().parents[2]
KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def log(msg) -> None:
    print(msg, flush=True)


def fail(msg: str, code: int = 1) -> None:
    print(f"::error::{msg}", flush=True)
    sys.exit(code)


def load_yaml(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


_CFG = None


def config() -> dict:
    global _CFG
    if _CFG is None:
        _CFG = load_yaml(PLATFORM_DIR / "config.yaml")
    return _CFG


def catalog() -> list:
    return load_yaml(PLATFORM_DIR / "catalog.yaml").get("components") or []


def jira_project() -> str:
    """Domyslny projekt Jira (onboarding bez wskazanego projektu, komponenty z katalogu bez jira_project)."""
    return os.environ.get("JIRA_PROJECT") or config()["jira"]["project"]


def key_project(key: str) -> str:
    """CCD2-14 -> CCD2."""
    return key.rsplit("-", 1)[0]


def component_project(entry: dict) -> str:
    """Projekt Jira (zespol), do ktorego nalezy komponent - jedyny, ktorego Release go wydaje."""
    return entry.get("jira_project") or jira_project()


def owner_of(comp: str):
    """Projekt Jira komponentu z katalogu albo None, gdy komponentu nie ma w katalogu."""
    return next((component_project(c) for c in catalog() if c["name"] == comp), None)


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def run_url() -> str:
    srv = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    rid = os.environ.get("GITHUB_RUN_ID", "")
    return f"{srv}/{repo}/actions/runs/{rid}" if repo and rid else ""


def current_repo_name() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY")
    return repo.split("/", 1)[1] if repo else Path.cwd().name


def set_output(name: str, value) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")
    log(f"output {name}={value}")


def keys_in(text: str) -> list:
    out = []
    for k in KEY_RE.findall(text or ""):
        if k not in out:
            out.append(k)
    return out


def first_line(msg: str) -> str:
    return (msg or "").splitlines()[0] if msg else ""


def parse_semver(v: str):
    m = SEMVER_RE.match((v or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)


def semver_key(v: str) -> tuple:
    p = parse_semver(v)
    return p[:3] if p else (-1, -1, -1)


def version_ge(a: str, b: str) -> bool:
    return semver_key(a) >= semver_key(b)


def topo_sort(nodes, deps: dict) -> list:
    """Kolejnosc wdrozen: dostawca przed konsumentem. deps = {wezel: [dostawcy]}; cykl -> ValueError."""
    nodes = list(nodes)
    order, state = [], {}

    def visit(n, stack):
        if state.get(n) == "done":
            return
        if state.get(n) == "visiting":
            raise ValueError("cykl zaleznosci: " + " -> ".join(stack + [n]))
        state[n] = "visiting"
        for d in deps.get(n, []):
            if d in nodes:
                visit(d, stack + [n])
        state[n] = "done"
        order.append(n)

    for n in sorted(nodes):
        visit(n, [])
    return order


def fix_versions(issue) -> list:
    return [v["name"] for v in ((issue or {}).get("fields") or {}).get("fixVersions") or []]


class HttpError(Exception):
    def __init__(self, status: int, body: str, url: str):
        super().__init__(f"HTTP {status} {url}: {body[:500]}")
        self.status, self.body, self.url = status, body, url


# --- oszczedzanie limitu API GitHub (App platformy: 5000 zapytan/h na instalacje, wspolne dla wszystkich workflow)
GH_API = "https://api.github.com"
RATE: dict = {}                      # ostatni znany stan limitu core: remaining, limit, reset (epoch)
RATE_WAIT_MAX = int(os.environ.get("GH_RATE_WAIT_MAX", "600"))   # dluzej -> blad z godzina odnowienia (job do ponowienia)
RATE_WARN = 0.2                      # ostrzezenie w logu ponizej 20% limitu
ETAGS: dict = {}                     # url -> {"etag", "status", "body", "link"}: zapytania warunkowe (304 nie zuzywa limitu)
ETAG_FILE = os.environ.get("GH_HTTP_CACHE", "")   # plik cache miedzy uruchomieniami (actions/cache), pusty = tylko w procesie
ETAG_MAX = 3000


def _lower(headers) -> dict:
    return {k.lower(): v for k, v in dict(headers or {}).items()}


def _track_rate(url: str, headers) -> None:
    hl = _lower(headers)
    if url.startswith(GH_API) and "x-ratelimit-remaining" in hl and hl.get("x-ratelimit-resource", "core") == "core":
        RATE.update(remaining=int(hl["x-ratelimit-remaining"]), limit=int(hl.get("x-ratelimit-limit") or 0),
                    reset=int(hl.get("x-ratelimit-reset") or 0))


def rate_wait(status: int, headers, body: str = "", now: float | None = None):
    """Odpowiedz limitu GitHub -> ile sekund czekac (None = to nie limit). Pierwotny: x-ratelimit-remaining 0 -> do resetu;
    wtorny: retry-after albo 60 s."""
    if status not in (403, 429):
        return None
    hl, now = _lower(headers), time.time() if now is None else now
    if "retry-after" in hl:
        return float(hl["retry-after"])
    if hl.get("x-ratelimit-remaining") == "0":
        return max(0.0, int(hl.get("x-ratelimit-reset") or 0) - now) + 5
    if "secondary rate limit" in (body or "").lower():
        return 60.0
    return None


def _hhmm(epoch: float) -> str:
    return time.strftime("%H:%M UTC", time.gmtime(epoch))


def rate_summary() -> str:
    """Stan limitu po zadaniu (log) - ostrzezenie ponizej RATE_WARN."""
    if not RATE.get("limit"):
        return ""
    msg = f"limit API GitHub: zostalo {RATE['remaining']}/{RATE['limit']}, odnowienie {_hhmm(RATE['reset'])}"
    return f"::warning::{msg}" if RATE["remaining"] < RATE_WARN * RATE["limit"] else msg


def _load_etags() -> None:
    if ETAG_FILE and os.path.isfile(ETAG_FILE):
        try:
            with open(ETAG_FILE, encoding="utf-8") as f:
                ETAGS.update(json.load(f))
        except (OSError, ValueError):
            pass


def _save_etags() -> None:
    if ETAG_FILE and ETAGS:
        keep = dict(list(ETAGS.items())[-ETAG_MAX:])
        with open(ETAG_FILE, "w", encoding="utf-8") as f:
            json.dump(keep, f)


def _at_exit() -> None:
    _save_etags()
    s = rate_summary()
    if s:
        print(s, flush=True)


_load_etags()
atexit.register(_at_exit)


def http(method: str, url: str, headers=None, body=None, raw: bool = False, retries: int = 3):
    data, h = None, dict(headers or {})
    if body is not None and not isinstance(body, (bytes, bytearray)):
        data = json.dumps(body).encode("utf-8")
        h.setdefault("Content-Type", "application/json")
    elif body is not None:
        data = bytes(body)
    cacheable = method == "GET" and not raw and url.startswith(GH_API)
    cached = ETAGS.get(url) if cacheable else None
    if cached:
        h["If-None-Match"] = cached["etag"]
    attempt = waits = 0
    while True:
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                payload = r.read()
                _track_rate(url, r.headers)
                if raw:
                    return r.status, payload, dict(r.headers)
                if cacheable and r.headers.get("ETag"):
                    ETAGS.pop(url, None)
                    ETAGS[url] = {"etag": r.headers["ETag"], "status": r.status, "body": payload.decode("utf-8", "replace"),
                                  "link": r.headers.get("Link") or ""}
                return r.status, (json.loads(payload) if payload else None), dict(r.headers)
        except urllib.error.HTTPError as e:
            if e.code == 304 and cached:   # bez zmian od ostatniego odczytu - nie liczy sie do limitu
                _track_rate(url, e.headers)
                text = cached["body"]
                return cached["status"], (json.loads(text) if text else None), {"Link": cached.get("link", "")}
            payload = e.read().decode("utf-8", "replace")
            _track_rate(url, e.headers)
            wait = rate_wait(e.code, e.headers, payload) if url.startswith(GH_API) else None
            if wait is not None:
                until = _hhmm(time.time() + wait)
                if wait <= RATE_WAIT_MAX and waits < 3:
                    log(f"::warning::limit API GitHub wyczerpany - czekam {int(wait)} s (do {until})")
                    time.sleep(wait)
                    waits += 1
                    continue
                raise HttpError(e.code, f"limit API GitHub wyczerpany - odnowi sie o {until}; uruchom zadanie ponownie "
                                        f"po tym czasie ({payload[:200]})", url) from None
            if e.code >= 500 and attempt < retries - 1:
                attempt += 1
                time.sleep(3 * attempt)
                continue
            raise HttpError(e.code, payload, url) from None
        except urllib.error.URLError:
            if attempt < retries - 1:
                attempt += 1
                time.sleep(3 * attempt)
                continue
            raise


def _next_link(link):
    if not link:
        return None
    for part in link.split(","):
        seg = part.split(";")
        if len(seg) > 1 and 'rel="next"' in seg[1]:
            return seg[0].strip().strip("<>")
    return None


def q(ref: str) -> str:
    return urllib.parse.quote(ref, safe="/")


class GitHub:
    API = "https://api.github.com"

    def __init__(self, token=None, owner=None):
        self.token = token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.owner = owner or os.environ.get("GITHUB_REPOSITORY_OWNER") or (config().get("github") or {}).get("org")

    def _h(self) -> dict:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cicd-platform"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def req(self, method: str, path: str, body=None):
        url = path if path.startswith("http") else self.API + path
        return http(method, url, self._h(), body)[1]

    def get(self, path: str):
        return self.req("GET", path)

    def paginate(self, path: str, key=None, limit: int = 1000) -> list:
        url, out = self.API + path, []
        while url and len(out) < limit:
            _, data, headers = http("GET", url, self._h())
            items = (data or {}).get(key) if key else data
            out.extend(items or [])
            url = _next_link(headers.get("Link") or headers.get("link"))
        return out[:limit]

    def repo(self, name: str) -> str:
        return f"/repos/{self.owner}/{name}"

    def get_file(self, repo: str, path: str, ref: str = "main"):
        try:
            d = self.get(f"{self.repo(repo)}/contents/{q(path)}?ref={urllib.parse.quote(ref, safe='')}")
        except HttpError as e:
            if e.status == 404:
                return None, None
            raise
        return base64.b64decode(d["content"]).decode("utf-8"), d["sha"]

    def put_file(self, repo: str, path: str, text: str, message: str, sha=None, branch: str = "main"):
        body = {"message": message, "content": base64.b64encode(text.encode("utf-8")).decode("ascii"), "branch": branch}
        if sha:
            body["sha"] = sha
        return self.req("PUT", f"{self.repo(repo)}/contents/{q(path)}", body)

    def compare(self, repo: str, base: str, head: str) -> list:
        return (self.get(f"{self.repo(repo)}/compare/{q(base)}...{q(head)}") or {}).get("commits") or []

    def commits(self, repo: str, ref: str, limit: int = 300) -> list:
        return self.paginate(f"{self.repo(repo)}/commits?sha={q(ref)}&per_page=100", limit=limit)

    def commit(self, repo: str, ref: str) -> dict:
        return self.get(f"{self.repo(repo)}/commits/{q(ref)}")

    def branch_sha(self, repo: str, branch: str):
        try:
            return self.get(f"{self.repo(repo)}/branches/{q(branch)}")["commit"]["sha"]
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def branches(self, repo: str, prefix: str = "") -> list:
        return [b["name"] for b in self.paginate(f"{self.repo(repo)}/branches?per_page=100") if b["name"].startswith(prefix)]

    def security_alerts(self, repo: str, ref: str = "main") -> list:
        """Otwarte alerty bezpieczenstwa: Dependabot (galaz domyslna) + code scanning (ref).
        Zwraca [{"tool", "severity", "id", "title", "where", "url"}]; HttpError 403/404 przy braku uprawnien App."""
        out = []
        for a in self.paginate(f"{self.repo(repo)}/dependabot/alerts?state=open&per_page=100"):
            adv, vul = a.get("security_advisory") or {}, a.get("security_vulnerability") or {}
            out.append({"tool": "Dependabot", "severity": (vul.get("severity") or adv.get("severity") or "").lower(),
                        "id": adv.get("cve_id") or adv.get("ghsa_id") or str(a.get("number")),
                        "title": f"{(vul.get('package') or {}).get('name', '?')} {vul.get('vulnerable_version_range', '')}".strip(),
                        "where": (a.get("dependency") or {}).get("manifest_path", ""), "url": a.get("html_url", "")})
        try:
            cs = self.paginate(f"{self.repo(repo)}/code-scanning/alerts?state=open&per_page=100&ref={q('refs/heads/' + ref)}")
        except HttpError as e:
            if e.status != 404 or "no analysis" not in e.body.lower():
                raise
            cs = []   # repo bez analizy code scanning
        for a in cs:
            rule, loc = a.get("rule") or {}, ((a.get("most_recent_instance") or {}).get("location") or {})
            out.append({"tool": (a.get("tool") or {}).get("name", "code scanning"),
                        "severity": (rule.get("security_severity_level") or rule.get("severity") or "").lower(),
                        "id": rule.get("id", ""), "title": rule.get("description", ""),
                        "where": f"{loc.get('path', '')}:{loc.get('start_line', '')}", "url": a.get("html_url", "")})
        return out

    def tags(self, repo: str) -> list:
        return [t["name"] for t in self.paginate(f"{self.repo(repo)}/tags?per_page=100")]

    def release_by_tag(self, repo: str, tag: str):
        try:
            return self.get(f"{self.repo(repo)}/releases/tags/{q(tag)}")
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def exists(self, repo: str) -> bool:
        try:
            self.get(self.repo(repo))
            return True
        except HttpError as e:
            if e.status == 404:
                return False
            raise

    def dispatch(self, repo: str, workflow: str, ref: str, inputs: dict) -> None:
        self.req("POST", f"{self.repo(repo)}/actions/workflows/{workflow}/dispatches", {"ref": ref, "inputs": inputs})

    def find_run(self, repo: str, workflow: str, marker: str, timeout: int = 300) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            runs = self.get(f"{self.repo(repo)}/actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=30")
            for r in (runs or {}).get("workflow_runs", []):
                if marker in (r.get("display_title") or r.get("name") or ""):
                    return r
            time.sleep(5)
        raise TimeoutError(f"{repo}: nie znaleziono uruchomienia {workflow} z markerem {marker}")

    def wait_run(self, repo: str, run_id: int, timeout: int):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.get(f"{self.repo(repo)}/actions/runs/{run_id}")
            if r.get("status") == "completed":
                return r.get("conclusion") or "unknown", r.get("html_url", "")
            time.sleep(15)
        return "timeout", f"https://github.com/{self.owner}/{repo}/actions/runs/{run_id}"

    def comment_issue(self, repo: str, number, text: str) -> None:
        self.req("POST", f"{self.repo(repo)}/issues/{number}/comments", {"body": text})


class Jira:
    DEFAULT_FIELDS = "summary,status,issuetype,fixVersions,labels,components,project"

    def __init__(self):
        self.base = os.environ["JIRA_BASE_URL"].rstrip("/")
        cred = f"{os.environ['JIRA_USER']}:{os.environ['JIRA_API_TOKEN']}".encode("utf-8")
        self.h = {"Authorization": "Basic " + base64.b64encode(cred).decode("ascii"), "Accept": "application/json"}

    def req(self, method: str, path: str, body=None):
        return http(method, self.base + path, self.h, body)[1]

    def issue(self, key: str, fields: str = DEFAULT_FIELDS, expand: str = ""):
        path = f"/rest/api/2/issue/{key}?fields={fields}" + (f"&expand={expand}" if expand else "")
        try:
            return self.req("GET", path)
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def search(self, jql: str, fields: str = "summary,status") -> list:
        out, token = [], None
        while True:
            params = {"jql": jql, "fields": fields, "maxResults": 100}
            if token:
                params["nextPageToken"] = token
            d = self.req("GET", "/rest/api/3/search/jql?" + urllib.parse.urlencode(params)) or {}
            out.extend(d.get("issues") or [])
            token = d.get("nextPageToken")
            if not token:
                return out

    def transition_to(self, key: str, status: str) -> bool:
        cur = self.issue(key, "status")["fields"]["status"]["name"]
        if cur.lower() == status.lower():
            return False
        ts = self.req("GET", f"/rest/api/2/issue/{key}/transitions")["transitions"]
        t = next((t for t in ts if t["to"]["name"].lower() == status.lower()), None)
        if not t:
            raise RuntimeError(f"{key}: brak przejscia {cur} -> {status} (ustaw w workflow Jira przejscie globalne do '{status}')")
        try:
            self.req("POST", f"/rest/api/2/issue/{key}/transitions", {"transition": {"id": t["id"]}})
        except HttpError:
            # rownolegly przebieg (np. dwa PR-y tej samej Story otwarte naraz) mogl juz przeniesc zadanie
            if self.issue(key, "status")["fields"]["status"]["name"].lower() == status.lower():
                log(f"Jira {key}: juz {status} (przeniesione rownolegle)")
                return False
            raise
        log(f"Jira {key}: {cur} -> {status}")
        return True

    def transitions(self, key: str) -> list:
        return self.req("GET", f"/rest/api/2/issue/{key}/transitions")["transitions"]

    def do_transition(self, key: str, transition_id: str) -> None:
        self.req("POST", f"/rest/api/2/issue/{key}/transitions", {"transition": {"id": transition_id}})

    def comment(self, key: str, text: str) -> None:
        self.req("POST", f"/rest/api/2/issue/{key}/comment", {"body": text})

    def comments(self, key: str) -> list:
        return (self.req("GET", f"/rest/api/2/issue/{key}/comment?maxResults=1000") or {}).get("comments") or []

    def get_project(self, key: str):
        """Projekt Jira po kluczu (np. CCD2) albo None, gdy nie istnieje."""
        try:
            return self.req("GET", f"/rest/api/2/project/{key}")
        except HttpError as e:
            if e.status == 404:
                return None
            raise

    def ensure_component(self, project: str, name: str) -> None:
        comps = self.req("GET", f"/rest/api/2/project/{project}/components") or []
        if any(c["name"] == name for c in comps):
            return
        self.req("POST", "/rest/api/2/component", {"name": name, "project": project, "description": "Repozytorium GitHub (platforma CI/CD)"})
        log(f"Jira: utworzono komponent {name} w projekcie {project}")

    def add_component(self, key: str, name: str, notify: bool = False) -> bool:
        issue = self.issue(key, "components,project")
        if issue is None:
            return False
        if any(c["name"] == name for c in issue["fields"].get("components") or []):
            return False
        self.ensure_component(issue["fields"]["project"]["key"], name)
        body = {"update": {"components": [{"add": {"name": name}}]}}
        try:
            self.req("PUT", f"/rest/api/2/issue/{key}?notifyUsers={'true' if notify else 'false'}", body)
        except HttpError as e:
            if e.status in (400, 403) and not notify:
                self.req("PUT", f"/rest/api/2/issue/{key}", body)
            else:
                raise
        log(f"Jira {key}: dopisano komponent {name}")
        return True

    def release_version(self, project: str, name: str) -> None:
        for v in self.req("GET", f"/rest/api/2/project/{project}/versions") or []:
            if v["name"] == name and not v.get("released"):
                self.req("PUT", f"/rest/api/2/version/{v['id']}", {"released": True, "releaseDate": _dt.date.today().isoformat()})
                log(f"Jira: wersja {name} oznaczona jako released")

    def unrelease_version(self, project: str, name: str) -> None:
        for v in self.req("GET", f"/rest/api/2/project/{project}/versions") or []:
            if v["name"] == name and v.get("released"):
                self.req("PUT", f"/rest/api/2/version/{v['id']}", {"released": False})
                log(f"Jira: wersja {name} z powrotem unreleased (rollback PROD)")

    def field_id(self, name: str):
        """Id pola po nazwie (np. 'Zależności' -> customfield_10067) albo None."""
        if not hasattr(self, "_fields"):
            self._fields = {f["name"]: f["id"] for f in self.req("GET", "/rest/api/2/field") or []}
        return self._fields.get(name)

    def set_field(self, key: str, name: str, value) -> None:
        """Ustawia pole po nazwie, bez powiadomien (pole platformy, np. tabela zaleznosci)."""
        fid = self.field_id(name)
        if not fid:
            raise RuntimeError(f"brak pola '{name}' w Jira (scripts/jira_deps_field.py w repo symulacji je tworzy)")
        body = {"fields": {fid: value}}
        try:
            self.req("PUT", f"/rest/api/2/issue/{key}?notifyUsers=false", body)
        except HttpError as e:
            if e.status in (400, 403):   # notifyUsers=false wymaga uprawnien admina - ponow z powiadomieniem
                self.req("PUT", f"/rest/api/2/issue/{key}", body)
            else:
                raise

    def update_comment(self, key: str, comment_id: str, text: str) -> None:
        self.req("PUT", f"/rest/api/2/issue/{key}/comment/{comment_id}", {"body": text})

    def status_history(self, key: str) -> list:
        d = self.issue(key, "status", expand="changelog") or {}
        out = []
        for h in (d.get("changelog") or {}).get("histories", []):
            for it in h.get("items", []):
                if it.get("field") == "status":
                    out.append((h.get("created", ""), (h.get("author") or {}).get("displayName", ""), it.get("fromString"), it.get("toString")))
        return sorted(out)


def component_deps(gh: GitHub, comp: str, ref: str) -> list:
    """[(dostawca, minVersion)] z component.yaml komponentu na danym ref."""
    text, _ = gh.get_file(comp, "component.yaml", ref)
    data = yaml.safe_load(text) if text else {}
    out = []
    for d in (data or {}).get("dependsOn") or []:
        if isinstance(d, dict) and d.get("component"):
            out.append((d["component"], str(d.get("minVersion", "0.0.0"))))
    return out
