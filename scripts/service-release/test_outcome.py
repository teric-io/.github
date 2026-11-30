import contextlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

import outcome as product
import signer_identity as probe

FIXTURE = Path(__file__).resolve().parent / "outcome-testdata/provider.json"


def canon(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


class Service:
    def __init__(self, temp, index=2):
        self.data = json.loads(FIXTURE.read_bytes())[index]
        d = self.data
        self.raw = canon(d)
        self.source = "a" * 40
        self.shared = "d" * 40
        self.verifier = "e" * 40
        self.sender = {"id": product.TRIGGER_ID, "login": product.TRIGGER, "type": "Bot"}
        self.repo = {"id": product.REPO_ID, "full_name": product.REPO, "owner": {"id": product.OWNER_ID}}
        self.event = {
            "repository": self.repo,
            "sender": self.sender.copy(),
            "ref": "refs/heads/main",
            "inputs": {"receipt": self.raw.decode(), "receipt_sha256": "sha256:" + product.sha(self.raw)},
        }
        self.env = {
            "SERVICE_RELEASE_OUTCOME_ENABLED": "true",
            "SERVICE_RELEASE_OUTCOME_POLICY_SHA256": product.sha((FIXTURE.parent / "policy.json").read_bytes()),
            "SERVICE_RELEASE_OUTCOME_SOLE_EDITOR": "true",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REPOSITORY": product.REPO,
            "GITHUB_REPOSITORY_ID": str(product.REPO_ID),
            "GITHUB_REPOSITORY_OWNER_ID": str(product.OWNER_ID),
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_PROTECTED": "true",
            "GITHUB_WORKFLOW_REF": f"{product.REPO}/{product.CALLER}@refs/heads/main",
            "GITHUB_ACTOR_ID": str(product.TRIGGER_ID),
            "GITHUB_ACTOR": product.TRIGGER,
            "GITHUB_TRIGGERING_ACTOR": product.TRIGGER,
            "GITHUB_SHA": self.source,
            "GITHUB_RUN_ID": "222",
            "GITHUB_RUN_ATTEMPT": "1",
            "SHARED_REVISION": self.shared,
            "SHARED_REPOSITORY": "teric-io/.github",
            "SERVICE_RELEASE_OUTCOME_VERIFIER_BLOB": self.verifier,
            "SERVICE_RELEASE_OUTCOME_CALLER_BLOB": "3" * 40,
            "SERVICE_RELEASE_INTAKE_ARTIFACT_ID": "701",
            "GITHUB_EVENT_PATH": str(Path(temp) / "event.json"),
            "RELEASE_PUBLISHER_ROLE_ARN": product.POLICY["role"],
            "RELEASE_PUBLISHER_REGION": product.POLICY["region"],
            "RELEASE_APP_ID": str(product.PUBLISHER_APP),
            "RELEASE_APP_BOT_ID": str(product.PUBLISHER_ID),
            "RELEASE_INSTALLATION_ID": str(product.PUBLISHER_INSTALLATION),
        }
        self.original = "Existing release notes.\r\nDéjà verified.\n"
        self.body = self.original
        self.root = f"repos/{product.REPO}/"
        self.end = self.root + "releases/" + d["release_id"]
        self.run = {
            "id": 222,
            "run_attempt": 1,
            "event": "workflow_dispatch",
            "path": product.CALLER,
            "head_branch": "main",
            "head_sha": self.source,
            "repository": self.repo,
            "head_repository": self.repo,
            "actor": self.sender,
            "triggering_actor": self.sender,
            "referenced_workflows": [{"path": product.SHARED + "@" + self.shared, "sha": self.shared}],
        }
        self.verrun = dict(
            self.run,
            id=331,
            path=product.VERIFIER,
            event="release",
            status="completed",
            conclusion="success",
            actor={"id": product.PUBLISHER_ID if index else 999},
        )
        self.verify_results = ["success", "success"] if index else ["skipped", "skipped"]
        self.w = {
            "schema_version": 1,
            "repository_id": str(product.REPO_ID),
            "release_id": d["release_id"],
            "correlation_id": d["correlation_id"],
            "tag": d["tag"],
            "prerelease": False,
            "sender_id": str(self.verrun["actor"]["id"]),
            "verify_run_id": "331",
            "verify_run_attempt": "1",
            "verdict": "verified" if index else "wrong_sender",
            "release_body_sha256": product.sha(self.body.encode()),
        }
        metadata = {
            "repository": product.REPO,
            "commit": self.source,
            "version": d["tag"],
            "image": "registry.example/demo@sha256:" + "d" * 64,
            "package": "registry.example/manifests@sha256:" + "c" * 64,
        }
        files = {
            "release.json": canon(metadata),
            "registry-proof.json": canon(
                dict(metadata, provenance_verified=True, image_source_commit=self.source)
            ),
            "sbom.json": b"{}",
            "release-manifest.json": b"{}",
        }
        files["SHA256SUMS"] = product.release.checksum_file(files)
        self.assets = {
            name: {"id": 101 + i, "name": name, "digest": "sha256:" + product.sha(raw)}
            for i, (name, raw) in enumerate(files.items())
        }
        self.files = {self.root + "releases/assets/" + str(self.assets[k]["id"]): v for k, v in files.items()}
        self.lookup = {}
        self.store(701, "demo-input-222-1", 222, "outcome.json", self.raw)
        self.witness()
        self.writes = 0
        self.key = 0
        self.save()

    def save(self):
        Path(self.env["GITHUB_EVENT_PATH"]).write_bytes(canon(self.event))

    def witness(self):
        self.store(771, "demo-event-331-1", 331, "witness.json", canon(self.w) + b"\n")

    def store(self, number, name, run, member, raw):
        target = io.BytesIO()
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr(member, raw)
        body = target.getvalue()
        path = self.root + "actions/artifacts/" + str(number)
        self.lookup[path] = {
            "id": number,
            "name": name,
            "expired": False,
            "digest": "sha256:" + product.sha(body),
            "size_in_bytes": len(body),
            "workflow_run": {
                "id": run,
                "head_sha": self.source,
                "repository_id": product.REPO_ID,
                "head_repository_id": product.REPO_ID,
            },
        }
        self.lookup[path + "/zip"] = body

    def get(self, path):
        if path == self.end:
            return {
                "id": int(self.data["release_id"]),
                "immutable": True,
                "draft": False,
                "prerelease": self.w["prerelease"],
                "tag_name": self.data["tag"],
                "author": {"id": product.PUBLISHER_ID},
                "target_commitish": self.source,
                "body": self.body,
                "assets": list(self.assets.values()),
            }
        if path.endswith("/actions/runs/331/attempts/1/jobs?per_page=100"):
            jobs = [
                {
                    "name": name,
                    "head_sha": self.source,
                    "run_id": 331,
                    "conclusion": conclusion,
                    "steps": [{"name": "Retain event witness", "conclusion": "success"}],
                }
                for name, conclusion in zip(
                    ("event-witness", "verify / verify", "check-demo"), ("success", *self.verify_results)
                )
            ]
            return {"jobs": jobs, "total_count": len(jobs)}
        routes = {
            "actions/runs/222/attempts/1": self.run,
            "actions/runs/222": dict(self.run, status="in_progress"),
            "contents/" + product.CALLER + "?ref=" + self.source: {"sha": "3" * 40},
            "actions/runs/331": self.verrun,
            "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": self.source}},
            "contents/" + product.VERIFIER + "?ref=" + self.source: {"sha": self.verifier},
            "commits/" + self.data["tag"]: {"sha": self.source},
        }
        return self.lookup[path] if path in self.lookup else routes[path.removeprefix(self.root)]

    @contextlib.contextmanager
    def credential(self):
        self.key += 1
        yield "synthetic"

    def write(self, method, path, token, body):
        assert (method, path, token) == ("PATCH", "/" + self.end, "synthetic") and set(body) == {"body"}
        self.body = body["body"]
        self.writes += 1

    def exercise(self, writer=None):
        return product.patch_note(
            self.env,
            self.get,
            lambda p, _: self.lookup[p],
            self.files.__getitem__,
            self.credential,
            writer or self.write,
        )


class PolicyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        original = os.getcwd()
        self.addCleanup(os.chdir, original)
        os.chdir(temp.name)
        target = Path("service/scripts")
        target.mkdir(parents=True)
        raw = (FIXTURE.parent / "policy.json").read_bytes()
        (target / "release-outcome-policy.json").write_bytes(raw)
        (target / "validate_release_outcome.py").write_bytes((FIXTURE.parent / "validator.py").read_bytes())
        product.enroll(
            {
                "SERVICE_RELEASE_OUTCOME_POLICY_SHA256": product.sha(raw),
                "GITHUB_REPOSITORY": "example-org/demo-service",
                "GITHUB_REPOSITORY_ID": "10101",
                "GITHUB_REPOSITORY_OWNER_ID": "101",
            }
        )


class OutcomeTest(PolicyTest):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def test_real_provider_examples_replay_and_preservation(self):
        for i, result in enumerate(("held", "failed", "serving")):
            with self.subTest(result=result):
                s = Service(self.temp.name, i)
                s.exercise()
                s.exercise()
                self.assertEqual((s.writes, s.key), (1, 1))
                self.assertTrue(s.body.startswith(s.original))
                self.assertIn(f"Example outcome: {result} (", s.body)
                self.assertTrue(s.body.endswith("sha256:" + product.sha(s.raw) + " -->"))

    def test_original_publication_evidence_must_match_outcome(self):
        for case in (
            "different correlation",
            "missing receipt correlation",
            "old witness",
            "wrong attempt",
            "expired artifact",
        ):
            with self.subTest(case=case):
                s = Service(self.temp.name)
                if case == "different correlation":
                    s.w["correlation_id"] = s.data["correlation_id"] + "-other"
                elif case == "missing receipt correlation":
                    del s.data["correlation_id"]
                    s.raw = canon(s.data)
                    s.event["inputs"] = {
                        "receipt": s.raw.decode(),
                        "receipt_sha256": "sha256:" + product.sha(s.raw),
                    }
                    s.store(701, "demo-input-222-1", 222, "outcome.json", s.raw)
                    s.save()
                elif case == "old witness":
                    del s.w["correlation_id"]
                elif case == "wrong attempt":
                    s.w["verify_run_attempt"] = "2"
                s.witness()
                if case == "expired artifact":
                    s.lookup[s.root + "actions/artifacts/771"]["expired"] = True
                with self.assertRaises(ValueError):
                    s.exercise()
                self.assertEqual((s.key, s.writes), (0, 0))

    def test_report_only_verdicts_and_failed_aggregate(self):
        for reason, results, aggregate in [
            ("prerelease", ["skipped", "skipped"], "success"),
            ("invalid_verification", ["failure", "skipped"], "failure"),
            ("invalid_verification", ["success", "failure"], "failure"),
            ("invalid_verification", ["success", "success"], "success"),
        ]:
            with self.subTest(verdict=reason, results=results):
                s = Service(self.temp.name, 0)
                s.data["reason"] = reason
                s.raw = canon(s.data)
                s.event["inputs"] = {"receipt": s.raw.decode(), "receipt_sha256": "sha256:" + product.sha(s.raw)}
                s.store(701, "demo-input-222-1", 222, "outcome.json", s.raw)
                s.verify_results = results
                s.verrun.update(actor={"id": product.PUBLISHER_ID}, conclusion=aggregate)
                s.w.update(sender_id=str(product.PUBLISHER_ID), verdict=reason, prerelease=reason == "prerelease")
                s.witness()
                s.save()
                s.exercise()
                self.assertEqual(s.writes, 1)
                self.assertIn("held (" + reason + ")", s.body)

    def test_changed_outcome_and_modified_prior_text_hold(self):
        s = Service(self.temp.name)
        s.exercise()
        recorded = s.body
        s.body = "manual edit\n" + recorded
        with self.assertRaises(ValueError):
            s.exercise()
        self.assertEqual((s.writes, s.key), (1, 1))
        other = Service(self.temp.name, 1)
        other.body = recorded
        with self.assertRaises(ValueError):
            other.exercise()
        self.assertEqual((other.writes, other.key), (0, 0))

    def test_lost_patch(self):
        s = Service(self.temp.name)

        def lost(*a):
            s.write(*a)
            raise TimeoutError()

        s.exercise(lost)
        self.assertEqual(s.writes, 1)
        s = Service(self.temp.name)

        def before(*a):
            raise TimeoutError()

        with self.assertRaisesRegex(ValueError, "could not be reconciled"):
            s.exercise(before)
        self.assertEqual((s.writes, s.key), (0, 1))

    def test_reject_before_credential(self):
        changes = {
            "wrong caller": lambda s: s.env.update(GITHUB_ACTOR="coder"),
            "redispatch": lambda s: s.env.update(GITHUB_RUN_ATTEMPT="2"),
            "disabled": lambda s: s.env.update(SERVICE_RELEASE_OUTCOME_ENABLED="false"),
            "editor window closed": lambda s: s.env.update(SERVICE_RELEASE_OUTCOME_SOLE_EDITOR="false"),
            "changed original body": lambda s: setattr(s, "body", "manual change"),
            "different marker": lambda s: setattr(s, "body", s.body + "<!-- example-outcome.v1 sha256:other -->"),
            "changed shared revision": lambda s: s.env.update(SHARED_REVISION="b" * 40),
            "spoofed intake": lambda s: s.lookup[s.root + "actions/artifacts/701"].update(expired=True),
            "artifact substitution": lambda s: s.env.update(SERVICE_RELEASE_INTAKE_ARTIFACT_ID="771"),
            "intake run mismatch": lambda s: s.lookup[s.root + "actions/artifacts/701"]["workflow_run"].update(
                id=223
            ),
            "archive tampered": lambda s: s.lookup.update({s.root + "actions/artifacts/701/zip": b"tamper"}),
            "fake outcome caller": lambda s: s.env.update(SERVICE_RELEASE_OUTCOME_CALLER_BLOB="f" * 40),
            "fake verifier": lambda s: s.env.update(SERVICE_RELEASE_OUTCOME_VERIFIER_BLOB="f" * 40),
            "wrong release origin": lambda s: s.verrun.update(event="workflow_dispatch"),
            "unexpected verification skip": lambda s: setattr(s, "verify_results", ["skipped", "success"]),
            "cancelled check": lambda s: s.verrun.update(conclusion="cancelled"),
            "changed asset": lambda s: s.files.update({next(iter(s.files)): b"changed"}),
            "wrong installation": lambda s: s.env.update(RELEASE_INSTALLATION_ID="7"),
        }
        for reason, change in changes.items():
            with self.subTest(reason=reason):
                s = Service(self.temp.name)
                change(s)
                with self.assertRaises(ValueError):
                    s.exercise()
                self.assertEqual((s.key, s.writes), (0, 0))

    def test_rejects_malformed_receipts_even_when_original_and_archive_match(self):
        cases = (
            (2, "unregistered root field", lambda d: d.update(note="user text")),
            (2, "missing attempt", lambda d: d.pop("attempt")),
            (1, "missing failed attempt", lambda d: d.pop("attempt")),
            (0, "attempt on held", lambda d: d.update(attempt={})),
            (2, "unknown attempt field", lambda d: d["attempt"].update(extra="foo")),
            (2, "missing attempt field", lambda d: d["attempt"].pop("image_digest")),
            (2, "malformed digest", lambda d: d["attempt"].update(package_digest="sha256:abc")),
            (2, "malformed source", lambda d: d["attempt"].update(source_sha="unreviewed")),
            (2, "wrong additional digest", lambda d: d["attempt"].update(reservation_id="not-a-digest")),
            (2, "missing observation", lambda d: d.pop("observation")),
            (2, "extra observation field", lambda d: d["observation"].update(note="unexpected")),
            (2, "wrong observed state", lambda d: d["observation"].update(state="unknown")),
            (2, "extra nested field", lambda d: d["observation"]["targets"][0].update(extra=True)),
            (2, "wrong nested count", lambda d: d["observation"]["targets"][0].update(ordinal=True)),
            (2, "empty target list", lambda d: d["observation"].update(targets=[])),
            (2, "bad delivery", lambda d: d.update(delivery_id="not-a-delivery")),
            (2, "bad timestamp", lambda d: d.update(observed_at="2026-02-31T00:00:00Z")),
        )
        for index, name, change in cases:
            with self.subTest(outcome=index, field=name):
                s = Service(self.temp.name, index)
                change(s.data)
                s.raw = canon(s.data)
                s.event["inputs"] = {"receipt": s.raw.decode(), "receipt_sha256": "sha256:" + product.sha(s.raw)}
                s.store(701, "demo-input-222-1", 222, "outcome.json", s.raw)
                s.save()
                with self.assertRaises(ValueError):
                    s.exercise()
                self.assertEqual((s.key, s.writes), (0, 0))

    def test_closed_held_extension_and_original_archive(self):
        s = Service(self.temp.name, 0)
        stale = dict(s.data, reason="waiting", previous={"revision": s.source})
        self.assertEqual(product.parse_receipt(canon(stale)), stale)
        for bad in (dict(stale, previous={"revision": s.source, "other": True}),
                    dict(stale, reason="wrong_sender")):
            with self.assertRaises(ValueError):
                product.parse_receipt(canon(bad))
        changed = canon(dict(s.data, release_id="472"))
        s.event["inputs"] = {"receipt": changed.decode(), "receipt_sha256": "sha256:" + product.sha(changed)}
        s.save()
        with self.assertRaisesRegex(ValueError, "Retained receipt differs"):
            s.exercise()
        self.assertEqual((s.key, s.writes), (0, 0))

    def test_noncanonical_input(self):
        s = Service(self.temp.name)
        with self.assertRaises(ValueError):
            product.parse_receipt(s.raw[:-1] + b',"outcome":"serving"}')
        with self.assertRaises(ValueError):
            product.parse_receipt(s.raw + b"\n")


