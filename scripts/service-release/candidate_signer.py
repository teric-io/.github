"""Issue one derived annotated tag inside the protected publisher workflow."""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publisher
import release
from semantic_candidate import SHA, versions


def checked_build(repo, commit):
    workflow = os.environ["RELEASE_CHECK_WORKFLOW"]
    release.require(re.fullmatch(r"[a-zA-Z0-9_-]+\.ya?ml", workflow), "Invalid build workflow")
    run_list = release.api(f"repos/{repo}/actions/workflows/{workflow}/runs?event=push&branch=main&head_sha={commit}&per_page=100")
    runs = run_list["workflow_runs"]
    release.require(len(runs) == run_list["total_count"] == 1, "Expected one protected merge CI run")
    run = runs[0]
    release.require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
                    and run["path"] == ".github/workflows/" + workflow and run["event"] == "push"
                    and run["head_branch"] == "main" and run["head_sha"] == commit
                    and run["status"] == "completed" and run["conclusion"] == "success"
                    and type(run["id"]) is int and type(run["run_attempt"]) is int, "Protected merge CI has not passed")
    return f"https://github.com/{repo}/actions/runs/{run['id']}/attempts/{run['run_attempt']}"


def require_image_source(metadata, receipt):
    release.require(SHA.fullmatch(metadata["commit"]) and receipt.get("image_source_commit") == metadata["commit"],
                    "Candidate image source differs from the tagged commit")


def write_tag(identity, metadata, receipt, build_check):
    repo, commit, tag = metadata["repository"], metadata["commit"], identity["tag"]
    require_image_source(metadata, receipt)
    release.require(identity["version"] == metadata["version"]
                    and not receipt.get("release_request"), "Candidate evidence mismatch")
    expected_tag = f"{metadata['version']}-rc.{identity['pr']}.{os.environ['GITHUB_RUN_ID']}"
    release.require(tag == expected_tag and release.VERSION.fullmatch(metadata["version"]), "Expected derived candidate tag")
    record = {**metadata, **identity, "image_source": receipt["image_source_commit"],
              "build_check": build_check, "run_id": os.environ["GITHUB_RUN_ID"], "provenance": receipt["provenance_ref"],
              "package_artifact_id": os.environ["PACKAGE_ARTIFACT_ID"],
              "evidence_artifact_id": os.environ["EVIDENCE_ARTIFACT_ID"]}
    prefix = f"/repos/{repo}/git"
    def existing(token):
        refs = publisher.github("GET", f"{prefix}/matching-refs/tags/{tag}", token)
        return next((r["object"] for r in refs if r["ref"] == f"refs/tags/{tag}"), None)
    message = json.dumps(record, sort_keys=True)
    with publisher.installation_token() as token:
        ref = existing(token)
        if ref is None:
            tip = release.api(f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
            release.require(tip == commit, "New candidate must be built from current protected main")
            obj = publisher.github("POST", prefix + "/tags", token,
                                   {"tag": tag, "message": message,
                                    "object": commit, "type": "commit"})
            try:
                publisher.github("POST", prefix + "/refs", token,
                                 {"ref": "refs/tags/" + tag, "sha": obj["sha"]})
            except (ValueError, OSError):
                if existing(token) is None:
                    raise
            ref = existing(token)
        release.require(ref and ref["type"] == "tag" and SHA.fullmatch(ref["sha"]), "Candidate ref must be an annotated tag")
        saved = publisher.github("GET", f"{prefix}/tags/{ref['sha']}", token)
        release.require(saved["sha"] == ref["sha"] and saved["tag"] == tag and saved["object"]["type"] == "commit"
                        and saved["object"]["sha"] == commit and saved["message"] == message,
                        "Existing candidate has different source or evidence")
        return ref["sha"]


def authorize():
    env = os.environ
    release.require(env.get("SIGNER_OPERATION") == "candidate-tag" and env.get("CANDIDATE_ENABLED") == "true",
                    "Candidate operation is disabled")
    login = env["RELEASE_TRIGGER_LOGIN"]
    actor = env["RELEASE_TRIGGER_ACTOR_ID"]
    release.require(login.endswith("[bot]") and actor.isdecimal() and env["GITHUB_ACTOR_ID"] == actor
                    and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == login,
                    "Unexpected candidate trigger identity")
    release.require(env["EXPECTED_CHECK_WORKFLOW"] == env["RELEASE_CHECK_WORKFLOW"]
                    and env["EXPECTED_INITIAL_VERSION"] == env["INITIAL_RELEASE_VERSION"]
                    and release.VERSION.fullmatch(env["INITIAL_RELEASE_VERSION"]),
                    "Candidate request differs from protected version or CI configuration")
    identity = versions()
    metadata = release.cut_metadata()
    release.require(identity["version"] == metadata["version"], "Candidate version changed")
    release.verify_run_artifacts()
    check = checked_build(metadata["repository"], metadata["commit"])
    receipt = json.loads(Path("evidence/registry-proof.json").read_bytes())
    require_image_source(metadata, receipt)
    return identity, metadata, receipt, check


def main():
    release.require(sys.argv[1:] in (["verify"], ["tag"]), "Unknown candidate operation")
    identity, metadata, receipt, check = authorize()
    if sys.argv[1:] == ["tag"]:
        oid = write_tag(identity, metadata, receipt, check)
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"tag={identity['tag']}", file=output)
            print(f"tag-object={oid}", file=output)


if __name__ == "__main__":
    main()
