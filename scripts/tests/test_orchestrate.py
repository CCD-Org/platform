import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import orchestrate  # noqa: E402

RS = {"planning": "Planning", "ready_for_cut": "Ready for Cut", "ready_for_uat": "Ready for UAT Deployment",
      "in_uat": "In UAT Test", "ready_for_prod": "Ready for PROD", "done": "Done"}
JC = {"allowed_issue_types": ["Story", "Bug"], "ready_for_uat": "Ready for UAT Deployment", "in_uat": "In UAT Test",
      "ready_for_prod": "Ready for PROD", "in_prod": "Done", "release": {"issue_type": "Release", "statuses": RS}}


class PlanTest(unittest.TestCase):
    def test_table(self):
        p = orchestrate.plan
        self.assertEqual(p("deploy", "Ready for UAT Deployment", RS), ("deploy", "uat"))
        self.assertEqual(p("deploy", "Ready for PROD", RS), ("deploy", "prod"))
        self.assertEqual(p("rollback", "In UAT Test", RS), ("rollback", "uat"))
        self.assertEqual(p("rollback", "Done", RS), ("rollback", "prod"))
        self.assertEqual(p("cut", "Ready for Cut", RS), ("cut", ""))
        # druga akcja po sukcesie / zly status = nic
        self.assertIsNone(p("deploy", "In UAT Test", RS))
        self.assertIsNone(p("deploy", "Done", RS))
        self.assertIsNone(p("rollback", "Ready for PROD", RS))
        self.assertIsNone(p("cut", "Planning", RS))

    def test_component_keys(self):
        self.assertEqual(orchestrate.component_keys({"a": {"keys": ["AB-1", "AB-2"]}, "b": {"keys": ["AB-2", "AB-3"]}}),
                         ["AB-1", "AB-2", "AB-3"])
        self.assertEqual(orchestrate.component_keys({"a": {"version": "1.0.0"}}), [])


class FakeJira:
    def __init__(self, statuses):
        self.st = dict(statuses)          # key -> status
        self.comments, self.released = [], []

    def issue(self, key, fields="", expand=""):
        t = "Release" if key == "AB-9" else "Story"
        return {"key": key, "fields": {"status": {"name": self.st[key]}, "issuetype": {"name": t}, "summary": key,
                                       "fixVersions": [{"name": "R-1"}], "labels": []}}

    def search(self, jql, fields=""):
        return [self.issue(k) for k in self.st if k != "AB-9"]

    def transition_to(self, key, status):
        self.st[key] = status

    def comment(self, key, text):
        self.comments.append(text)

    def release_version(self, project, name):
        self.released.append(name)

    def status_history(self, key):
        return []


