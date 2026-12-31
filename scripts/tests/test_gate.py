import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import gate  # noqa: E402
from common import config  # noqa: E402


JC = config()["jira"]


def issue(key, itype="Story", status=JC["ready_for_uat"], fvs=("R1",), labels=(), released=()):
    return {"key": key, "fields": {"issuetype": {"name": itype}, "status": {"name": status},
                                   "fixVersions": [{"name": v, "released": v in released} for v in fvs], "labels": list(labels)}}


class GateTest(unittest.TestCase):
    cfg = config()

    def test_scan_skips_platform_bot(self):
        bot = self.cfg["github"]["platform_bot_login"]
        ctx = type("C", (), {"cfg": self.cfg})()
        commits = [
            {"sha": "a1", "commit": {"message": "Initial commit"}, "author": {"login": bot}},
            {"sha": "a2", "commit": {"message": "[platform] onboarding: konfiguracja"}, "author": {"login": bot}},
            {"sha": "a3", "commit": {"message": "CCD-4 Opis (#4)"}, "author": {"login": "dev"}},
            {"sha": "a4", "commit": {"message": "bez klucza"}, "author": None},
        ]
        self.assertEqual([i["sha"] for i in gate.scan(ctx, commits)], ["a3", "a4"])

    def test_scan_keeps_bot_backport_with_issue_key(self):
        bot = self.cfg["github"]["platform_bot_login"]
        ctx = gate.Ctx(None, None, self.cfg)
        commits = [
            {"sha": "b1", "commit": {"message": "FRG-41: licencja [backport release/0.2] (#11)"}, "author": {"login": bot}},
            {"sha": "b2", "commit": {"message": "Initial commit"}, "author": {"login": bot}},
            {"sha": "b3", "commit": {"message": "[platform] bump VERSION do 0.3 FRG-1"}, "author": {"login": bot}},
        ]
        items = gate.scan(ctx, commits)
        self.assertEqual([i["sha"] for i in items], ["b1"])
        self.assertEqual(items[0]["keys"], ["FRG-41"])

    def test_scan_drops_reverted_pairs(self):
        ctx = type("C", (), {"cfg": self.cfg})()

        def c(sha, msg):
            return {"sha": sha, "commit": {"message": msg}, "author": {"login": "dev"}}
        commits = [
            c("a1", "CCD-11 app-web: historia incydentow (#4)"),
            c("a2", "CCD-12 app-web: komunikat przy awarii (#5)"),
            c("a3", 'Revert "CCD-11 app-web: historia incydentow (#4)" (#6)\n\nThis reverts commit a1.'),
        ]
        self.assertEqual([i["sha"] for i in gate.scan(ctx, commits)], ["a2"])
        # revert revertu przywraca oryginal - para revertow znosi sie, oryginal zostaje ocenany
        commits.append(c("a4", 'Revert "Revert "CCD-11 app-web: historia incydentow (#4)" (#6)" (#7)'))
        self.assertEqual([i["sha"] for i in gate.scan(ctx, commits)], ["a1", "a2"])
        # revert bez pasujacego oryginalu (np. oryginal juz na poprzedniej galezi) jest oceniany normalnie
        self.assertEqual([i["sha"] for i in gate.scan(ctx, [c("b1", 'Revert "CCD-1 stare (#1)"')])], ["b1"])

    def test_release_covers_only_own_components_and_blocks_foreign_keys(self):
        orig_catalog = gate.catalog
        gate.catalog = lambda: [{"name": "app-a", "jira_project": "AB"}, {"name": "app-b", "jira_project": "XY"}]
        seen = []
        try:
            rel = {"key": "AB-9", "fields": {"fixVersions": [{"name": "R1"}], "components": []}}
            jira = type("J", (), {"issue": lambda s, k, f="": rel if k == "AB-9" else issue(k),
                                  "search": lambda s, q, f="": [], "comments": lambda s, k: []})()
            ctx = gate.Ctx(type("G", (), {"get_file": lambda s, *a: (None, None), "security_alerts": lambda s, *a: []})(), jira, self.cfg)

            def plan(c, comp, fv, mapped, manual):
                seen.append(comp)
                return {"mode": "cut", "branch": "release/0.1", "version": "0.1.0", "sha": "s",
                        "items": [{"sha": "s1", "msg": "AB-1 ok", "keys": ["AB-1"]},
                                  {"sha": "s2", "msg": "XY-3 obcy", "keys": ["XY-3"]}]}
            orig_plan, orig_deps = gate.plan_component, gate.component_deps
            gate.plan_component, gate.component_deps = plan, lambda *a: []
            rep = gate.evaluate(ctx, "AB-9")
        finally:
            gate.catalog = orig_catalog
            gate.plan_component, gate.component_deps = orig_plan, orig_deps
        self.assertEqual(seen, ["app-a"])                       # app-b nalezy do XY
        self.assertEqual(rep["components"]["app-a"]["keys"], ["AB-1"])
        self.assertEqual([(b["key"], b["kind"]) for b in rep["blockers"]], [("XY-3", "foreign_project")])

    def test_cross_team_provider_in_sibling_release_warns_not_blocks(self):
        orig = (gate.catalog, gate.plan_component, gate.component_deps, gate.env_state.version)
        gate.catalog = lambda: [{"name": "app-web", "jira_project": "AB"}, {"name": "app-billing", "jira_project": "XY"}]
        sib_map = {"XY-9": None}
        try:
            def issue_(k, f=""):
                if k == "AB-9":
                    return {"key": k, "fields": {"fixVersions": [{"name": "R1"}], "components": [], "parent": {"key": "RM-9"}}}
                return issue(k)

            def comments(k):
                vm = sib_map.get(k)
                return [{"body": f"{gate.MAP_MARKER}\n{{code:json}}\n{vm}\n{{code}}"}] if vm else []
            jira = type("J", (), {"issue": lambda s, k, f="": issue_(k), "comments": lambda s, k: comments(k),
                                  "search": lambda s, q, f="": [{"key": "AB-9", "fields": {"status": {"name": "Planning"}}},
                                                                {"key": "XY-9", "fields": {"status": {"name": "Planning"}}}]
                                  if q.startswith("parent") else []})()
            ctx = gate.Ctx(type("G", (), {"get_file": lambda s, *a: (None, None), "security_alerts": lambda s, *a: []})(), jira, self.cfg)

            def plan(c, comp, fv, mapped, manual):
                if comp == "app-web":
                    return {"mode": "cut", "branch": "release/0.4", "version": "0.4.0", "sha": "s",
                            "items": [{"sha": "s1", "msg": "AB-1 faktura w portalu", "keys": ["AB-1"]}]}
                return {"mode": "cut", "branch": "release/0.1", "version": "0.1.0", "sha": "x", "items": []}   # plan XY z main
            gate.plan_component = plan
            gate.component_deps = lambda gh, comp, ref: [("app-billing", "0.1.0")] if comp == "app-web" else []
            gate.env_state.version = lambda gh, env, comp: None
            rep = gate.evaluate(ctx, "AB-9")
            self.assertEqual(rep["blockers"], [])
            self.assertTrue(any("dostarcza wydanie XY-9 (app-billing 0.1.0)" in w for w in rep["warnings"]))
            gate.component_deps = lambda gh, comp, ref: [("app-billing", "0.2.0")] if comp == "app-web" else []
            rep = gate.evaluate(ctx, "AB-9")                                    # rodzenstwo za stare -> blokada
            self.assertEqual([b["kind"] for b in rep["blockers"]], ["dependency"])
        finally:
            gate.catalog, gate.plan_component, gate.component_deps, gate.env_state.version = orig

    def test_security_alerts_block_cut(self):
        def alert(sev, id_):
            return {"tool": "Dependabot", "severity": sev, "id": id_, "title": f"pkg{id_[-1]} 1.0", "where": "requirements.txt", "url": ""}
        plan = {"mode": "cut", "branch": "release/0.4"}
        cfg = {**self.cfg, "security": {**self.cfg["security"], "block_cut": True}}
        ctx = gate.Ctx(type("G", (), {"security_alerts": lambda s, c, ref: [alert("medium", "CVE-3"), alert("high", "CVE-2"),
                                                                             alert("critical", "CVE-1")]})(), None, cfg)
        rep = {"blockers": [], "warnings": []}
        gate.security_check(ctx, "app-api", plan, rep)
        self.assertEqual([b["detail"] for b in rep["blockers"]],
                         ["CRITICAL pkg1 1.0: 1 Critical (CVE-1)", "HIGH pkg2 1.0: 1 High (CVE-2)"])
        self.assertEqual({b["kind"] for b in rep["blockers"]}, {"security"})
        self.assertTrue(any("MEDIUM pkg3 1.0: 1 Medium (CVE-3)" in w for w in rep["warnings"]))

        def denied(s, c, ref):
            raise gate.HttpError(403, "Resource not accessible by integration", "u")
        rep = {"blockers": [], "warnings": []}
        gate.security_check(gate.Ctx(type("G", (), {"security_alerts": denied})(), None, cfg), "app-api", plan, rep)
        self.assertEqual([b["kind"] for b in rep["blockers"]], ["security"])     # fail-closed
        self.assertIn("uprawnien", rep["blockers"][0]["detail"])

        def disabled(s, c, ref):
            raise gate.HttpError(403, '{"message":"Dependabot alerts are disabled for this repository."}', "u")
        rep = {"blockers": [], "warnings": []}
        gate.security_check(gate.Ctx(type("G", (), {"security_alerts": disabled})(), None, cfg), "app-x", plan, rep)
        self.assertIn("Dependabot alerts wylaczone w repo app-x", rep["blockers"][0]["detail"])
        rep = {"blockers": [], "warnings": []}
        gate.security_check(ctx, "app-api", {"mode": "none"}, rep)                 # komponent bez zmian - bez sprawdzania
        self.assertEqual((rep["blockers"], rep["warnings"]), ([], []))

    def test_security_warns_by_default(self):
        self.assertFalse(self.cfg["security"]["block_cut"])
        alerts = [{"tool": "Dependabot", "severity": "critical", "id": "CVE-1", "title": "pkg 1.0", "where": "requirements.txt", "url": ""}]
        ctx = gate.Ctx(type("G", (), {"security_alerts": lambda s, c, ref: alerts})(), None, self.cfg)
        rep = {"blockers": [], "warnings": []}
        gate.security_check(ctx, "app-api", {"mode": "cut"}, rep)
        self.assertEqual(rep["blockers"], [])
        self.assertEqual(rep["warnings"], ["app-api: podatnosci CRITICAL pkg 1.0: 1 Critical (CVE-1)"])
        self.assertEqual(rep["security"]["app-api"]["rows"], [("critical", "CRITICAL pkg 1.0: 1 Critical (CVE-1)")])

    def test_classify(self):
        c = self.cfg
        self.assertEqual(gate.classify(issue("A-1"), "R1", c, {})[0], "ok")
        self.assertEqual(gate.classify(issue("A-1", status=JC["in_prod"]), "R1", c, {})[0], "ok")
        self.assertEqual(gate.classify(issue("A-1", status="Rejected"), "R1", c, {})[0], "not_ready")
        self.assertEqual(gate.classify(issue("A-1", status="In Test"), "R1", c, {})[0], "not_ready")
        self.assertEqual(gate.classify(issue("A-1", fvs=("R2",)), "R1", c, {})[0], "out_of_scope")
        self.assertEqual(gate.classify(issue("A-1", itype="Task"), "R1", c, {})[0], "wrong_type")
        self.assertEqual(gate.classify(None, "R1", c, {})[0], "missing")
        # poprawka z main juz wdrozona backportem w poprzednim (wydanym) wydaniu - nie blokuje kolejnego odciecia
        self.assertEqual(gate.classify(issue("A-1", itype="Bug", status=JC["in_prod"], fvs=("R0",), released=("R0",)), "R1", c, {})[0], "shipped")
        # wydana FV, ale zadanie nie Done albo FV niewydana -> nadal spoza zakresu
        self.assertEqual(gate.classify(issue("A-1", status=JC["in_uat"], fvs=("R0",), released=("R0",)), "R1", c, {})[0], "out_of_scope")
        self.assertEqual(gate.classify(issue("A-1", status=JC["in_prod"], fvs=("R0",)), "R1", c, {})[0], "out_of_scope")

    def test_flag(self):
        c = self.cfg
        flags_off = {"flags": {"f": {"issue": "A-2", "test": True, "uat": False, "prod": False}}}
        flags_on = {"flags": {"f": {"issue": "A-2", "uat": True}}}
        i = issue("A-2", status=JC["in_progress"], fvs=("R2",), labels=("behind-flag",))
        self.assertEqual(gate.classify(i, "R1", c, flags_off)[0], "flag")
        self.assertEqual(gate.classify(i, "R1", c, flags_on)[0], "out_of_scope")

    def test_versions(self):
        self.assertEqual(gate.branch_ver("release/1.4"), (1, 4))
        self.assertIsNone(gate.branch_ver("release/x"))
        tags = ["v1.3.0", "v1.4.0", "v1.4.2", "v1.4.10", "v1.5.0-rc.1", "v1.5.0"]
        self.assertEqual(gate.last_tag(tags, "release/1.4"), "v1.4.10")
        self.assertIsNone(gate.last_tag(tags, "release/2.0"))
        self.assertEqual(gate.next_patch("v1.4.10"), "1.4.11")

    def test_render(self):
        rep = {"fv": "R1", "components": {"comp-a": {"mode": "cut", "branch": "release/1.0", "version": "1.0.0", "items": [], "keys": []}},
               "blockers": [{"component": "comp-a", "sha": "abcdef12", "msg": "A-1 x", "key": "A-1", "kind": "not_ready", "detail": "status In Test"}],
               "warnings": ["w"]}
        text = gate.render(rep)
        self.assertIn("ZABLOKOWANE", text)
        self.assertIn("A-1", text)


if __name__ == "__main__":
    unittest.main()