class ProbeTest(PolicyTest):
    def fixture(self, denied):
        sender = {
            "id": 111 if denied else product.TRIGGER_ID,
            "login": "test-owner" if denied else product.TRIGGER,
            "type": "User" if denied else "Bot",
        }
        repo = {"id": product.REPO_ID, "full_name": product.REPO, "owner": {"id": product.OWNER_ID}}
        env = {
            "SERVICE_RELEASE_PROBE_ENABLED": "true",
            "SERVICE_RELEASE_DENIED_ACTOR_ID": "111",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REPOSITORY": product.REPO,
            "GITHUB_REPOSITORY_ID": str(product.REPO_ID),
            "GITHUB_REPOSITORY_OWNER_ID": str(product.OWNER_ID),
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_REF_PROTECTED": "true",
            "GITHUB_WORKFLOW_REF": product.REPO + "/.github/workflows/verify-signer.yml@refs/heads/main",
            "SHARED_REPOSITORY": "teric-io/.github",
            "SHARED_REVISION": "d" * 40,
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_RUN_ID": "22",
            "GITHUB_ACTOR": sender["login"],
            "GITHUB_TRIGGERING_ACTOR": sender["login"],
            "GITHUB_ACTOR_ID": str(sender["id"]),
            "ACTIONS_ID_TOKEN_REQUEST_URL": "https://fixture.actions.githubusercontent.com/id-token?request=123",
            "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "fixture-request",
        }
        return env, {"ref": "refs/heads/main", "repository": repo, "sender": sender, "inputs": {}}

    def test_named_sts_outcomes(self):
        import urllib.parse

        for denied, status, error, expected, unrelated in (
            (True, 403, "AccessDenied", True, False),
            (False, 403, "AccessDenied", True, True),
            (False, 200, "", False, True),
            (True, 200, "", False, False),
            (True, 403, "ExpiredToken", False, False),
            (False, 200, "", True, False),
            (False, 403, "AccessDenied", False, False),
        ):
            with self.subTest(denied=denied, status=status, error=error):
                env, event = self.fixture(denied)
                calls = []

                def fetch(req):
                    calls.append(req.full_url)
                    if req.full_url.startswith("https://fixture.actions."):
                        self.assertTrue(req.full_url.endswith("audience=sts.amazonaws.com"))
                        import base64

                        claims = {
                            "iss": "https://token.actions.githubusercontent.com",
                            "aud": "sts.amazonaws.com",
                            "sub": product.POLICY["subject"],
                            "repository_id": "10101",
                            "repository_owner_id": "101",
                            "environment": "service-release-cut",
                            "ref": "refs/heads/main",
                            "actor_id": env["GITHUB_ACTOR_ID"],
                            "workflow_ref": env["GITHUB_WORKFLOW_REF"],
                            "run_id": "22",
                            "run_attempt": "1",
                        }
                        if not unrelated:
                            claims["job_workflow_ref"] = product.SHARED + "@" + env["SHARED_REVISION"]
                        return 200, canon(
                            {
                                "value": "header."
                                + base64.urlsafe_b64encode(canon(claims)).decode().rstrip("=")
                                + ".sig"
                            }
                        )
                    self.assertEqual(req.full_url, "https://sts.us-west-2.amazonaws.com/")
                    params = urllib.parse.parse_qs(req.data.decode())
                    self.assertEqual(params["Action"], ["AssumeRoleWithWebIdentity"])
                    self.assertEqual(params["RoleArn"], ["arn:aws:iam::123456789012:role/example-signer"])
                    self.assertEqual(json.loads(params["Policy"][0]), probe.POLICY)
                    xml = (
                        "<Error><Code>" + error + "</Code></Error>"
                        if status != 200
                        else "<Credentials><AccessKeyId>a</AccessKeyId><SecretAccessKey>b</SecretAccessKey><SessionToken>c</SessionToken></Credentials>"
                    )
                    return status, (
                        '<Result xmlns="https://sts.amazonaws.com/doc/2011-06-15/">' + xml + "</Result>"
                    ).encode()

                def read(credentials):
                    self.assertFalse(denied)
                    calls.append("identity-only")
                    return {
                        "Account": "123456789012",
                        "Arn": "arn:aws:sts::123456789012:assumed-role/example-signer/release-identity-22",
                    }

                if expected:
                    self.assertTrue(probe.probe(env, event, fetch, read, unrelated=unrelated))
                else:
                    with self.assertRaises(ValueError):
                        probe.probe(env, event, fetch, read, unrelated=unrelated)
                self.assertEqual(len(calls), 3 if status == 200 and not denied and not unrelated else 2)

    def test_wrong_probe_context_uses_no_oidc(self):
        for field, value in {
            "GITHUB_REF": "refs/heads/other",
            "SERVICE_RELEASE_PROBE_ENABLED": "false",
            "SERVICE_RELEASE_DENIED_ACTOR_ID": "222",
            "GITHUB_TRIGGERING_ACTOR": "other",
            "GITHUB_RUN_ATTEMPT": "2",
        }.items():
            with self.subTest(field=field):
                env, event = self.fixture(True)
                env[field] = value
                with self.assertRaises(ValueError):
                    probe.probe(env, event, lambda _: self.fail("unexpected OIDC request"))