class OrchestratorRunTest(unittest.TestCase):
    def make(self, statuses, deploy_result="success"):
        o = orchestrate.Orchestrator.__new__(orchestrate.Orchestrator)
        o.jc, o.rs, o.dry = JC, RS, False
        o.timeouts = {"cut": 1, "uat": 1, "prod": 1}
        o.jira = FakeJira(statuses)
        o.gh = type("G", (), {"owner": "O"})()
        self.env = {}
        self.dispatched = []
        vmap = {"app-a": {"version": "0.1.0", "branch": "release/0.1", "keys": ["AB-1"]},
                "app-b": {"version": "0.1.0", "branch": "release/0.1", "keys": ["AB-2"]}}

        def dispatch(comp, wf, ref, inputs, tk, key):
            self.dispatched.append((comp, inputs["mode"]))
            if inputs["mode"] == "deploy" and deploy_result == "success":
                self.env[(inputs["environment"], comp)] = inputs["version"]
            return deploy_result, "url"
        o.dispatch = dispatch
        o.order = lambda vm: ["app-a", "app-b"]
        o.vmap = lambda key: vmap
        o.can_deploy = lambda comp, ref, env: self.missing.get(comp, [])
        o.can_rollback = lambda comp, env: []
        self.missing = {}
        orchestrate.env_state.version = lambda gh, env, comp: self.env.get((env, comp))
        orchestrate.env_state.read = lambda gh, env, comp: {}
        orchestrate.jira_project = lambda: "AB"
        return o

    def test_deploy_uat_moves_only_component_stories_and_is_idempotent(self):
        o = self.make({"AB-9": "Ready for UAT Deployment", "AB-1": "Ready for UAT Deployment",
                       "AB-2": "Ready for UAT Deployment", "AB-3": "Ready for UAT Deployment"})
        o.run("AB-9", "deploy")
        self.assertEqual(o.jira.st["AB-9"], "In UAT Test")
        self.assertEqual((o.jira.st["AB-1"], o.jira.st["AB-2"]), ("In UAT Test", "In UAT Test"))
        self.assertEqual(o.jira.st["AB-3"], "Ready for UAT Deployment")   # w FV, ale bez commitow
        n = len(self.dispatched)
        o.run("AB-9", "deploy")                                             # podwojne klikniecie
        self.assertEqual(len(self.dispatched), n)
        self.assertIn("nic do zrobienia", o.jira.comments[-1])

    def test_failed_deploy_keeps_status_and_stories(self):
        o = self.make({"AB-9": "Ready for UAT Deployment", "AB-1": "Ready for UAT Deployment",
                       "AB-2": "Ready for UAT Deployment"}, deploy_result="failure")
        o.run("AB-9", "deploy")
        self.assertEqual(o.jira.st["AB-9"], "Ready for UAT Deployment")
        self.assertEqual(o.jira.st["AB-1"], "Ready for UAT Deployment")
        self.assertIn("nacisnij Deploy ponownie", o.jira.comments[-1])

    def test_rollback_uat_returns_release_keeps_stories(self):
        o = self.make({"AB-9": "In UAT Test", "AB-1": "In UAT Test", "AB-2": "In UAT Test"})
        self.env = {("uat", "app-a"): "0.1.0", ("uat", "app-b"): "0.1.0"}
        o.run("AB-9", "rollback")
        self.assertEqual(o.jira.st["AB-9"], "Ready for UAT Deployment")
        self.assertEqual(o.jira.st["AB-1"], "In UAT Test")
        self.assertEqual([c for c, m in self.dispatched], ["app-b", "app-a"])   # odwrotna kolejnosc

    def test_prod_blocked_without_signoff(self):
        o = self.make({"AB-9": "Ready for PROD", "AB-1": "Ready for PROD", "AB-2": "In UAT Test"})
        o.run("AB-9", "deploy")
        self.assertEqual(o.jira.st["AB-9"], "Ready for PROD")
        self.assertEqual(self.dispatched, [])
        self.assertIn("AB-2", o.jira.comments[-1])

    def test_can_i_deploy_waits_component_moves_complete_stories_only(self):
        o = self.make({"AB-9": "Ready for UAT Deployment", "AB-1": "Ready for UAT Deployment",
                       "AB-2": "Ready for UAT Deployment"})
        self.missing = {"app-b": [("app-x", "1.0.0", "brak")]}
        o.run("AB-9", "deploy")
        self.assertEqual(self.dispatched, [("app-a", "deploy")])              # app-b czeka, bez rollbacku app-a
        self.assertEqual(o.jira.st["AB-9"], "Ready for UAT Deployment")       # Release bez zmian
        self.assertEqual((o.jira.st["AB-1"], o.jira.st["AB-2"]), ("In UAT Test", "Ready for UAT Deployment"))
        self.assertIn("app-b wymaga app-x >= 1.0.0 (na uat: brak)", o.jira.comments[-1])
        self.missing = {}
        o.run("AB-9", "deploy")                                                # dostawca juz jest -> dokonczenie
        self.assertEqual(self.dispatched[-1], ("app-b", "deploy"))
        self.assertEqual((o.jira.st["AB-9"], o.jira.st["AB-2"]), ("In UAT Test", "In UAT Test"))

    def test_story_key_is_ignored(self):
        o = self.make({"AB-9": "Ready for PROD", "AB-1": "Ready for PROD"})
        o.run("AB-1", "deploy")
        self.assertEqual(self.dispatched, [])
        self.assertEqual(o.jira.comments, [])


class EpicJira:
    """Epik RM-9 z Release AB-9 (zespol AB: app-api, app-web) i XY-9 (zespol XY: app-billing)."""

    def __init__(self, st):
        self.st, self.comments = dict(st), []

    def issue(self, key, fields="", expand=""):
        t = "Epic" if key.startswith("RM-") else ("Release" if key.endswith("-9") else "Story")
        return {"key": key, "fields": {"status": {"name": self.st[key]}, "issuetype": {"name": t}, "summary": key,
                                       "fixVersions": [{"name": "R-1"}], "labels": []}}

    def search(self, jql, fields=""):
        if jql.startswith("parent"):
            return [self.issue(k) for k in ("AB-9", "XY-9")]
        proj = jql.split('"')[1]
        return [self.issue(k) for k in self.st if k.startswith(proj + "-") and not k.endswith("-9")]

    def transition_to(self, key, status):
        self.st[key] = status

    def comment(self, key, text):
        self.comments.append((key, text))

    def release_version(self, project, name):
        pass

    def status_history(self, key):
        return []


