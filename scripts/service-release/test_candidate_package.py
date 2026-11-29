import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import candidate_package as candidate


class CandidatePackageTests(unittest.TestCase):
    def setUp(self):
        self.repo = "teric-io/example"
        self.sha = "a" * 40
        self.tag = "v1.2.3-rc.7.42"
        self.object = "c" * 40
        self.signer = "d" * 40
        self.env = {
            "GITHUB_REPOSITORY": self.repo, "GITHUB_REPOSITORY_ID": "12",
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_PROTECTED": "true", "GITHUB_SHA": self.sha,
            "GITHUB_WORKFLOW_REF": f"{self.repo}/.github/workflows/package.yml@refs/heads/main",
            "GITHUB_ACTOR_ID": "41", "GITHUB_ACTOR": "service-trigger[bot]",
            "GITHUB_TRIGGERING_ACTOR": "service-trigger[bot]",
        }
        image = "registry.test/images@sha256:" + "1" * 64
        package = "registry.test/manifests@sha256:" + "2" * 64
        self.record = dict(repository=self.repo, version="v1.2.3", commit=self.sha,
                           tag=self.tag, pr=7, run_id="42", image=image, package=package,
                           image_source=self.sha, package_artifact_id="17", evidence_artifact_id="18")
        self.ref = dict(ref="refs/tags/" + self.tag, object=dict(type="tag", sha=self.object))
        self.saved = dict(sha=self.object, tag=self.tag, object=dict(type="commit", sha=self.sha))
        self.run = dict(id=42, repository=dict(id=12, full_name=self.repo),
                        head_repository=dict(id=12, full_name=self.repo), head_sha=self.sha,
                        event="workflow_dispatch", head_branch="main", path=".github/workflows/package.yml",
                        status="completed", conclusion="success", run_attempt=1,
                        actor=dict(id=41, login="service-trigger[bot]"),
                        triggering_actor=dict(id=41, login="service-trigger[bot]"),
                        referenced_workflows=[dict(path=f"teric-io/.github/.github/workflows/service-release-tag.yml@{self.signer}", sha=self.signer)])
        self.jobs = dict(total_count=1, jobs=[dict(run_id=42, head_sha=self.sha, conclusion="success",
                         steps=[dict(name="Issue and read back the derived candidate tag", conclusion="success", status="completed")])])
        self.artifact = dict(id=17, expired=False, digest="sha256:" + "3" * 64,
                             name=f"service-package-42-1-{self.sha}-12345678-abcd-abcd-abcd-123456789abc",
                             workflow_run=dict(id=42, head_sha=self.sha, repository_id=12, head_repository_id=12))

    def api(self, endpoint):
        prefix = f"repos/{self.repo}/"
        responses = {"git/ref/tags/" + self.tag: self.ref,
                     "git/tags/" + self.object: dict(self.saved, message=json.dumps(self.record)),
                     "actions/runs/42": self.run, "actions/runs/42/attempts/1/jobs?per_page=100": self.jobs,
                     "actions/artifacts/17": self.artifact}
        return responses[endpoint.removeprefix(prefix)]

    def resolve(self, version="v1.2.3"):
        with patch.dict(os.environ, self.env, clear=True), patch.object(candidate.release, "api", self.api):
            return candidate.resolve(self.tag, version, self.signer)

    def test_exact_tag_binds_the_original_archive(self):
        record, artifact = self.resolve()
        self.assertEqual((record["tag"], record["image_source"], artifact["id"]), (self.tag, self.sha, 17))

    def test_version_must_match_the_stable_request(self):
        with self.assertRaisesRegex(ValueError, "version differs"):
            self.resolve(version="v1.2.4")

    def test_read_only_action_entrypoint_stages_the_selected_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(root / "archive.zip", "w") as archive:
                archive.writestr("oci-layout.tar", b"original layout")
            self.artifact["digest"] = "sha256:" + hashlib.sha256((root / "archive.zip").read_bytes()).hexdigest()
            prefix = f"repos/{self.repo}/"
            endpoints = ["git/ref/tags/" + self.tag, "git/tags/" + self.object, "actions/runs/42",
                         "actions/runs/42/attempts/1/jobs?per_page=100", "actions/artifacts/17"]
            (root / "responses.json").write_text(json.dumps({prefix + k: self.api(prefix + k) for k in endpoints}))
            gh = root / "gh"
            gh.write_text(f"""#!{sys.executable}
import json, pathlib, sys
root = pathlib.Path(__file__).parent
assert len(sys.argv) == 3 and sys.argv[1] == "api"
if sys.argv[2] == "{prefix}actions/artifacts/17/zip":
    sys.stdout.buffer.write((root / "archive.zip").read_bytes())
else:
    print(json.dumps(json.loads((root / "responses.json").read_text())[sys.argv[2]]))
""")
            gh.chmod(0o700)
            output = root / "outputs"
            env = dict(self.env, PATH=tmp, CANDIDATE_TAG=self.tag, CANDIDATE_SIGNER_REVISION=self.signer,
                       RELEASE_VERSION="v1.2.3", RUNNER_TEMP=tmp, GITHUB_OUTPUT=str(output))
            subprocess.run([sys.executable, "-I", candidate.__file__], env=env, check=True)
            result = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(Path(result.pop("archive")).read_bytes(), b"original layout")
            self.assertEqual(result, {"image-reference": self.record["image"], "package-reference": self.record["package"],
                                      "tag-object": self.object})

    def test_inconsistent_candidate_fails_before_download(self):
        for obj, key, value in [
                (self.ref["object"], "type", "commit"), (self.saved["object"], "sha", "f"*40),
                (self.record, "pr", 3), (self.record, "package_artifact_id", "17/zip"),
                (self.record, "image_source", "f"*40), (self.run, "path", ".github/workflows/fork.yml"),
                (self.run, "referenced_workflows", []), (self.run["actor"], "id", 20),
                (self.jobs, "total_count", 2), (self.jobs["jobs"][0]["steps"][0], "conclusion", "skipped"),
                (self.artifact["workflow_run"], "id", 43), (self.artifact, "expired", True),
                (self.artifact, "name", "unrelated"), (self.artifact, "digest", ""),
        ]:
            with self.subTest(key=key, value=value), patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                self.resolve()

    def test_only_exact_archive_member_is_staged_and_hash_is_verified(self):
        def archive(names):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name in names:
                    z.writestr(name, b"unchanged archive bytes")
            return buf.getvalue()
        for names, alter, ok in [(["oci-layout.tar"], False, True), (["oci-layout.tar"], True, False),
                                  (["other"], False, False), (["oci-layout.tar", "extra"], False, False)]:
            with self.subTest(names=names, alter=alter), tempfile.TemporaryDirectory() as root:
                data = archive(names)
                asset = dict(self.artifact, digest="sha256:" + hashlib.sha256(data).hexdigest())
                def fetch(args, *, stdout, check):
                    self.assertEqual(args, ["gh", "api", f"repos/{self.repo}/actions/artifacts/17/zip"])
                    stdout.write(data + (b"x" if alter else b""))
                dest = Path(root) / "oci-layout.tar"
                with patch.object(candidate.subprocess, "run", fetch):
                    if ok:
                        candidate.stage(self.repo, asset, dest)
                        self.assertEqual(dest.read_bytes(), b"unchanged archive bytes")
                    else:
                        with self.assertRaises(ValueError):
                            candidate.stage(self.repo, asset, dest)
                        self.assertFalse(dest.exists())
