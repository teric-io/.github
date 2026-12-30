import base64
import io
import os
import unittest
from unittest.mock import patch

import check


REPO = "teric-io/example"
GOOD = b"""contract_version: "1.1"
repository: teric-io/example
project: example
updated_at: '2026-12-27'
dependency_spec:
  coverage: complete
  checks: {}
  no_dependencies_reason: Synthetic offline test fixture without dependencies.
"""


PARTIAL = GOOD.split(b"  coverage:")[0] + b"""  coverage: partial
  checks:
    private-plan:
      subject: service:example
      target: stream:EVENTS
      category: runtime
      expect: planned
      protected: false
      target_repo: teric-io/home-k3s
      purpose: Private purpose.
      evidence: teric-io/example@0123456789012345678901234567890123456789:main.go:30
"""

STANDING_EXCEPTION = b"""ccr_exceptions:
  - rule: M10
    reason: Recorded exception for migration.
    approver: owner
"""

PARTIAL_STANDING = PARTIAL + STANDING_EXCEPTION


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="pull_request_target",
                        CONTRACT_PR_HEAD="1"*40, GITHUB_SHA="2"*40)
        self.entry = dict(path=check.NAME, mode="100644", type="blob", size=len(GOOD), sha="4"*40)
        self.tree = dict(sha="3"*40, tree=[self.entry], truncated=False)
        self.blob = dict(sha="4"*40, encoding="base64", size=len(GOOD),
                         content=base64.encodebytes(GOOD).decode())
        self.calls = []

    def fetch(self, repo, path):
        self.assertEqual(repo, REPO)
        self.calls.append(path)
        if path.startswith("commits/"):
            return dict(sha=path.split("/")[1], tree=dict(sha=self.tree["sha"]))
        return {"trees/"+"3"*40: self.tree, "blobs/"+"4"*40: self.blob}[path]

    def read(self):
        return check.read_contract(self.env, self.fetch)

    def test_each_event_uses_exact_revision(self):
        for event, digit in [("pull_request_target", "1"), ("push", "2")]:
            self.env["GITHUB_EVENT_NAME"] = event
            self.calls.clear()
            repo, data = self.read()
            self.assertEqual((repo, data), (REPO, GOOD))
            self.assertEqual(self.calls, ["commits/"+digit*40, "trees/"+"3"*40, "blobs/"+"4"*40])
            self.assertTrue(check.validate(os.environ["CONTRACT_VALIDATOR"], repo, data))

    def test_no_fallback(self):
        for key, value in [("CONTRACT_PR_HEAD", ""), ("CONTRACT_PR_HEAD", "main"),
                           ("GITHUB_EVENT_NAME", "pull_request"),
                           ("GITHUB_REPOSITORY", "another/example")]:
            with patch.dict(self.env, {key: value}), self.assertRaises(ValueError):
                self.read()
        self.assertEqual(self.calls, [])

    def test_bad_tree_and_blob(self):
        for obj, key, value in [
            (self.tree, "tree", []), (self.tree, "tree", [self.entry]*2),
            (self.tree, "truncated", True), (self.entry, "path", "infra.contract.yaml"),
            (self.entry, "mode", "120000"), (self.entry, "type", "tree"),
            (self.entry, "size", check.LIMIT + 1), (self.entry, "size", 0),
            (self.blob, "size", 1), (self.blob, "content", "AA=="),
            (self.blob, "sha", "5"*40), (self.blob, "encoding", "utf-8"),
        ]:
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                self.read()

    def test_no_redirect_or_api_error_fallback(self):
        with patch.dict(os.environ, CONTRACT_TOKEN="synthetic"), patch("check.http.client.HTTPSConnection") as client:
            response = client.return_value.getresponse.return_value
            for status in (301, 403, 404, 500):
                response.status = status
                with self.assertRaises(ValueError):
                    check.read_contract(self.env)
            response.read.assert_not_called()

    def test_partial_warning_is_fixed_and_complete_is_quiet(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertTrue(check.validate(os.environ["CONTRACT_VALIDATOR"], REPO, GOOD))
            self.assertEqual(output.getvalue(), "")
            self.assertTrue(check.validate(os.environ["CONTRACT_VALIDATOR"], REPO, PARTIAL))
            self.assertEqual(output.getvalue(), "::warning::Valid partial infrastructure contract. "
                             "Dependency coverage remains incomplete. Run inventory QA before retirement.\n")

    def test_partial_standing_exception_passes_with_warning(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertTrue(check.validate(os.environ["CONTRACT_VALIDATOR"], REPO, PARTIAL_STANDING))
            self.assertEqual(output.getvalue(), "::warning::Valid partial infrastructure contract. "
                             "Dependency coverage remains incomplete. Run inventory QA before retirement.\n")
            self.assertNotIn(b"Recorded exception", output.getvalue().encode())
            self.assertNotIn(b"owner", output.getvalue().encode())

    def test_no_validator_diagnostics_in_workflow_output(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output, patch("check.subprocess.run") as run:
            run.return_value.stderr = b"private diagnostic\n::error::untrusted"
            for code in (1, 0):
                run.return_value.returncode = code
                self.assertFalse(check.validate("validator", REPO, GOOD))
            self.assertEqual(output.getvalue(), "")

    def test_partial_warning_rejects_extra_diagnostic(self):
        with patch("sys.stdout", new_callable=io.StringIO) as output, patch("check.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stderr = (
                b"warning: version 1.1 contract has dependency_spec.coverage partial "
                b"during INFRA-040 migration; open coverage gaps remain; planned checks: 1\n"
                b"private diagnostic\n"
            )
            self.assertFalse(check.validate("validator", REPO, PARTIAL))
            self.assertEqual(output.getvalue(), "")

    def test_incomplete_or_invalid(self):
        for data in [
            # An empty no-dependencies declaration still requires complete coverage.
            GOOD.replace(b"complete", b"partial"),
            PARTIAL + b"password: synthetic\n",
            PARTIAL.replace(b"2026-12-27", b"2026-02-30"),
            PARTIAL.replace(b"teric-io/example", b"teric-io/other"),
            PARTIAL_STANDING + b"    expires: 2020-01-02\n",
            PARTIAL_STANDING.replace(b"    reason: Recorded exception for migration.\n", b""),
            PARTIAL_STANDING.replace(b"    approver: owner\n", b""),
            PARTIAL_STANDING.replace(b"rule: M10", b"rule: M13"),
            PARTIAL_STANDING + b"    plan: not-a-link\n",
            PARTIAL_STANDING + b"password: synthetic\n",
            GOOD.replace(b"1.1", b"1.0"),
            GOOD.replace(b"2026-12-27", b"2026-02-30"),
            GOOD.replace(b"teric-io/example", b"teric-io/other"),
            GOOD + b"project: duplicate\n", GOOD + b"---\n{}\n",
            GOOD + b"extra: true\n", b"not yaml: [",
        ]:
            self.assertFalse(check.validate(os.environ["CONTRACT_VALIDATOR"], REPO, data))


if __name__ == "__main__":
    unittest.main()
