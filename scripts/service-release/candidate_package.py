"""Read the signed workflow's RC record and stage its original package for promotion."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publisher
import release

SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
RC = re.compile(r"(v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*))-rc\.([1-9][0-9]*)\.([1-9][0-9]*)")
SIGNING_STEP = "Issue and read back the derived candidate tag"


def resolve(tag, expected_version, signer):
    env = os.environ
    repo, source = env["GITHUB_REPOSITORY"], env["GITHUB_SHA"]
    match = RC.fullmatch(tag)
    release.require(match and SHA.fullmatch(signer) and SHA.fullmatch(source)
                    and re.fullmatch(r"teric-io/[\w.-]+", repo), "Invalid candidate or signer revision")
    version, pr, run_id = match.groups()
    release.require(version == expected_version, "Release version differs from the selected candidate")
    workflow = env["GITHUB_WORKFLOW_REF"]
    release.require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_REF"] == "refs/heads/main"
                    and env["GITHUB_REF_PROTECTED"] == "true" and workflow.startswith(repo + "/.github/workflows/")
                    and workflow.endswith("@refs/heads/main"), "Expected the protected service workflow")
    prefix = f"repos/{repo}/"
    ref = release.api(prefix + "git/ref/tags/" + tag)
    obj = ref["object"]
    release.require(ref["ref"] == "refs/tags/" + tag and obj["type"] == "tag" and SHA.fullmatch(obj["sha"]),
                    "Expected the selected annotated tag")
    saved = release.api(prefix + "git/tags/" + obj["sha"])
    release.require(saved["sha"] == obj["sha"] and saved["tag"] == tag and saved["object"]["type"] == "commit"
                    and saved["object"]["sha"] == source and len(saved["message"]) <= 8192,
                    "Candidate tag differs from the selected source")
    record = json.loads(saved["message"], object_pairs_hook=publisher.unique_fields)
    release.validate_identity(record, repo, version, source)
    release.require(record["tag"] == tag and type(record["pr"]) is int and str(record["pr"]) == pr
                    and record["run_id"] == run_id and record["image_source"] == source
                    and re.fullmatch(r"[1-9][0-9]*", record["package_artifact_id"]),
                    "Candidate annotation differs from the tag, source or package identity")

    run = release.api(prefix + "actions/runs/" + run_id)
    repo_id = int(env["GITHUB_REPOSITORY_ID"])
    login = env["GITHUB_ACTOR"]
    path = workflow.removeprefix(repo + "/").removesuffix("@refs/heads/main")
    release.require(str(run["id"]) == run_id and run["event"] == "workflow_dispatch"
                    and run["path"] == path and run["head_sha"] == source and run["head_branch"] == "main"
                    and run["repository"]["id"] == run["head_repository"]["id"] == repo_id
                    and run["repository"]["full_name"] == run["head_repository"]["full_name"] == repo
                    and run["status"] == "completed" and run["conclusion"] == "success"
                    and login.endswith("[bot]") and login == env["GITHUB_TRIGGERING_ACTOR"]
                    and all(run[key]["login"] == login and str(run[key]["id"]) == env["GITHUB_ACTOR_ID"]
                            for key in ("actor", "triggering_actor")),
                    "Candidate run failed protected workflow, source or actor checks")
    tag_workflow = f"teric-io/.github/.github/workflows/service-release-tag.yml@{signer}"
    release.require(any(w["path"] == tag_workflow and w["sha"] == signer for w in run["referenced_workflows"]),
                    "Candidate run did not reference the admitted signing workflow")
    attempt = run["run_attempt"]
    release.require(type(attempt) is int and attempt > 0, "Invalid candidate run attempt")
    jobs = release.api(prefix + f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
    signing = [(job, step) for job in jobs["jobs"] for step in job.get("steps", []) if step["name"] == SIGNING_STEP]
    release.require(jobs["total_count"] == len(jobs["jobs"]) and len(signing) == 1, "Incomplete candidate signing evidence")
    job, step = signing[0]
    release.require(str(job["run_id"]) == run_id and job["head_sha"] == source and job["conclusion"] == "success"
                    and step["status"] == "completed" and step["conclusion"] == "success",
                    "Candidate signing step did not succeed")
    artifact = release.api(prefix + "actions/artifacts/" + record["package_artifact_id"])
    origin = artifact["workflow_run"]
    name = re.fullmatch(rf"service-package-{run_id}-([1-9][0-9]*)-{source}-[0-9a-f-]{{36}}", artifact["name"])
    release.require(name and int(name[1]) <= attempt and artifact["expired"] is False
                    and str(artifact["id"]) == record["package_artifact_id"] and DIGEST.fullmatch(artifact["digest"])
                    and str(origin["id"]) == run_id and origin["head_sha"] == source
                    and origin["repository_id"] == origin["head_repository_id"] == repo_id,
                    "Candidate package artifact is unavailable or belongs to another build")
    return dict(record, tag_object=obj["sha"]), artifact


def stage(repo, artifact, destination):
    with tempfile.TemporaryFile(dir=destination.parent) as archive:
        subprocess.run(["gh", "api", f"repos/{repo}/actions/artifacts/{artifact['id']}/zip"], stdout=archive, check=True)
        archive.seek(0)
        release.require("sha256:" + hashlib.file_digest(archive, "sha256").hexdigest() == artifact["digest"],
                        "Downloaded candidate artifact digest differs from GitHub")
        archive.seek(0)
        with zipfile.ZipFile(archive) as files:
            release.require(files.namelist() == ["oci-layout.tar"], "Expected exactly one candidate package")
            with files.open("oci-layout.tar") as member, tempfile.NamedTemporaryFile(dir=destination.parent) as staged:
                shutil.copyfileobj(member, staged)
                staged.flush()
                os.link(staged.name, destination)


if __name__ == "__main__":
    record, artifact = resolve(os.environ["CANDIDATE_TAG"], os.environ["RELEASE_VERSION"],
                               os.environ["CANDIDATE_SIGNER_REVISION"])
    directory = Path(tempfile.mkdtemp(prefix="release-candidate-", dir=os.environ["RUNNER_TEMP"]))
    archive = directory / "oci-layout.tar"
    stage(record["repository"], artifact, archive)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        for key, value in (("archive", archive), ("image-reference", record["image"]), ("package-reference", record["package"]),
                           ("tag-object", record["tag_object"])):
            print(f"{key}={value}", file=output)
