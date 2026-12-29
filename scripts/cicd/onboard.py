"""Onboarding komponentu: repo z szablonu, placeholdery, ustawienia, rulesets, environments, Jira, katalog.

  python onboard.py create            # dane z ISSUE_BODY (formularz) albo IN_NAME / IN_TEAM / IN_DEPENDS
  python onboard.py protect --repo X  # tylko rulesets + environments (idempotentnie)
  python onboard.py protect-platform  # rulesets dla repo platform i env-state, oznaczenie szablonu
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import GitHub, HttpError, Jira, config, fail, jira_project, log  # noqa: E402

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{2,39}$")
TEXT_EXT = (".yml", ".yaml", ".md", ".json", ".txt", ".py", ".sql")


def name_error(name: str) -> str:
    """Pusty string = nazwa poprawna. Komponenty musza miec prefiks z config.yaml (github.component_prefix)."""
    prefix = config()["github"].get("component_prefix", "")
    if not NAME_RE.match(name):
        return f"nieprawidlowa nazwa komponentu {name!r} (male litery, cyfry, '-', 3-40 znakow)"
    if prefix and (not name.startswith(prefix) or len(name) <= len(prefix)):
        return f"nazwa komponentu {name!r} musi zaczynac sie od '{prefix}' (np. {prefix}api) - odroznienie od repo platformy"
    return ""


def parse_issue_body(body: str) -> dict:
    fields, cur = {}, None
    for line in (body or "").splitlines():
        if line.startswith("### "):
            cur = line[4:].strip()
            fields[cur] = ""
        elif cur is not None:
            fields[cur] += line + "\n"
    return {k: v.strip() for k, v in fields.items() if v.strip() and v.strip() != "_No response_"}


def parse_depends(text: str) -> list:
    out = []
    for item in re.split(r"[,\n]", text or ""):
        item = item.strip()
        if not item:
            continue
        name, _, minv = item.partition(">=")
        out.append({"component": name.strip(), "minVersion": (minv.strip() or "0.0.0")})
    return out


def pr_rule() -> dict:
    return {"type": "pull_request", "parameters": {
        "required_approving_review_count": 0, "dismiss_stale_reviews_on_push": False, "require_code_owner_review": False,
        "require_last_push_approval": False, "required_review_thread_resolution": False, "allowed_merge_methods": ["squash"]}}


def checks_rule(context: str) -> dict:
    return {"type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": False, "required_status_checks": [{"context": context}]}}


def bypass() -> list:
    return [{"actor_id": int(os.environ["PLATFORM_APP_ID"]), "actor_type": "Integration", "bypass_mode": "always"}]


def ensure_ruleset(gh: GitHub, repo: str, name: str, include: list, rules: list) -> None:
    body = {"name": name, "target": "branch", "enforcement": "active",
            "conditions": {"ref_name": {"include": include, "exclude": []}},
            "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}, *rules], "bypass_actors": bypass()}
    existing = {r["name"]: r["id"] for r in gh.get(f"{gh.repo(repo)}/rulesets") or []}
    if name in existing:
        gh.req("PUT", f"{gh.repo(repo)}/rulesets/{existing[name]}", body)
    else:
        gh.req("POST", f"{gh.repo(repo)}/rulesets", body)
    log(f"{repo}: ruleset {name}")


def ensure_env(gh: GitHub, repo: str, env: str, branches: list, reviewers: list, prevent_self: bool) -> None:
    body = {"deployment_branch_policy": {"protected_branches": False, "custom_branch_policies": True}}
    if reviewers:
        body["reviewers"] = [{"type": "User", "id": gh.get(f"/users/{u}")["id"]} for u in reviewers]
        body["prevent_self_review"] = prevent_self
    gh.req("PUT", f"{gh.repo(repo)}/environments/{env}", body)
    pol = gh.get(f"{gh.repo(repo)}/environments/{env}/deployment-branch-policies") or {}
    have = [p["name"] for p in pol.get("branch_policies", [])]
    for b in branches:
        if b not in have:
            gh.req("POST", f"{gh.repo(repo)}/environments/{env}/deployment-branch-policies", {"name": b, "type": "branch"})
    log(f"{repo}: environment {env} <- {', '.join(branches)}" + (f", zatwierdzajacy: {', '.join(reviewers)}" if reviewers else ""))


def protect_component(gh: GitHub, repo: str) -> None:
    gc, envs = config()["github"], config()["environments"]
    ensure_ruleset(gh, repo, "platform-main", ["~DEFAULT_BRANCH"], [pr_rule(), checks_rule(gc["ci_check_context"])])
    ensure_ruleset(gh, repo, "platform-release", ["refs/heads/release/**"], [pr_rule(), checks_rule(gc["ci_check_context"])])
    for env, branches in envs.items():
        ensure_env(gh, repo, env, branches, gc.get("prod_reviewers") or [] if env == "prod" else [], bool(gc.get("prevent_self_review")))


def protect_platform(gh: GitHub) -> None:
    gc = config()["github"]
    ensure_ruleset(gh, gc["platform_repo"], "platform-main", ["~DEFAULT_BRANCH"], [pr_rule(), checks_rule(gc["platform_check_context"])])
    ensure_ruleset(gh, gc["env_state_repo"], "platform-main", ["~DEFAULT_BRANCH"], [pr_rule()])
    gh.req("PATCH", gh.repo(gc["template_repo"]), {"is_template": True})
    log(f"{gc['template_repo']}: oznaczone jako template")


def wait_for_main(gh: GitHub, repo: str, timeout: int = 120) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if gh.branch_sha(repo, "main"):
            return
        time.sleep(3)
    fail(f"{repo}: galaz main nie pojawila sie po wygenerowaniu z szablonu")


def configure_placeholders(gh: GitHub, repo: str, values: dict) -> None:
    """Jeden commit z podmiana placeholderow (__ORG__, __NAME__, ...) we wszystkich plikach tekstowych."""
    r = gh.repo(repo)
    base_sha = gh.get(f"{r}/git/ref/heads/main")["object"]["sha"]
    tree_sha = gh.get(f"{r}/git/commits/{base_sha}")["tree"]["sha"]
    entries = []
    for t in gh.get(f"{r}/git/trees/{tree_sha}?recursive=1")["tree"]:
        if t["type"] != "blob" or not (t["path"].endswith(TEXT_EXT) or t["path"] == "VERSION"):
            continue
        text = base64.b64decode(gh.get(f"{r}/git/blobs/{t['sha']}")["content"]).decode("utf-8")
        new = text
        for k, v in values.items():
            new = new.replace(k, v)
        if new != text:
            entries.append({"path": t["path"], "mode": t["mode"], "type": "blob", "content": new})
    if not entries:
        return
    new_tree = gh.req("POST", f"{r}/git/trees", {"base_tree": tree_sha, "tree": entries})
    prefix = config()["github"]["bot_commit_prefix"]
    commit = gh.req("POST", f"{r}/git/commits", {"message": f"{prefix} onboarding: konfiguracja komponentu", "tree": new_tree["sha"], "parents": [base_sha]})
    gh.req("PATCH", f"{r}/git/refs/heads/main", {"sha": commit["sha"]})
    log(f"{repo}: placeholdery podmienione w {len(entries)} plikach")


def add_to_catalog(gh: GitHub, name: str, team: str, project: str) -> None:
    gc = config()["github"]
    text, sha = gh.get_file(gc["platform_repo"], "catalog.yaml", "main")
    data = yaml.safe_load(text or "") or {}
    comps = data.get("components") or []
    if any(c.get("name") == name for c in comps):
        return
    comps.append({"name": name, "team": team, "jira_project": project})
    data["components"] = comps
    header = ("# Katalog komponentow - zrodlo prawdy platformy. Uzupelnia onboarding (workflow onboard).\n"
              "# jira_project = zespol-wlasciciel: tylko Release z tego projektu wydaje komponent, PR-y tylko z kluczami tego projektu.\n")
    gh.put_file(gc["platform_repo"], "catalog.yaml", header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                f"{gc['bot_commit_prefix']} catalog: dodano {name}", sha=sha)
    log(f"catalog.yaml: dodano {name}")


def create() -> None:
    gh, gc = GitHub(), config()["github"]
    body = parse_issue_body(os.environ.get("ISSUE_BODY", ""))
    name = (body.get("Nazwa komponentu") or os.environ.get("IN_NAME") or "").strip()
    team = (body.get("Zespol") or os.environ.get("IN_TEAM") or "").strip()
    deps = parse_depends(body.get("Zaleznosci") or os.environ.get("IN_DEPENDS") or "")
    project = (body.get("Projekt Jira") or os.environ.get("IN_PROJECT") or "").strip().upper() or jira_project()
    issue = os.environ.get("ISSUE_NUMBER") or ""
    err = name_error(name)
    jira = Jira()
    if not err and jira.get_project(project) is None:
        err = f"projekt Jira {project} nie istnieje (pole 'Projekt Jira' = zespol-wlasciciel komponentu)"
    if err:
        if issue:
            gh.comment_issue(gc["platform_repo"], issue, f"Onboarding odrzucony: {err}. Popraw nazwe w tresci issue i dodaj ponownie etykiete `onboard`.")
        fail(err)
    if not team:
        fail("brak zespolu")
    if gh.exists(name):
        log(f"{name}: repo juz istnieje - ponawiam konfiguracje (idempotentnie)")
    else:
        gh.req("POST", f"{gh.repo(gc['template_repo'])}/generate", {
            "owner": gh.owner, "name": name, "private": False, "include_all_branches": False,
            "description": f"Komponent {name} (zespol {team}) - platforma CI/CD (symulacja)"})
        wait_for_main(gh, name)
        configure_placeholders(gh, name, {"__ORG__": gh.owner, "__NAME__": name, "__TEAM__": team, "__DEPENDS_ON__": json.dumps(deps)})
    gh.req("PATCH", gh.repo(name), {"allow_squash_merge": True, "allow_merge_commit": False, "allow_rebase_merge": False,
                                    "delete_branch_on_merge": True, "squash_merge_commit_title": "PR_TITLE",
                                    "squash_merge_commit_message": "BLANK"})
    gh.req("PUT", f"{gh.repo(name)}/topics", {"names": ["platform-component"]})
    protect_component(gh, name)
    try:
        gh.req("PATCH", f"{gh.repo(name)}/code-scanning/default-setup", {"state": "configured"})
    except HttpError as e:
        log(f"::warning::CodeQL default setup nie wlaczony ({e.status})")
    try:   # Dependabot alerts - bramka wydania czyta je dla kazdego komponentu (gate.security_findings)
        gh.req("PUT", f"{gh.repo(name)}/vulnerability-alerts")
    except HttpError as e:
        log(f"::warning::Dependabot alerts nie wlaczone ({e.status}) - wlacz: Settings > Advanced Security > Dependabot alerts")
    jira.ensure_component(project, name)
    add_to_catalog(gh, name, team, project)
    if issue:
        gh.comment_issue(gc["platform_repo"], issue, (
            f"Komponent **{name}** gotowy: https://github.com/{gh.owner}/{name}\n\n"
            "- [x] repo z szablonu (publiczne), placeholdery\n- [x] squash merge, topic `platform-component`\n"
            "- [x] code scanning (CodeQL) i Dependabot alerts\n"
            "- [x] rulesets `platform-main`, `platform-release`\n- [x] environments test / uat / prod\n"
            f"- [x] komponent Jira w projekcie {project}\n- [x] wpis w `catalog.yaml` (wlasciciel: {project})\n\nPierwszy merge do `main` wdrozy komponent na TEST."))
        gh.req("PATCH", f"{gh.repo(gc['platform_repo'])}/issues/{issue}", {"state": "closed"})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["create", "protect", "protect-platform"])
    ap.add_argument("--repo")
    a = ap.parse_args()
    if a.cmd == "create":
        create()
    elif a.cmd == "protect":
        protect_component(GitHub(), a.repo)
    else:
        protect_platform(GitHub())


if __name__ == "__main__":
    main()
