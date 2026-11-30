"""Read the original protected service outcome dispatch and its immutable witnesses."""

import datetime
import hashlib
import http.client
import io
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import publisher
import release

SHARED = "teric-io/.github/.github/workflows/service-release-publish.yml"
SHA = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")
ID = r"[1-9][0-9]{0,18}"
DIGEST = r"sha256:[0-9a-f]{64}"
require = release.require
POLICY = {}


def enroll(env):
    # The protected registration selects exactly these private data bytes.
    # Never evaluate caller code in a job with OIDC or a publisher identity.
    global \
        REPO, \
        REPO_ID, \
        OWNER_ID, \
        TRIGGER_ID, \
        TRIGGER, \
        CALLER, \
        VERIFIER, \
        PUBLISHER_ID, \
        PUBLISHER_APP, \
        PUBLISHER_INSTALLATION
    path = Path("service/scripts/release-outcome-policy.json")
    with path.open("rb") as config:
        raw = config.read(16385)
    digest = env.get("SERVICE_RELEASE_OUTCOME_POLICY_SHA256", "")
    require(
        len(raw) <= 16384 and HASH.fullmatch(digest) and sha(raw) == digest, "Unadmitted service outcome policy"
    )
    p = json.loads(raw, object_pairs_hook=publisher.unique_fields)
    require(
        p["repository"] == env["GITHUB_REPOSITORY"]
        and p["repository_id"] == env["GITHUB_REPOSITORY_ID"]
        and p["owner_id"] == env["GITHUB_REPOSITORY_OWNER_ID"],
        "Outcome policy belongs to another repository",
    )
    for field in ("caller", "probe", "verifier"):
        require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}\.yml", p[field]), "Invalid policy workflow filename")
    for field in ("input_artifact", "member", "witness_artifact", "witness_file", "marker"):
        require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,80}", p[field]), "Invalid policy identifier")
    require(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,64}", p["label"]) and HASH.fullmatch(p["validator_sha256"]),
        "Invalid outcome label or service validator digest",
    )
    POLICY.clear()
    POLICY.update(p)
    REPO, REPO_ID, OWNER_ID = p["repository"], int(p["repository_id"]), int(p["owner_id"])
    TRIGGER_ID, TRIGGER = int(p["trigger_id"]), p["trigger_login"]
    CALLER, VERIFIER = (".github/workflows/" + p[k] for k in ("caller", "verifier"))
    PUBLISHER_ID, PUBLISHER_APP, PUBLISHER_INSTALLATION = (
        int(p[k]) for k in ("publisher_actor", "publisher_app", "publisher_installation")
    )


def sha(data):
    return hashlib.sha256(data).hexdigest()


def same_repository(obj):
    return obj["id"] == REPO_ID and obj["full_name"] == REPO


def is_trigger(actor):
    return actor["id"] == TRIGGER_ID and actor["login"] == TRIGGER and actor["type"] == "Bot"


