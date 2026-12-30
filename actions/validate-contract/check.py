"""Read the root contract at the event commit without a caller checkout."""
import base64
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

NAME = "infra.contracts.yaml"
ROOT = Path(__file__).resolve().parent
LIMIT = 4 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{40}")
PARTIAL_WARNING = re.compile(
    rb"warning: version 1\.1 contract has dependency_spec\.coverage partial "
    rb"during INFRA-040 migration; open coverage gaps remain; planned checks: [0-9]+\n"
)


def get(repo, endpoint):
    conn = http.client.HTTPSConnection("api.github.com", timeout=30)
    try:
        conn.request("GET", f"/repos/{repo}/git/{endpoint}", headers={
            "User-Agent": "infra-contract-check",
            "Authorization": "Bearer " + os.environ["CONTRACT_TOKEN"],
            "Accept": "application/vnd.github+json",
        })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("unavailable Git object")
        raw = response.read(2 * LIMIT + 1)
        if len(raw) > 2 * LIMIT:
            raise ValueError("response too large")
        return json.loads(raw)
    finally:
        conn.close()


def read_contract(env, fetch=get):
    repo = env["GITHUB_REPOSITORY"]
    event = env["GITHUB_EVENT_NAME"]
    if not re.fullmatch(r"teric-io/[A-Za-z0-9_.-]+", repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("unexpected caller")
    if event not in ("pull_request_target", "push"):
        raise ValueError("unexpected event")
    sha = env["CONTRACT_PR_HEAD"] if event == "pull_request_target" else env["GITHUB_SHA"]

    def obj(kind, oid):
        if not SHA.fullmatch(oid):
            raise ValueError("invalid object identifier")
        result = fetch(repo, f"{kind}/{oid}")
        if result["sha"] != oid:
            raise ValueError("revision mismatch")
        return result

    commit = obj("commits", sha)
    tree = obj("trees", commit["tree"]["sha"])
    if tree["truncated"] is not False:
        raise ValueError("incomplete tree")
    entry, = [item for item in tree["tree"] if item["path"] == NAME]
    if entry["type"] != "blob" or entry["mode"] not in ("100644", "100755"):
        raise ValueError("not a regular file")
    if not 0 < entry["size"] <= LIMIT:
        raise ValueError("invalid file size")
    blob = obj("blobs", entry["sha"])
    if blob["encoding"] != "base64" or blob["size"] != entry["size"]:
        raise ValueError("invalid content")
    data = base64.b64decode(blob["content"].replace("\n", ""), validate=True)
    if len(data) != entry["size"]:
        raise ValueError("incomplete content")
    return repo, data


def validate(validator, repo, data):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / NAME
        path.write_bytes(data)
        result = subprocess.run(
            [validator, ROOT / "infra.contracts.schema.json", repo, path],
            env={}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=30,
        )
        if result.returncode:
            return False
        if result.stderr:
            # Never forward validator text or contract identifiers to the runner.
            if not PARTIAL_WARNING.fullmatch(result.stderr):
                return False
            print("::warning::Valid partial infrastructure contract. "
                  "Dependency coverage remains incomplete. Run inventory QA before retirement.")
        return True


if __name__ == "__main__":
    try:
        valid = validate(os.environ["CONTRACT_VALIDATOR"], *read_contract(os.environ))
    except Exception:
        sys.exit("Cannot check the exact root infra.contracts.yaml. Check the file, revision and contents permission.")
    if not valid:
        sys.exit("Expected a valid version 1.1 contract for this repository. Run the pinned validator locally for details.")
    print("Infrastructure contract passed.")
