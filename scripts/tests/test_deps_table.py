import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import deps_table  # noqa: E402
import gate  # noqa: E402
from common import config  # noqa: E402

JC = config()["jira"]
WEB_YAML = 'name: app-web\ndependsOn: [{"component": "app-api", "minVersion": "0.2.0"}]\n'
API_YAML = "name: app-api\ndependsOn: []\n"


def issue(key, status=JC["ready_for_uat"], fvs=("R1",), itype="Story"):
    return {"key": key, "fields": {"issuetype": {"name": itype}, "status": {"name": status},
                                   "fixVersions": [{"name": v} for v in fvs], "labels": [], "components": []}}


class FakeGH:
    def __init__(self, files=None, main_commits=None):
        self.files = files or {}
        self.main_commits = main_commits or {}

    def get_file(self, repo, path, ref="main"):
        return self.files.get((repo, path)), "sha"

    def security_alerts(self, repo, ref="main"):
        return []

    def branches(self, repo, prefix=""):
        return ["release/0.1"]

    def compare(self, repo, base, head):
        return [{"sha": f"s{i}", "commit": {"message": m}, "author": {"login": "dev"}}
                for i, m in enumerate(self.main_commits.get(repo, []))]


class FakeJira:
    def __init__(self, issues, vmap=None):
        self.issues, self.vmap, self.fields = issues, vmap, {}

    def issue(self, key, fields="", expand=""):
        return self.issues.get(key)

    def comments(self, key):
        if not self.vmap:
            return []
        return [{"id": "1", "body": f"{gate.MAP_MARKER}\n{{code:json}}\n{json.dumps(self.vmap)}\n{{code}}"}]

    def set_field(self, key, name, value):
        self.fields[(key, name)] = value

    def search(self, jql, fields=""):
        self.jql = jql
        return [{"key": "CCD-11"}, {"key": "CCD-20"}]


