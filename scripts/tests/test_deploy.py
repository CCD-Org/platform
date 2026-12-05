import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cicd"))
import deploy  # noqa: E402


class AttestationCmdTest(unittest.TestCase):
    def test_signer_is_platform_release_cut(self):
        cfg = {"github": {"platform_repo": "platform"}}
        cmd = deploy.attestation_cmd("dist/app-api-0.1.0.tgz", "CCD-Org", "app-api", cfg)
        self.assertEqual(cmd[:4], ["gh", "attestation", "verify", "dist/app-api-0.1.0.tgz"])
        self.assertEqual(cmd[cmd.index("--repo") + 1], "CCD-Org/app-api")
        # podpis: reusable workflow z repo platformy, nie z repo komponentu
        self.assertEqual(cmd[cmd.index("--signer-workflow") + 1], "CCD-Org/platform/.github/workflows/release-cut.yml")


class UndeployTest(unittest.TestCase):
    def test_undeployed_is_skipped_as_rollback_target(self):
        rec = deploy.undeployed("app-api", "uat", "AB-9")
        self.assertEqual(rec["version"], "none")
        hist = [{"version": "0.1.0"}, dict(rec), {"version": "0.2.0"}]
        self.assertEqual(deploy.env_state.previous(hist, "0.2.0")["version"], "0.1.0")


if __name__ == "__main__":
    unittest.main()
