import os
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import junit  # noqa: E402
import qmetry_report as qr  # noqa: E402

NODE = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testcase name="cycle links: template filled" time="0.001" classname="test"/>
  <testcase name="broken" time="0.002" classname="test">
    <failure type="testCodeFailure" message="expected 1">AssertionError: expected 1</failure>
  </testcase>
  <testsuite name="badge">
    <testcase name="grey without plan" time="0.001" classname="test"/>
    <testcase name="todo" time="0" classname="test"><skipped type="skipped" message="TODO"/></testcase>
  </testsuite>
</testsuites>"""


class ParseJunit(unittest.TestCase):
    def test_node_reporter_ids_and_outcomes(self):
        self.assertEqual(qr.parse_junit(NODE), [
            ("cycle links: template filled", "pass", ""),
            ("broken", "failure", "expected 1"),
            ("badge > grey without plan", "pass", ""),
            ("badge > todo", "skipped", "TODO")])

    def test_python_report_roundtrip_keeps_existing_case_names(self):
        rows = [("test_app.AppTest.test_version", "pass", "", 0.01),
                ("test_app.AppTest.test_bad", "error", "Traceback\nValueError: x", 0.02)]
        xml = ET.tostring(junit.to_xml(rows), encoding="unicode")
        got = qr.parse_junit(xml)
        self.assertEqual(got[0], ("tests.test_app.AppTest.test_version", "pass", ""))
        self.assertEqual(got[1][:2], ("tests.test_app.AppTest.test_bad", "error"))
        # ta sama nazwa co dotychczasowe przypadki automatyczne w QMetry
        self.assertEqual(qr.case_name("app-api", got[0][0]), "AT app-api tests.test_app.AppTest.test_version")

    def test_single_testsuite_root(self):
        self.assertEqual(qr.parse_junit('<testsuite name="x"><testcase classname="a.B" name="c"/></testsuite>'),
                         [("a.B.c", "pass", "")])


class Helpers(unittest.TestCase):
    def test_merge_worse_result_wins(self):
        got = qr.merge([("t", "pass", ""), ("t", "failure", "boom"), ("u", "skipped", ""), ("u", "pass", "")])
        self.assertEqual(got, {"t": ("failure", "boom"), "u": ("skipped", "")})

    def test_cycle_name(self):
        self.assertEqual(qr.cycle_name("app-web", "2026-12-08"), "Daily app-web - 2026-12-08")

    def test_project_from_catalog_team(self):
        self.assertEqual(qr.qmetry_project("app-api"), 10004)
        self.assertEqual(qr.qmetry_project("app-orders"), 10005)
        self.assertEqual(qr.qmetry_project("app-release-checks"), 10007)
        self.assertIsNone(qr.qmetry_project("app-unknown"))

    def test_matrix_filter(self):
        self.assertEqual(qr.matrix("app-web, app-unknown"), ["app-web"])
        self.assertIn("app-release-checks", qr.matrix())


if __name__ == "__main__":
    unittest.main()
