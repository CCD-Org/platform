import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import gate  # noqa: E402
import sbom  # noqa: E402
from common import config  # noqa: E402

REQ = """# runtime
PyYAML==5.3.1
urllib3 == 1.26.4  # http
requests[socks]==2.25.1
Jinja2>=3.1
-r extra.txt
"""


class FakeGH:
    def __init__(self, files, adv):
        self.files, self.adv, self.paths = files, adv, []

    def get_file(self, repo, path, ref="main"):
        return self.files.get((repo, path, ref)), "x"

    def get(self, path):
        self.paths.append(path)
        return [a for key, a in self.adv if key in path]

    def security_alerts(self, repo, ref):
        return [{"tool": "Dependabot", "severity": "critical", "id": "CVE-2020-14343", "title": "pyyaml < 5.4",
                 "where": "requirements.txt", "url": ""}]


class SbomTest(unittest.TestCase):
    def test_packages(self):
        self.assertEqual(sbom.packages(REQ), ([("PyYAML", "5.3.1"), ("urllib3", "1.26.4"), ("requests", "2.25.1")], ["Jinja2"]))

    def test_cyclonedx_and_snapshot(self):
        pk = [("PyYAML", "5.3.1")]
        bom = sbom.cyclonedx("app-api", "0.4.0", "abc", pk)
        self.assertEqual(bom["components"][0]["purl"], "pkg:pypi/pyyaml@5.3.1")
        self.assertEqual(bom["metadata"]["component"]["version"], "0.4.0")
        snap = sbom.snapshot("app-api", "abc", "refs/heads/main", "0.4.0", pk)
        self.assertEqual(snap["manifests"]["requirements.txt"]["resolved"]["pyyaml"]["package_url"], "pkg:pypi/pyyaml@5.3.1")

    def test_gate_blocks_on_sbom_advisory_and_dedups_dependabot(self):
        vulns = {
            "GHSA-pyyaml": {"id": "GHSA-pyyaml", "aliases": ["CVE-2020-14343"], "database_specific": {"severity": "CRITICAL", "github_reviewed": True}},
            "GHSA-urllib3": {"id": "GHSA-urllib3", "aliases": ["CVE-2023-43804"], "database_specific": {"severity": "HIGH", "github_reviewed": True}},
            "GHSA-old": {"id": "GHSA-old", "withdrawn": "2024-01-01", "database_specific": {"severity": "HIGH"}},
            "GHSA-unrev": {"id": "GHSA-unrev", "database_specific": {"severity": "HIGH", "github_reviewed": False}},
        }
        by_pkg = {("pyyaml", "5.3.1"): ["GHSA-pyyaml", "PYSEC-1"], ("urllib3", "1.26.4"): ["GHSA-urllib3", "GHSA-old", "GHSA-unrev"]}
        calls = []

        def fake(method, path, body=None):
            calls.append((method, path))
            if path == "/querybatch":
                return {"results": [{"vulns": [{"id": i} for i in by_pkg.get((q["package"]["name"], q["version"]), [])]}
                                    for q in body["queries"]]}
            return vulns[path.rsplit("/", 1)[-1]]
        orig = sbom._osv
        sbom._osv = fake
        try:
            gh = FakeGH({("app-api", "requirements.txt", "s1"): REQ}, [])
            rep = {"blockers": [], "warnings": []}
            cfg = config()
            gate.security_check(gate.Ctx(gh, None, {**cfg, "security": {**cfg["security"], "block_cut": True}}),
                                "app-api", {"mode": "cut", "sha": "s1"}, rep)
        finally:
            sbom._osv = orig
        self.assertEqual([b["detail"] for b in rep["blockers"]],     # CVE z Dependabot i SBOM liczony raz, pakiet = 1 pozycja
                         ["CRITICAL pyyaml < 5.4: 1 Critical (CVE-2020-14343)", "HIGH urllib3 1.26.4: 1 High (CVE-2023-43804)"])
        self.assertTrue(any("Jinja2 bez przypietej wersji" in w for w in rep["warnings"]))
        self.assertEqual(gh.paths, [])                                 # zadnych zapytan do API GitHub o advisory
        self.assertEqual(sum(1 for m, p in calls if p == "/querybatch"), 1)   # 3 pakiety = jedno zapytanie zbiorcze

    def test_osv_batches_and_moderate_severity(self):
        pk = [("npm", f"p{i}", "1.0.0", "package-lock.json") for i in range(sbom.OSV_BATCH + 5)]
        batches = []

        def fake(method, path, body=None):
            if path == "/querybatch":
                batches.append(len(body["queries"]))
                return {"results": [{"vulns": [{"id": "GHSA-x"}]} if q["package"]["name"] == "p3" else {} for q in body["queries"]]}
            return {"id": "GHSA-x", "database_specific": {"severity": "MODERATE"}}
        orig = sbom._osv
        sbom._osv = fake
        try:
            out = sbom.osv_vulnerabilities(pk)
        finally:
            sbom._osv = orig
        self.assertEqual(batches, [sbom.OSV_BATCH, 5])
        self.assertEqual([(a["id"], a["severity"], a["title"], a["where"]) for a in out], [("GHSA-x", "medium", "p3 1.0.0", "package-lock.json")])

    def test_osv_unavailable_is_reported(self):
        e = sbom.HttpError(0, "OSV.dev niedostepne: timeout", "https://api.osv.dev/v1/querybatch")
        self.assertIn("OSV.dev", gate.security_error("app-x", e))


if __name__ == "__main__":
    unittest.main()