class DepsTableTest(unittest.TestCase):
    def setUp(self):
        self.env = {}
        self._orig = (deps_table.env_state.version, deps_table.catalog)
        deps_table.env_state.version = lambda gh, env, comp: self.env.get((env, comp))
        deps_table.catalog = lambda: [{"name": "app-api", "jira_project": "CCD"}, {"name": "app-web", "jira_project": "CCD"}]

    def tearDown(self):
        deps_table.env_state.version, deps_table.catalog = self._orig

    def ctx(self, issues, vmap=None, main_commits=None):
        files = {("app-web", "component.yaml"): WEB_YAML, ("app-api", "component.yaml"): API_YAML}
        return gate.Ctx(FakeGH(files, main_commits), FakeJira(issues, vmap), config())

    def test_after_cut_provider_in_release_is_ordered_first(self):
        vmap = {"app-web": {"version": "0.2.0", "branch": "release/0.2", "keys": ["CCD-13"]},
                "app-api": {"version": "0.2.0", "branch": "release/0.2", "keys": ["CCD-12"]}}
        self.env = {("uat", "app-api"): "0.1.0", ("prod", "app-api"): "none"}
        t = deps_table.build(self.ctx({"CCD-11": issue("CCD-11", itype="Release")}, vmap), "CCD-11")
        self.assertEqual(t["order"], ["app-api", "app-web"])
        self.assertEqual(t["source"], "mapa wersji")
        api, web = t["rows"]
        self.assertIn("brak zaleznosci", api["state"])
        self.assertEqual(web["requires"], "app-api >= 0.2.0")
        self.assertEqual(web["tasks"], "[CCD-12]")
        self.assertTrue(web["state"].startswith(deps_table.WAIT))
        self.assertIn("UAT: 0.1.0", web["where"])

    def test_provider_tasks_not_ready_block(self):
        comps = {"app-api": {"version": "0.2.0", "ref": "s", "keys": ["CCD-12"], "bad": {"CCD-12": "status In Progress"}}}
        env = {"uat": {"app-api": "0.1.0"}, "prod": {}}
        r = deps_table.dep_row(self.ctx({}), comps, "R1", {}, "CCD", "app-api", "0.2.0", env)
        self.assertTrue(r["state"].startswith(deps_table.BAD))
        self.assertIn("[CCD-12] (x) status In Progress", r["tasks"])

    def test_unsatisfied_provider_outside_release_lists_main_tasks(self):
        ctx = self.ctx({"CCD-12": issue("CCD-12", status="In Progress"), "CCD-15": issue("CCD-15")},
                       main_commits={"app-api": ["CCD-12 degraded (#6)", "CCD-15 logi (#7)"]})
        env = {"uat": {"app-api": "0.1.0"}, "prod": {"app-api": "0.1.0"}}
        r = deps_table.dep_row(ctx, {}, "R1", {"app-api": "CCD2"}, "CCD", "app-api", "0.2.0", env)
        self.assertTrue(r["state"].startswith(deps_table.BAD))
        self.assertIn("[CCD-12] (x)", r["tasks"])
        self.assertIn("[CCD-15]", r["tasks"])
        self.assertNotIn("[CCD-15] (x)", r["tasks"])
        self.assertIn("zespol CCD2", r["where"])          # dostawca innego zespolu

    def test_satisfied_on_prod_needs_nothing(self):
        env = {"uat": {"app-api": "0.2.0"}, "prod": {"app-api": "0.2.1"}}
        r = deps_table.dep_row(self.ctx({}), {}, "R1", {}, "CCD", "app-api", "0.2.0", env)
        self.assertTrue(r["state"].startswith(deps_table.OK))
        self.assertEqual(r["tasks"], deps_table.NONE)

    def test_satisfied_only_on_uat_warns_about_prod(self):
        env = {"uat": {"app-api": "0.2.0"}, "prod": {"app-api": "0.1.0"}}
        r = deps_table.dep_row(self.ctx({}), {}, "R1", {}, "CCD", "app-api", "0.2.0", env)
        self.assertTrue(r["state"].startswith(deps_table.WAIT))
        self.assertIn("przed PROD", r["state"])

    def test_refresh_writes_field_and_survives_errors(self):
        vmap = {"app-api": {"version": "0.2.0", "branch": "release/0.2", "keys": ["CCD-12"]}}
        ctx = self.ctx({"CCD-11": issue("CCD-11", itype="Release")}, vmap)
        text = deps_table.refresh(ctx, "CCD-11")
        field = JC["release"]["deps_field"]
        self.assertEqual(ctx.jira.fields[("CCD-11", field)], text)
        self.assertIn("||#||Komponent||", text)
        self.assertIn("Kolejnosc wdrozenia: app-api", text)
        text = deps_table.refresh(self.ctx({}), "CCD-99")      # Release nie istnieje -> komunikat, nie wyjatek
        self.assertIn("nie udalo sie wyliczyc", text)

    def test_open_releases_skips_given(self):
        j = FakeJira({})
        self.assertEqual(deps_table.open_releases(j, config(), skip=["CCD-11"]), ["CCD-20"])
        self.assertIn('status not in ("Done", "Rejected")', j.jql)   # zamkniete i odrzucone Release pomijane


class SecuritySectionTest(unittest.TestCase):
    def test_security_section_warns_not_blocks(self):
        sec = {"app-web": {"rows": [("critical", "CRITICAL Pillow < 9.0.1: 6 Critical (CVE-1)"), ("medium", "MEDIUM jinja2 < 2.11.3: 5 Medium (CVE-2)")],
                           "loose": [], "error": None},
               "app-api": {"rows": [], "loose": [], "error": None}}
        lines = deps_table.security_lines(sec, config())
        self.assertIn("nie blokuje odciecia", lines[0])
        self.assertIn(f"* {deps_table.WAIT} app-web: CRITICAL Pillow < 9.0.1: 6 Critical (CVE-1)", lines)
        self.assertTrue(any("nizsze poziomy" in l and "MEDIUM jinja2 < 2.11.3" in l for l in lines))
        self.assertIn(f"* {deps_table.OK} app-api: brak otwartych podatnosci", lines)
        hard = {**config(), "security": {**config()["security"], "block_cut": True}}
        self.assertIn(f"* {deps_table.BAD} app-web: CRITICAL Pillow < 9.0.1: 6 Critical (CVE-1)", deps_table.security_lines(sec, hard))


if __name__ == "__main__":
    unittest.main()