def origin(env, get):
    """Run this in the read-only job and again before any protected write."""
    require(
        env.get("SERVICE_RELEASE_OUTCOME_ENABLED") == "true"
        and env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        and env["GITHUB_REPOSITORY"] == REPO
        and env["GITHUB_REPOSITORY_ID"] == str(REPO_ID)
        and env["GITHUB_REPOSITORY_OWNER_ID"] == str(OWNER_ID)
        and env["GITHUB_REF"] == "refs/heads/main"
        and env["GITHUB_REF_PROTECTED"] == "true"
        and env["GITHUB_WORKFLOW_REF"] == f"{REPO}/{CALLER}@refs/heads/main"
        and env["GITHUB_RUN_ATTEMPT"] == "1"
        and env["GITHUB_ACTOR_ID"] == str(TRIGGER_ID)
        and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == TRIGGER,
        "Expected the original service trigger on protected main",
    )
    commit, run_id, shared = env["GITHUB_SHA"], env["GITHUB_RUN_ID"], env["SHARED_REVISION"]
    require(
        SHA.fullmatch(commit)
        and re.fullmatch(r"[1-9][0-9]*", run_id)
        and env["SHARED_REPOSITORY"] == "teric-io/.github"
        and SHA.fullmatch(shared),
        "Invalid outcome workflow identity",
    )
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes(), object_pairs_hook=publisher.unique_fields)
    require(
        same_repository(event["repository"])
        and event["repository"]["owner"]["id"] == OWNER_ID
        and is_trigger(event["sender"])
        and event["ref"] in {"refs/heads/main", "main"},
        "Unexpected dispatch repository, sender or ref",
    )
    inputs = event["inputs"]
    require(
        type(inputs) is dict
        and set(inputs) == {"receipt", "receipt_sha256"}
        and type(inputs["receipt"]) is str
        and 0 < len(inputs["receipt"]) <= 8192
        and type(inputs["receipt_sha256"]) is str
        and re.fullmatch(r"sha256:[0-9a-f]{64}", inputs["receipt_sha256"]),
        "Expected the two bounded original dispatch inputs",
    )
    raw = inputs["receipt"].encode()
    require(
        len(raw) <= 8192 and "sha256:" + sha(raw) == inputs["receipt_sha256"],
        "Outcome digest differs from dispatch",
    )
    # A workflow called from a different revision or event cannot supply this run identity.
    base = f"repos/{REPO}/"
    run = get(base + "actions/runs/" + run_id + "/attempts/1")
    require(
        str(run["id"]) == run_id
        and run["run_attempt"] == 1
        and run["event"] == "workflow_dispatch"
        and run["path"] == CALLER
        and run["head_branch"] == "main"
        and run["head_sha"] == commit
        and same_repository(run["repository"])
        and same_repository(run["head_repository"])
        and is_trigger(run["actor"])
        and is_trigger(run["triggering_actor"])
        and sum(w["path"] == f"{SHARED}@{shared}" and w["sha"] == shared for w in run["referenced_workflows"])
        == 1,
        "GitHub run does not match the original service trigger and protected signer",
    )
    latest = get(base + "actions/runs/" + run_id)
    require(
        latest["id"] == run["id"] and latest["run_attempt"] == 1 and latest["status"] == "in_progress",
        "Outcome request is no longer the active original workflow attempt",
    )
    caller_blob = env.get("SERVICE_RELEASE_OUTCOME_CALLER_BLOB", "")
    require(
        SHA.fullmatch(caller_blob) and get(base + "contents/" + CALLER + "?ref=" + commit)["sha"] == caller_blob,
        "Unadmitted service outcome caller bytes",
    )
    tip = get(base + "git/ref/heads/main")
    require(
        tip["ref"] == "refs/heads/main" and tip["object"]["type"] == "commit" and tip["object"]["sha"] == commit,
        "Service main changed after outcome dispatch",
    )
    return raw