class EpicTrainTest(unittest.TestCase):
    """Deploy na Epiku RM: przebiegi po Release zespolow; kolejnosc miedzy zespolami z can-i-deploy."""
    DEPS = {"app-web": [("app-api", "0.4.0"), ("app-billing", "0.1.0")], "app-billing": [("app-api", "0.4.0")], "app-api": []}
    VMAPS = {"AB-9": {"app-api": {"version": "0.4.0", "branch": "release/0.4", "keys": ["AB-1"]},
                      "app-web": {"version": "0.4.0", "branch": "release/0.4", "keys": ["AB-2"]}},
             "XY-9": {"app-billing": {"version": "0.1.0", "branch": "release/0.1", "keys": ["XY-1"]}}}

    def test_epic_deploy_interleaves_teams_by_dependencies(self):
        o = orchestrate.Orchestrator.__new__(orchestrate.Orchestrator)
        o.jc = {**JC, "release": {**JC["release"], "org_project": "RM", "org_issue_type": "Epic"}, "blocked_statuses": ["Rejected"]}
        o.rs, o.dry, o.timeouts, o.cfg, o.gh = RS, False, {"uat": 1}, {}, None
        o.jira = EpicJira({"RM-9": "Ready for UAT Deployment", "AB-9": "Ready for UAT Deployment",
                           "XY-9": "Ready for UAT Deployment", "AB-1": "Ready for UAT Deployment",
                           "AB-2": "Ready for UAT Deployment", "XY-1": "Ready for UAT Deployment"})
        env, order = {}, []

        def dispatch(comp, wf, ref, inputs, tk, key):
            order.append(comp)
            env[comp] = inputs["version"]
            return "success", "url"
        o.dispatch = dispatch
        o.vmap = lambda key: self.VMAPS[key]
        o.order = lambda vm: [c for c in ("app-api", "app-billing", "app-web") if c in vm]
        o.can_deploy = lambda comp, ref, e: [(p, m, env.get(p, "brak")) for p, m in self.DEPS[comp]
                                             if not orchestrate.version_ge(env.get(p, "0.0.0"), m)]
        orchestrate.env_state.version = lambda gh, e, comp: env.get(comp)
        o.sync_rm_epic = o.refresh_deps = lambda *a: None
        o.run("RM-9", "deploy")
        self.assertEqual(order, ["app-api", "app-billing", "app-web"])         # AB, XY, AB - przeplot zespolow
        self.assertEqual((o.jira.st["AB-9"], o.jira.st["XY-9"]), ("In UAT Test", "In UAT Test"))
        self.assertEqual({o.jira.st[k] for k in ("AB-1", "AB-2", "XY-1")}, {"In UAT Test"})
        self.assertIn("przebieg 2: AB-9 deploy uat -> app-web", o.jira.comments[-1][1])


class CanRollbackTest(unittest.TestCase):
    def test_provider_kept_while_consumer_needs_it(self):
        o = orchestrate.Orchestrator.__new__(orchestrate.Orchestrator)
        o.gh = None
        env = {"app-api": {"version": "0.4.0", "sha": "a4"}, "app-billing": {"version": "0.1.0", "sha": "b1"}}
        orchestrate.env_state.version = lambda gh, e, c: (env.get(c) or {}).get("version")
        orchestrate.env_state.read = lambda gh, e, c: env.get(c)
        orchestrate.env_state.history = lambda gh, e, c: [{"version": "0.3.0"}, {"version": "0.4.0"}]
        orig = (orchestrate.catalog, orchestrate.component_deps)
        orchestrate.catalog = lambda: [{"name": "app-api"}, {"name": "app-billing"}]
        orchestrate.component_deps = lambda gh, c, ref: [("app-api", "0.4.0")] if c == "app-billing" else []
        try:
            self.assertEqual(o.can_rollback("app-api", "uat"), [("app-billing", "0.4.0", "0.3.0")])
            env["app-billing"] = {"version": "none"}                            # konsument cofniety -> mozna
            self.assertEqual(o.can_rollback("app-api", "uat"), [])
        finally:
            orchestrate.catalog, orchestrate.component_deps = orig


if __name__ == "__main__":
    unittest.main()
