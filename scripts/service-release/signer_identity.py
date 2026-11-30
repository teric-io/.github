"""Probe only the fixed release signer STS identity. Never load an App credential."""

import base64
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import outcome as service

POLICY = {
    "Version": "2012-10-17",
    "Statement": [
        {"Effect": "Allow", "Action": "sts:GetCallerIdentity", "Resource": "*"},
        {"Effect": "Deny", "NotAction": "sts:GetCallerIdentity", "Resource": "*"},
    ],
}
NS = {"s": "https://sts.amazonaws.com/doc/2011-06-15/"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(req):
    client = urllib.request.build_opener(NoRedirect)
    try:
        with client.open(req, timeout=15) as reply:
            data = reply.read(65537)
            service.require(len(data) <= 65536, "Probe response exceeded its bound")
            return reply.status, data
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(4096)


def expected_caller(env, event, unrelated):
    service.require(
        env.get("SERVICE_RELEASE_PROBE_ENABLED") == "true"
        and env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        and env["GITHUB_REPOSITORY"] == service.REPO
        and env["GITHUB_REPOSITORY_ID"] == str(service.REPO_ID)
        and env["GITHUB_REPOSITORY_OWNER_ID"] == str(service.OWNER_ID)
        and env["GITHUB_REF"] == "refs/heads/main"
        and env["GITHUB_REF_PROTECTED"] == "true"
        and env["GITHUB_WORKFLOW_REF"]
        == service.REPO + "/.github/workflows/" + service.POLICY["probe"] + "@refs/heads/main"
        and env["SHARED_REPOSITORY"] == "teric-io/.github"
        and service.SHA.fullmatch(env["SHARED_REVISION"])
        and env["GITHUB_RUN_ATTEMPT"] == "1"
        and re.fullmatch(service.ID, env["GITHUB_RUN_ID"])
        and service.same_repository(event["repository"])
        and event["repository"]["owner"]["id"] == service.OWNER_ID
        and event["ref"] in {"main", "refs/heads/main"}
        and event.get("inputs") in (None, {})
        and event["sender"]["login"] == env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"]
        and str(event["sender"]["id"]) == env["GITHUB_ACTOR_ID"],
        "Unexpected probe invocation",
    )
    if service.is_trigger(event["sender"]):
        return "unrelated-workflow" if unrelated else "publisher"
    service.require(
        not unrelated
        and re.fullmatch(service.ID, env["SERVICE_RELEASE_DENIED_ACTOR_ID"])
        and env["SERVICE_RELEASE_DENIED_ACTOR_ID"] != str(service.TRIGGER_ID)
        and env["GITHUB_ACTOR_ID"] == env["SERVICE_RELEASE_DENIED_ACTOR_ID"],
        "Unadmitted probe principal",
    )
    return "coding-identity"


def identity(credentials):
    # Pass only the temporary, identity-only session to the AWS CLI.
    env = {
        "PATH": os.environ["PATH"],
        "AWS_ACCESS_KEY_ID": credentials["AccessKeyId"],
        "AWS_SECRET_ACCESS_KEY": credentials["SecretAccessKey"],
        "AWS_SESSION_TOKEN": credentials["SessionToken"],
        "AWS_DEFAULT_REGION": service.POLICY["region"],
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    result = subprocess.run(
        ["aws", "sts", "get-caller-identity", "--output", "json", "--no-cli-pager"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=15,
    )
    return json.loads(result.stdout)


def check_claims(env, token, case):
    # AWS verifies the token signature. Inspect its claims here to identify the
    # exact control and avoid misreporting denial caused by a different claim.
    parts = token.split(".")
    service.require(len(parts) == 3, "Invalid GitHub OIDC token")
    claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    wanted = {
        "iss": "https://token.actions.githubusercontent.com",
        "aud": "sts.amazonaws.com",
        "sub": service.POLICY["subject"],
        "repository_id": str(service.REPO_ID),
        "repository_owner_id": str(service.OWNER_ID),
        "environment": "service-release-cut",
        "ref": "refs/heads/main",
        "actor_id": env["GITHUB_ACTOR_ID"],
        "workflow_ref": env["GITHUB_WORKFLOW_REF"],
        "run_id": env["GITHUB_RUN_ID"],
        "run_attempt": "1",
    }
    service.require(all(claims.get(k) == v for k, v in wanted.items()), "Unexpected OIDC probe claims")
    ref = claims.get("job_workflow_ref")
    if case == "unrelated-workflow":
        service.require(
            ref is None or ref == env["GITHUB_WORKFLOW_REF"], "Unrelated job unexpectedly uses the signer"
        )
    else:
        service.require(
            ref == service.SHARED + "@" + env["SHARED_REVISION"], "Expected the admitted shared signer workflow"
        )


def probe(env, event, fetch=request, read_identity=identity, unrelated=False):
    case = expected_caller(env, event, unrelated)
    url = urllib.parse.urlsplit(env["ACTIONS_ID_TOKEN_REQUEST_URL"])
    service.require(
        url.scheme == "https"
        and url.hostname
        and url.hostname.endswith(".actions.githubusercontent.com")
        and not url.username
        and not url.password
        and url.port in (443, None),
        "Unexpected OIDC token service",
    )
    query = urllib.parse.parse_qsl(url.query, keep_blank_values=True)
    service.require(all(key != "audience" for key, _ in query), "Unexpected OIDC audience")
    target = url._replace(query=urllib.parse.urlencode(query + [("audience", "sts.amazonaws.com")])).geturl()
    status, body = fetch(
        urllib.request.Request(
            target, headers={"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
        )
    )
    service.require(status == 200, "GitHub did not issue a probe token")
    web = json.loads(body)["value"]
    check_claims(env, web, case)
    role = service.POLICY["role"]
    service.require(
        re.fullmatch(r"arn:aws:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_-]+", role)
        and re.fullmatch(r"[a-z]{2}-[a-z]+-[0-9]", service.POLICY["region"]),
        "Invalid signer registration",
    )
    account = role.split(":")[4]
    sts = "https://sts." + service.POLICY["region"] + ".amazonaws.com/"
    session = "release-identity-" + env["GITHUB_RUN_ID"]
    params = {
        "Action": "AssumeRoleWithWebIdentity",
        "Version": "2011-06-15",
        "RoleArn": role,
        "RoleSessionName": session,
        "DurationSeconds": "900",
        "Policy": json.dumps(POLICY, separators=(",", ":")),
        "WebIdentityToken": web,
    }
    status, body = fetch(urllib.request.Request(sts, data=urllib.parse.urlencode(params).encode()))
    response = ET.fromstring(body)
    if case != "publisher":
        service.require(
            status == 403 and response.findtext(".//s:Error/s:Code", namespaces=NS) == "AccessDenied",
            "The named denial principal did not receive an explicit STS AccessDenied",
        )
        return case + " received STS AccessDenied."
    service.require(status == 200, "STS did not admit the release trigger")
    fields = {
        name: response.findtext(".//s:Credentials/s:" + name, namespaces=NS)
        for name in ("AccessKeyId", "SecretAccessKey", "SessionToken")
    }
    service.require(all(fields.values()), "Missing identity-only STS session")
    result = read_identity(fields)
    service.require(
        result["Account"] == account
        and result["Arn"] == f"arn:aws:sts::{account}:assumed-role/{role.split('/')[-1]}/{session}",
        "Unexpected STS identity",
    )
    return "Verified the release signer role and account with STS GetCallerIdentity."


if __name__ == "__main__":
    service.enroll(os.environ)
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    service.require(sys.argv[1:] in ([], ["unrelated-workflow"]), "Unknown identity probe")
    print(probe(os.environ, event, unrelated=sys.argv[1:] == ["unrelated-workflow"]))