def artifact_member(get, download, artifact_id, name, run_id, source, member, limit):
    """Read one bounded file without trusting an archive filename, path or redirect."""
    require(type(artifact_id) is int and artifact_id > 0, "Invalid immutable artifact ID")
    path = f"repos/{REPO}/actions/artifacts/{artifact_id}"
    meta = get(path)
    run = meta["workflow_run"]
    require(
        meta["id"] == artifact_id
        and meta["name"] == name
        and meta["expired"] is False
        and type(meta["size_in_bytes"]) is int
        and 0 < meta["size_in_bytes"] <= limit + 4096
        and run["id"] == run_id
        and run["head_sha"] == source
        and run["repository_id"] == run["head_repository_id"] == REPO_ID
        and re.fullmatch(r"sha256:[0-9a-f]{64}", meta["digest"]),
        "Unexpected artifact identity, digest or origin",
    )
    data = download(path + "/zip", limit + 4096)
    require(
        len(data) == meta["size_in_bytes"] and "sha256:" + sha(data) == meta["digest"],
        "Downloaded archive differs from GitHub",
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(
            len(entries) == 1
            and entries[0].filename == member
            and not entries[0].is_dir()
            and stat.S_IFMT(entries[0].external_attr >> 16) in (0, stat.S_IFREG)
            and not entries[0].flag_bits & 1
            and 0 < entries[0].file_size <= limit,
            "Unexpected outcome archive member",
        )
        with archive.open(entries[0]) as file:
            content = file.read(limit + 1)
        require(0 < len(content) <= limit, "Outcome archive member is too large")
        return content


def bounded_download(path, limit, asset=False):
    # gh controls the authenticated redirect. Never forward a credential ourselves.
    args = ["gh", "api"] + (["-H", "Accept: application/octet-stream"] if asset else [])
    with subprocess.Popen(args + [path], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        data = proc.stdout.read(limit + 1)
        if len(data) > limit:
            proc.kill()
        require(proc.wait() == 0 and len(data) <= limit, "Outcome artifact download failed")
        return data


def keys(obj, names):
    require(type(obj) is dict and set(obj) == set(names.split()), "Unexpected witness fields")


UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
BASE_FIELDS = frozenset(
    "schema_version contract_version correlation_id repository_id release_id channel tag delivery_id "
    "observed_at verification outcome reason".split()
)
ATTEMPT_FIELDS = {"source_sha": "sha", "image_source_sha": "sha", "image_digest": "digest", "package_digest": "digest"}


def evidence_matches(value, spec, definitions, depth=0):
    """Match a finite field shape from the enrolled policy without running service code."""
    if depth > 12:
        return False

    def match(item, shape):
        return evidence_matches(item, shape, definitions, depth + 1)

    if isinstance(spec, str):
        formats = {"id": ID, "uuid": UUID, "sha": SHA, "digest": DIGEST}
        if spec in formats:
            return isinstance(value, str) and re.fullmatch(formats[spec], value) is not None
        if spec == "count":
            return type(value) is int and 1 <= value <= 32
        return spec in definitions and match(value, definitions[spec])
    if not isinstance(spec, dict):
        return False
    if set(spec) == {"$enum"}:
        return isinstance(value, str) and value in spec["$enum"]
    if set(spec) == {"$items"}:
        return type(value) is list and 1 <= len(value) <= 32 and all(match(v, spec["$items"]) for v in value)
    if set(spec) == {"$oneOf"}:
        return sum(bool(match(value, option)) for option in spec["$oneOf"]) == 1
    return type(value) is dict and set(value) == set(spec) and all(match(value[k], v) for k, v in spec.items())


def check_evidence_fields(data):
    config = POLICY["evidence_fields"]
    definitions = config["definitions"]
    if data["outcome"] == "held":
        fields = config["held"].get(data["reason"], {})
        require(set(fields).isdisjoint(BASE_FIELDS | {"attempt", "observation"}), "Unadmitted held fields")
        extra = set(data) - BASE_FIELDS
        require(
            BASE_FIELDS <= set(data) and (not extra or extra == set(fields)) and
            all(evidence_matches(data[key], fields[key], definitions) for key in extra),
            "Unexpected held outcome fields",
        )
        return
    require(set(data) == BASE_FIELDS | {"attempt", "observation"}, "Unexpected terminal outcome fields")
    extra = config["attempt"]
    require(set(ATTEMPT_FIELDS).isdisjoint(extra), "Enrollment overlaps protected attempt fields")
    require(evidence_matches(data["attempt"], {**ATTEMPT_FIELDS, **extra}, definitions), "Invalid release attempt")
    observation = config["observations"][data["outcome"]][data["reason"]]
    require(evidence_matches(data["observation"], observation, definitions), "Invalid terminal observation")


def parse_receipt(raw):
    data = json.loads(raw, object_pairs_hook=publisher.unique_fields)
    require(
        json.dumps(data, separators=(",", ":"), sort_keys=True, ensure_ascii=True, allow_nan=False).encode()
        == raw
        and len(raw) <= 8192,
        "Expected canonical receipt",
    )
    require(
        type(data) is dict
        and BASE_FIELDS <= set(data)
        and data["schema_version"] == POLICY["schema"]
        and data["contract_version"] == "1.0"
        and data["repository_id"] == str(REPO_ID)
        and data["channel"] == POLICY["channel"]
        and isinstance(data.get("correlation_id"), str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", data["correlation_id"])
        and isinstance(data["release_id"], str)
        and re.fullmatch(ID, data["release_id"])
        and isinstance(data["tag"], str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}", data["tag"])
        and isinstance(data["outcome"], str)
        and data["outcome"] in {"held", "failed", "serving"}
        and isinstance(data["reason"], str)
        and data["reason"] in POLICY["reasons"][data["outcome"]]
        and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", data["reason"]),
        "Unsupported release outcome",
    )
    require(
        isinstance(data["delivery_id"], str) and re.fullmatch(UUID, data["delivery_id"])
        and isinstance(data["observed_at"], str)
        and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", data["observed_at"]),
        "Invalid delivery or UTC observation timestamp",
    )
    datetime.datetime.strptime(data["observed_at"], "%Y-%m-%dT%H:%M:%SZ")
    check_evidence_fields(data)
    keys(data["verification"], "run_id run_attempt artifact_id")
    require(all(isinstance(v, str) and re.fullmatch(ID, v) for v in data["verification"].values()), "Unexpected release witness pointer")
    require(data["verification"]["run_attempt"] == "1", "Expected original release event attempt")
    return data


def check_service_contract(raw):
    # Only the unprivileged intake invokes admitted source, with no inherited
    # process environment. The protected publisher checks its immutable output.
    validator = Path("service/scripts/validate_release_outcome.py")
    require(
        not validator.is_symlink() and sha(validator.read_bytes()) == POLICY["validator_sha256"],
        "Unadmitted service receipt validator",
    )
    subprocess.run(
        [sys.executable, "-I", str(validator)],
        input=raw,
        env={},
        cwd=Path.cwd(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )


def check_witness(env, receipt, get, download):
    verification = receipt["verification"]
    run_id, attempt = verification["run_id"], verification["run_attempt"]
    require(attempt == "1", "Expected original release event attempt")
    root = f"repos/{REPO}/"
    path = root + "actions/runs/" + run_id
    run = get(path)
    require(
        type(run["id"]) is int
        and str(run["id"]) == run_id
        and run["run_attempt"] == 1
        and run["event"] == "release"
        and run["status"] == "completed"
        and run["path"] == VERIFIER
        and same_repository(run["repository"])
        and same_repository(run["head_repository"]),
        "Unexpected release event workflow origin",
    )
    source = run["head_sha"]
    require(SHA.fullmatch(source), "Invalid release event revision")
    expected_blob = env.get("SERVICE_RELEASE_OUTCOME_VERIFIER_BLOB", "")
    require(
        SHA.fullmatch(expected_blob)
        and get(root + "contents/" + VERIFIER + "?ref=" + source)["sha"] == expected_blob,
        "Release event verifier does not match the admitted workflow",
    )
    jobs = get(path + "/attempts/1/jobs?per_page=100")
    matches = [j for j in jobs["jobs"] if j["name"] == POLICY["witness_job"]]
    require(len(jobs["jobs"]) == jobs["total_count"] and len(matches) == 1, "Missing unique witness job")
    job = matches[0]
    steps = [s for s in job["steps"] if s["name"] == POLICY["witness_upload_step"]]
    require(
        job["head_sha"] == source
        and job["run_id"] == run["id"]
        and job["conclusion"] == "success"
        and len(steps) == 1
        and steps[0]["conclusion"] == "success",
        "Publication witness was not retained",
    )
    raw = artifact_member(
        get,
        download,
        int(verification["artifact_id"]),
        f"{POLICY['witness_artifact']}-{run_id}-{attempt}",
        int(run_id),
        source,
        POLICY["witness_file"],
        4096,
    )
    w = json.loads(raw, object_pairs_hook=publisher.unique_fields)
    require(
        raw == (json.dumps(w, sort_keys=True, separators=(",", ":")) + "\n").encode(),
        "Unexpected witness encoding",
    )
    keys(
        w,
        "schema_version repository_id release_id correlation_id tag prerelease sender_id verify_run_id verify_run_attempt verdict release_body_sha256",
    )
    require(
        type(w["schema_version"]) is int
        and w["schema_version"] == 1
        and w["repository_id"] == str(REPO_ID)
        and w["release_id"] == receipt["release_id"]
        and w["correlation_id"] == receipt["correlation_id"]
        and w["tag"] == receipt["tag"]
        and w["verify_run_id"] == run_id
        and w["verify_run_attempt"] == attempt
        and type(w["prerelease"]) is bool
        and type(w["sender_id"]) is str
        and re.fullmatch(ID, w["sender_id"])
        and type(w["release_body_sha256"]) is str
        and HASH.fullmatch(w["release_body_sha256"]),
        "Publication witness identity differs from the outcome",
    )
    require(str(run["actor"]["id"]) == w["sender_id"], "Original release sender differs from GitHub")

    def job_result(*names):
        selected = [j for j in jobs["jobs"] if j["name"] in names]
        require(
            len(selected) == 1 and selected[0]["head_sha"] == source and selected[0]["run_id"] == run["id"],
            "Missing or ambiguous verification job",
        )
        return selected[0]["conclusion"]

    verifier_job = POLICY["verifier_job"]
    pair = (job_result(verifier_job, verifier_job + " / verify"), job_result(POLICY["service_job"]))
    verdict = w["verdict"]
    if verdict == POLICY["wrong_sender"]:
        valid = (
            w["sender_id"] != str(PUBLISHER_ID)
            and run["conclusion"] == "success"
            and pair == ("skipped", "skipped")
        )
    elif verdict == POLICY["prerelease_reason"]:
        valid = (
            w["sender_id"] == str(PUBLISHER_ID)
            and w["prerelease"]
            and run["conclusion"] == "success"
            and pair == ("skipped", "skipped")
        )
    elif verdict == POLICY["failed_verification"]:
        valid = (
            w["sender_id"] == str(PUBLISHER_ID)
            and not w["prerelease"]
            and (
                (run["conclusion"] == "failure" and pair in {("failure", "skipped"), ("success", "failure")})
                or (run["conclusion"] == "success" and pair == ("success", "success"))
            )
        )
    else:
        valid = (
            verdict == "verified"
            and w["sender_id"] == str(PUBLISHER_ID)
            and not w["prerelease"]
            and run["conclusion"] == "success"
            and pair == ("success", "success")
        )
    require(
        valid
        and (
            (
                verdict == "verified"
                and receipt["reason"]
                not in {POLICY["wrong_sender"], POLICY["prerelease_reason"], POLICY["failed_verification"]}
            )
            or (receipt["outcome"] == "held" and receipt["reason"] == verdict)
        ),
        "Outcome is incompatible with the original release verdict",
    )
    return w, source


def release_snapshot(env, receipt, get, download, binary):
    w, source = check_witness(env, receipt, get, download)
    endpoint = f"repos/{REPO}/releases/{receipt['release_id']}"
    current = get(endpoint)
    require(
        str(current["id"]) == w["release_id"]
        and current["immutable"] is True
        and current["draft"] is False
        and current["tag_name"] == w["tag"]
        and current["prerelease"] is w["prerelease"]
        and get(f"repos/{REPO}/commits/{w['tag']}")["sha"] == source,
        "Release no longer matches its immutable event",
    )
    assets = [(a["id"], a["name"], a["digest"]) for a in current["assets"]]
    require(
        len({a[0] for a in assets}) == len(assets) and len({a[1] for a in assets}) == len(assets),
        "Ambiguous release assets",
    )
    if w["verdict"] == "verified":
        require(
            current["author"]["id"] == PUBLISHER_ID
            and current["target_commitish"] == source
            and set(a[1] for a in assets) == release.ASSET_NAMES,
            "Unexpected stable release author or assets",
        )
        # The original verifier checked every file. The immutable API digest and
        # original SHA256SUMS inventory also cover large SBOMs without re-downloading them.
        files = {}
        by_name = {}
        for asset_id, name, expected in assets:
            require(
                type(asset_id) is int and asset_id > 0 and re.fullmatch(DIGEST, expected),
                "Invalid immutable asset",
            )
            by_name[name] = expected
            if name in {"release.json", "registry-proof.json", "SHA256SUMS"}:
                data = binary(f"repos/{REPO}/releases/assets/{asset_id}")
                require("sha256:" + sha(data) == expected, "Stable release asset digest mismatch")
                files[name] = data
        sums = "".join(
            f"{by_name[name][7:]}  {name}\n" for name in sorted(by_name) if name != "SHA256SUMS"
        ).encode()
        require(files["SHA256SUMS"] == sums, "Release checksum inventory mismatch")
        metadata = json.loads(files["release.json"], object_pairs_hook=publisher.unique_fields)
        release.validate_identity(metadata, REPO, w["tag"], source)
        proof = json.loads(files["registry-proof.json"], object_pairs_hook=publisher.unique_fields)
        require(
            proof["provenance_verified"] is True
            and all(proof[k] == metadata[k] for k in ("repository", "version", "commit", "image", "package")),
            "Unexpected registry proof",
        )
        if receipt["outcome"] in {"serving", "failed"}:
            attempt = receipt["attempt"]
            require(
                attempt["source_sha"] == source
                and attempt["image_source_sha"] == proof["image_source_commit"]
                and metadata["image"] == POLICY["image_repository"] + "@" + attempt["image_digest"]
                and metadata["package"] == POLICY["package_repository"] + "@" + attempt["package_digest"],
                "Attempt differs from the immutable service release evidence",
            )
    body = current["body"]
    require(body is None or type(body) is str, "Invalid release notes")
    return (
        endpoint,
        body or "",
        w["release_body_sha256"],
        (
            current["id"],
            current["tag_name"],
            source,
            current["author"]["id"],
            current["prerelease"],
            tuple(sorted(assets)),
        ),
    )


def plan_note(receipt, raw, body, original_hash):
    digest = sha(raw)
    suffix = (
        "\n\n"
        + POLICY["label"]
        + ": "
        + receipt["outcome"]
        + " ("
        + receipt["reason"]
        + ").\n"
        + "<!-- "
        + POLICY["marker"]
        + " sha256:"
        + digest
        + " -->"
    )
    prefix = "<!-- " + POLICY["marker"].rsplit(".", 1)[0] + "."
    if body.endswith(suffix):
        original = body[: -len(suffix)]
        require(
            prefix not in original and sha(original.encode()) == original_hash,
            "Release notes changed before replay",
        )
        return None
    require(prefix not in body and sha(body.encode()) == original_hash, "Release notes changed since publication")
    return body + suffix


def read_binary(path):
    return bounded_download(path, 65536, asset=True)


def checked_input(stage, env, get, download, binary):
    raw = origin(env, get)
    receipt = parse_receipt(raw)
    if stage == "intake":
        check_service_contract(raw)
    else:
        run = env["GITHUB_RUN_ID"]
        archive = artifact_member(
            get,
            download,
            int(env["SERVICE_RELEASE_INTAKE_ARTIFACT_ID"]),
            f"{POLICY['input_artifact']}-{run}-1",
            int(run),
            env["GITHUB_SHA"],
            POLICY["member"],
            8192,
        )
        require(archive == raw, "Retained receipt differs from original dispatch")
    endpoint, body, original, identity = release_snapshot(env, receipt, get, download, binary)
    note = plan_note(receipt, raw, body, original)
    return raw, receipt, endpoint, note, identity


def patch_note(env, get, download, binary, credentials, patch):
    require(
        env.get("SERVICE_RELEASE_OUTCOME_SOLE_EDITOR") == "true"
        and env.get("RELEASE_APP_ID") == str(PUBLISHER_APP)
        and env.get("RELEASE_APP_BOT_ID") == str(PUBLISHER_ID)
        and env.get("RELEASE_INSTALLATION_ID") == str(PUBLISHER_INSTALLATION),
        "The service publisher's sole-editor window is closed",
    )
    raw, receipt, endpoint, note, identity = checked_input("record", env, get, download, binary)
    if note is None:
        return

    def state():
        other, body, original, current = release_snapshot(env, receipt, get, download, binary)
        require(other == endpoint and current == identity, "Release identity or inventory changed")
        return plan_note(receipt, raw, body, original)

    with credentials() as token:
        before = state()
        if before is None:
            return
        require(before == note, "Original release notes changed")
        try:
            patch("PATCH", "/" + endpoint, token, {"body": note})
        except (OSError, ValueError, http.client.HTTPException):
            # The server may have accepted the write. A read can reconcile it.
            pass
        require(state() is None, "Outcome PATCH could not be reconciled; hold the original request")


def main(argv):
    require(len(argv) == 1 and argv[0] in {"intake", "verify", "record"}, "Unknown service outcome operation")
    enroll(os.environ)
    stage = argv[0]
    if stage != "intake":
        require(
            os.environ.get("RELEASE_PUBLISHER_ROLE_ARN") == POLICY["role"]
            and os.environ.get("RELEASE_PUBLISHER_REGION") == POLICY["region"],
            "The signer role or region differs from the enrolled policy",
        )
    if stage == "record":
        patch_note(
            os.environ, release.api, bounded_download, read_binary, publisher.installation_token, publisher.github
        )
        return
    raw, _, _, note, _ = checked_input(stage, os.environ, release.api, bounded_download, read_binary)
    if stage == "intake":
        (Path(os.environ["RUNNER_TEMP"]) / POLICY["member"]).write_bytes(raw)
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print("artifact-name=" + POLICY["input_artifact"] + "-" + os.environ["GITHUB_RUN_ID"] + "-1", file=f)
            print("member=" + POLICY["member"], file=f)
    else:
        require(os.environ.get("SERVICE_RELEASE_OUTCOME_SOLE_EDITOR") == "true", "Sole-editor window is closed")
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            print("needs-write=" + ("false" if note is None else "true"), file=f)


if __name__ == "__main__":
    main(sys.argv[1:])
