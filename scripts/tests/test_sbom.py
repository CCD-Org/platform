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
        adv = [("PyYAML%405.3.1", {"cve_id": "CVE-2020-14343", "severity": "critical", "html_url": "u"}),
               ("pyyaml%405.3.1", {"cve_id": "CVE-2020-14343", "severity": "critical", "html_url": "u"}),
               ("urllib3%401.26.4", {"cve_id": "CVE-2023-43804", "severity": "high", "html_url": "u"}),
               ("urllib3%401.26.4", {"ghsa_id": "GHSA-old", "severity": "high", "withdrawn_at": "2024-01-01"})]
        gh = FakeGH({("app-api", "requirements.txt", "s1"): REQ}, adv)
        rep = {"blockers": [], "warnings": []}
        cfg = config()
        gate.security_check(gate.Ctx(gh, None, {**cfg, "security": {**cfg["security"], "block_cut": True}}),
                            "app-api", {"mode": "cut", "sha": "s1"}, rep)
        self.assertEqual([b["detail"] for b in rep["blockers"]],     # CVE z Dependabot i SBOM liczony raz, pakiet = 1 pozycja
                         ["CRITICAL pyyaml < 5.4: 1 Critical (CVE-2020-14343)", "HIGH urllib3 1.26.4: 1 High (CVE-2023-43804)"])
        self.assertTrue(any("Jinja2 bez przypietej wersji" in w for w in rep["warnings"]))


if __name__ == "__main__":
    unittest.main()
