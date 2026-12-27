import base64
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


class ContractTest(unittest.TestCase):
    def setUp(self):
        self.env = dict(GITHUB_REPOSITORY=REPO, GITHUB_EVENT_NAME="pull_request",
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
        for event, digit in [("pull_request", "1"), ("merge_group", "2"), ("push", "2")]:
            self.env["GITHUB_EVENT_NAME"] = event
            self.calls.clear()
            repo, data = self.read()
            self.assertEqual((repo, data), (REPO, GOOD))
            self.assertEqual(self.calls, ["commits/"+digit*40, "trees/"+"3"*40, "blobs/"+"4"*40])
            self.assertTrue(check.validate(os.environ["CONTRACT_VALIDATOR"], repo, data))

    def test_no_fallback(self):
        for key, value in [("CONTRACT_PR_HEAD", ""), ("CONTRACT_PR_HEAD", "main"),
                           ("GITHUB_EVENT_NAME", "pull_request_target"),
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

    def test_incomplete_or_invalid(self):
        for data in [
            GOOD.replace(b"complete", b"partial"),
            GOOD.replace(b"1.1", b"1.0"),
            GOOD.replace(b"2026-12-27", b"2026-02-30"),
            GOOD.replace(b"teric-io/example", b"teric-io/other"),
            GOOD + b"project: duplicate\n", GOOD + b"---\n{}\n",
            GOOD + b"extra: true\n", b"not yaml: [",
        ]:
            self.assertFalse(check.validate(os.environ["CONTRACT_VALIDATOR"], REPO, data))


if __name__ == "__main__":
    unittest.main()
