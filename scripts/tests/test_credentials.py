import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import credentials as c  # noqa: E402


class CredentialsTest(unittest.TestCase):
    def test_jira_projects_from_catalog_and_config(self):
        cfg = {"jira": {"project": "CCD", "release": {"org_project": "RM"}}}
        comps = [{"name": "a"}, {"name": "b", "jira_project": "FRG"}, {"name": "c", "jira_project": "CCD2"}]
        os.environ.pop("JIRA_PROJECT", None)
        self.assertEqual(c.jira_projects(cfg, comps), ["CCD", "CCD2", "FRG", "RM"])

    def test_check_sites_merges_and_dedupes(self):
        cfg = {"forge": {"check_sites": ["hobly.atlassian.net", "https://x.atlassian.net/"]}}
        self.assertEqual(c.check_sites("x.atlassian.net", cfg), ["x.atlassian.net", "hobly.atlassian.net"])
        self.assertEqual(c.check_sites("", {"forge": {}}), [])

    def test_missing_permissions(self):
        data = {"permissions": {"BROWSE_PROJECTS": {"havePermission": True}, "EDIT_ISSUES": {"havePermission": False}}}
        self.assertEqual(c.missing_permissions(data, ["BROWSE_PROJECTS", "EDIT_ISSUES", "ADD_COMMENTS"]),
                         ["EDIT_ISSUES", "ADD_COMMENTS"])

    def test_spaces(self):
        spaces = c.parse_spaces('info\n[{"id": "1", "name": "CCD-Org"}, {"id": "57d8", "name": "Martel Cloud Creations"}]')
        self.assertEqual([s["name"] for s in spaces], ["CCD-Org", "Martel Cloud Creations"])
        self.assertEqual(c.space_status(spaces, ["57d8"])[0], c.OK)                    # po id - odporne na zmiane nazwy
        self.assertEqual(c.space_status(spaces, ["martel cloud creations"])[0], c.OK)  # po nazwie tez
        st, msg = c.space_status(spaces, ["hobly"])
        self.assertEqual(st, c.WARN)
        self.assertIn("hobly", msg)
        self.assertEqual(c.parse_spaces("no json"), [])

    def test_report_and_exit_code(self):
        rows = [("jira", "konto", c.OK, "accountId 1"), ("qmetry", "CCD", c.ERR, "odczyt nieudany (HTTP 401)")]
        self.assertIn("| qmetry | CCD | ❌ error |", c.report(rows))


if __name__ == "__main__":
    unittest.main()
