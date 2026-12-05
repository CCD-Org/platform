import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import gate  # noqa: E402
from common import config  # noqa: E402


JC = config()["jira"]


def issue(key, itype="Story", status=JC["ready_for_uat"], fvs=("R1",), labels=()):
    return {"key": key, "fields": {"issuetype": {"name": itype}, "status": {"name": status},
                                   "fixVersions": [{"name": v} for v in fvs], "labels": list(labels)}}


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

    def test_classify(self):
        c = self.cfg
        self.assertEqual(gate.classify(issue("A-1"), "R1", c, {})[0], "ok")
        self.assertEqual(gate.classify(issue("A-1", status=JC["in_prod"]), "R1", c, {})[0], "ok")
        self.assertEqual(gate.classify(issue("A-1", status="Rejected"), "R1", c, {})[0], "not_ready")
        self.assertEqual(gate.classify(issue("A-1", status="In Test"), "R1", c, {})[0], "not_ready")
        self.assertEqual(gate.classify(issue("A-1", fvs=("R2",)), "R1", c, {})[0], "out_of_scope")
        self.assertEqual(gate.classify(issue("A-1", itype="Task"), "R1", c, {})[0], "wrong_type")
        self.assertEqual(gate.classify(None, "R1", c, {})[0], "missing")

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