class IntakeExecutableTest(PolicyTest):
    def test_original_event_through_executable(self):
        import base64
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as temp:
            s = Service(temp)
            routes = {}
            for path in [
                s.root + "actions/runs/222/attempts/1",
                s.root + "actions/runs/222",
                s.root + "contents/" + product.CALLER + "?ref=" + s.source,
                s.root + "git/ref/heads/main",
                s.root + "actions/runs/331",
                s.root + "contents/" + product.VERIFIER + "?ref=" + s.source,
                s.root + "actions/runs/331/attempts/1/jobs?per_page=100",
                s.end,
                s.root + "commits/" + s.data["tag"],
                *s.lookup,
            ]:
                value = s.get(path)
                routes[path] = base64.b64encode(value if type(value) is bytes else canon(value)).decode()
            for path, data in s.files.items():
                routes[path] = base64.b64encode(data).decode()
            root = Path(temp)
            (root / "routes.json").write_text(json.dumps(routes))
            gh = root / "gh"
            gh.write_text(
                "#!" + sys.executable + "\nimport base64,json,os,sys\nfrom pathlib import Path\n"
                "assert sys.argv[1]=='api' and '--method' not in sys.argv\n"
                "routes=json.loads((Path(__file__).parent/'routes.json').read_text())\n"
                "sys.stdout.buffer.write(base64.b64decode(routes[sys.argv[-1]]))\n"
            )
            gh.chmod(0o700)
            env = {
                "PATH": temp + os.pathsep + os.defpath,
                "RUNNER_TEMP": temp,
                "GITHUB_OUTPUT": str(root / "output"),
                **s.env,
            }
            executable = [sys.executable, "-I", str(Path(product.__file__)), "intake"]
            ok = subprocess.run(executable, env=env, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr.decode())
            receipt = root / "outcome.json"
            self.assertEqual(receipt.read_bytes(), s.raw)
            result = subprocess.run(executable[:-1] + ["verify"], env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertTrue((root / "output").read_text().endswith("needs-write=true\n"))
            s.event["sender"]["id"] = 42
            s.save()
            rejected = subprocess.run(executable, env=env, capture_output=True)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(b"Unexpected dispatch repository, sender or ref", rejected.stderr)
