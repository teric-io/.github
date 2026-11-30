# Service release workflows

These reusable workflows run on GitHub.com. Pin the workflow reference to a reviewed full commit SHA. Each workflow retrieves its implementation from the commit that defines the called job. Calls use the service repository as their release boundary.

## Package rendered manifests

```yaml
jobs:
  package:
    permissions:
      contents: read
    uses: teric-io/.github/.github/workflows/service-release-package.yml@<reviewed-commit-sha>
    with:
      manifest-directory: deploy/rendered
```

Commit the final YAML in a flat directory in the service repository. Validate its objects and references in service CI. The workflow reads those files at the caller revision and uploads one Actions artifact containing `oci-layout.tar`. It exposes `artifact-id`, `artifact-name`, and `package-digest`. The digest identifies the exact OCI image manifest. Its `artifactType` is `application/vnd.teric.kubernetes.manifests.v1`, the Teric package format for rendered Kubernetes YAML. The config is the OCI empty JSON object and the single `application/vnd.oci.image.layer.v1.tar+gzip` layer contains the YAML files. Rebuilding a package made before the artifact type was added produces a new manifest digest. Verify and promote the digest returned by the current build. [OCI image manifest specification](https://github.com/opencontainers/image-spec/blob/v1.1.1/manifest.md#image-manifest-property-descriptions) · [Argo CD OCI artifact format](https://argo-cd.readthedocs.io/en/stable/user-guide/oci/#usage-guidelines)

A registry publisher can download that artifact by ID in the same run. With an already authorized destination and identity, copy the layout and compare the remote manifest digest to the package output.

```bash
oras cp --from-oci-layout oci-layout.tar:release "$REGISTRY_REPOSITORY:$VERSION"
test "$(oras resolve "$REGISTRY_REPOSITORY:$VERSION")" = "$PACKAGE_DIGEST"
```

## Cut a draft

Call `service-release-cut.yml` from a manual dispatch on protected `main`. Place it after the service has verified the image and package in its registry and run its release preview. The called workflow uses the caller environment `service-release-cut`. Restrict that environment to protected `main` and approved release operators. Configure the repository-scoped GitHub App installation there with variable `RELEASE_APP_ID` and environment secret `RELEASE_APP_PRIVATE_KEY`. Grant that installation Contents write on the service repository. Restrict who can modify release workflows and environment settings. In that environment set `RELEASE_CUT_WORKFLOW_REF` to the approved caller (for example `owner/repo/.github/workflows/cut.yml@refs/heads/main`). Set `RELEASE_IMAGE_REPOSITORY` and `RELEASE_PACKAGE_REPOSITORY` to the full approved registry repository names, without tags or digests. The caller grants its ambient token Actions read and Contents read. Pass only the named environment secret from the caller's reusable-workflow job:

```yaml
jobs:
  cut:
    needs: [package, verify-publication]
    uses: teric-io/.github/.github/workflows/service-release-cut.yml@<reviewed-commit-sha>
    permissions:
      contents: read
      actions: read
    secrets:
      RELEASE_APP_PRIVATE_KEY: ${{ secrets.RELEASE_APP_PRIVATE_KEY }}
    with:
      version: ${{ inputs.version }}
      package-artifact-id: ${{ needs.package.outputs.artifact-id }}
      evidence-artifact-id: ${{ needs.verify-publication.outputs.artifact-id }}
      package-reference: ${{ needs.verify-publication.outputs.package-reference }}
      image-reference: ${{ needs.verify-publication.outputs.image-reference }}
```

Keep that key solely in the protected environment. The called job selects the environment. GitHub requires the caller to pass the name even when only the environment contains its value. [GitHub reusable workflow secret rules](https://docs.github.com/en/actions/how-tos/reuse-automations/reuse-workflows#using-inputs-and-secrets-in-a-reusable-workflow)

| Input | Contents |
| --- | --- |
| `version` | Stable `vMAJOR.MINOR.PATCH` version |
| `image-reference`, `package-reference` | Registry paths with full `@sha256:` digests |
| `package-artifact-id` | The package workflow's `artifact-id` from the same run |
| `evidence-artifact-id` | ID of the protected verification job's artifact named `service-release-proof-<run-id>` |

The service-owned verification job reads each manifest back from the authorized registry by digest. Save the exact returned bytes (including the absence of a trailing newline) as `image-oci.json` and `package-oci.json`. Verify the build provenance for those references using the service's approved verifier. After that succeeds, generate `registry-proof.json` from the observed results. Include these fields:

- `repository`, `version`, `commit`, `image` and `package` identify the caller, release version, source commit and verified registry references.
- `workflow`, `run_id`, `run_attempt`, and `package_artifact_id` are the GitHub workflow ref, run ID, attempt, and immutable package artifact ID, all strings.
- `provenance_verified` is Boolean true and `provenance_ref` identifies the immutable evidence the verifier accepted.

In the same artifact, include `release-manifest.json` and an SPDX or CycloneDX `sbom.json`. In the manifest, list each contract the service provides in `provides` with its `contract` name and `serves` version or range. List dependencies in `requires` with their `contract` name and `range`. Use an empty array for either list when appropriate. A stateless service uses `"schema": {}`. A service with a schema supplies its revision in `schema.head` and the earliest compatible stable release in `schema.oldest_binary` (for example, `v1.4.0`). Both draft preparation and published-candidate verification check these field types.

Create the proof artifact only in the reviewed publisher/verifier job. Use its upload action's returned ID directly as the cut input. Do not accept operator-supplied receipt bytes. The reusable workflow checks the run, source, evidence and package blobs before obtaining the App token. Each adopter must demonstrate the protected caller, least-privilege App installation, registry readback and provenance verifier with its owners.

The cut creates a draft pinned to the dispatch commit. It attaches the service contract, SBOM, stable registry proof, `release.json` with the source and digest references, and `SHA256SUMS`. Successful completion returns `release-id`. A retry can finish a partial draft at the same version and commit with the same bytes. Investigate any asset conflict. Publish only a complete, reviewed draft using the separately authorized release App.

## Publish a delegated release

Use `service-release-publish.yml` for a service that has admitted an independent release trigger. Call it from the protected package workflow after verification, with the five inputs listed under “Cut a draft”. Grant the job `contents: read`, `actions: read`, `pull-requests: read`, and `id-token: write`. The signer uses PR read access to check candidate classification. Pin the shared workflow to a reviewed commit. Each delegated release adds one Ubuntu job capped at ten minutes.

The original dispatch must set `publish_to_ecr`, `release_version` and a `release_request` JSON string. Its fields are `instruction_ts`, `version`, `source`, `image_source`, `image` and `package`. The trusted trigger independently verifies the human instruction and the reviewed candidate before dispatch. The service verifier includes the same request, its verified `image_source_commit` and the numeric trigger actor ID as a string in `release_trigger_actor_id` in the same-run registry proof. The publisher validates the original event, actor, workflow, version, source and digests before requesting signer access.

The credential owner sets the following values in the service's protected `service-release-cut` environment, in addition to the cut workflow and registry repository variables.

| Variables | Owner action |
| --- | --- |
| `RELEASE_TRIGGER_ACTOR_ID`, `RELEASE_TRIGGER_LOGIN` | Identify the dedicated workflow trigger App's bot account. |
| `RELEASE_APP_ID`, `RELEASE_INSTALLATION_ID`, `RELEASE_APP_BOT_ID` | Identify the separate publisher App, its service-only installation and bot account. |
| `RELEASE_PUBLISHER_ROLE_ARN`, `RELEASE_PUBLISHER_REGION`, `RELEASE_PUBLISHER_SECRET_ARN` | Select the private AWS signing path. Store the App's PEM as the secret string. |
| `RELEASE_HANDOFF_ENABLED` | Set to `true` only after verifying the previous writer has stopped and its pending updates are reconciled. Clear it to stop further publications. |

The platform owner must bind the signing role's GitHub OIDC trust to the exact shared `job_workflow_ref` including its commit SHA, service repository and owner IDs, trigger actor ID, protected main ref, cut environment, subject and STS audience. The role needs only `secretsmanager:GetSecretValue` on that single secret when using the AWS-managed encryption key. Test denial for the coding identity and an unrelated workflow before provisioning the private key. Requalify the trust binding when changing the shared workflow pin. [AWS GitHub OIDC condition keys](https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html)

The publisher requests a short-lived installation token for the one service, checks its permissions, uploads the validated assets, and publishes the matching draft. It then verifies the immutable release, asset digests and tag commit, and revokes the token. An uncertain publication response triggers a readback. Reconcile an uncertain dispatch or publication by release ID, tag, source and asset digests before authorizing another request. The credential owner can independently suspend the publisher installation or revoke access to the signing role.

## Verify a published candidate

Call `service-release-candidate.yml` from `on: { release: { types: [published] } }`. Set the service repository variable `RELEASE_APP_BOT_ID` to the numeric user ID of the release App's bot account. This differs from the App ID. The workflow reads the event and immutable release from GitHub. It checks the publisher, original stable publication, version tag, ancestry on `main`, and the exact release asset set, and each asset digest against the release checksum inventory.

On success it returns `release-id`, `version`, `source-sha`, `image-reference`, and `package-reference`. A failed check stops the job. The caller can record a held-release reason on failure. Before writing desired state, its authorized promotion operation must still evaluate live dependency compatibility, schema rollback compatibility, the allowed resources, and build and registry provenance; verify the current channel generation; and bind its decision to these exact digests. Only the service's admitted writer can update that record. Verification and packaging run with read-only repository access.

## Assign an immutable build candidate

An adopting service calls the read-only `.github/actions/service-release-version` action before it compiles release evidence. The first line of the PR description, or the PR title, supplies the Angular header. Preserve its change type and breaking status in the protected squash commit. A breaking footer starts on its own line with `BREAKING CHANGE: ` followed by a description. A scope is optional.

| Reviewed PR description | Next stable version after v1.9.10 |
| --- | --- |
| `feat(api)!: remove the legacy request` or a breaking footer | v2.0.0 |
| `feat(api): add batch requests` | v1.10.0 |
| `fix(api): reject an empty input` | v1.9.11 |

The largest change across all unreleased squash merges determines the version. Maintenance types such as `perf`, `docs`, `ci`, and `test` count as patches. A malformed description or a classification that differs from the protected commit stops the build. Before the first stable tag the service supplies its initial release version. Each new Actions run gets its own `vMAJOR.MINOR.PATCH-rc.PR.RUN_ID` tag.

Call `service-release-tag.yml` with the same initial version, the computed stable version, the protected CI workflow filename and both verified artifact IDs and digest references. Pin both shared entry points to the same reviewed revision. Pass the approved package caller to the version action as `trusted-workflow` and set that same value in `RELEASE_CUT_WORKFLOW_REF` for tagging. The request workflow calls the protected publisher at the same revision with the fixed operation `candidate-tag`. It has no executable signing step. Only the publisher runs in `service-release-cut` and assumes the AWS role. Keep its OIDC trust bound to the publisher workflow SHA, authorized trigger actor and service. The candidate request workflow needs no trust entry.

In the cut environment, set `RELEASE_INITIAL_VERSION` (FC uses `v1.0.0`) and `RELEASE_CHECK_WORKFLOW` (FC uses `ci.yml`). The signer checks both against the request. The credential owner enables the candidate operation with `RELEASE_CANDIDATE_TAG_ENABLED=true` after verifying the workflow pin and immutable tag protections. The trigger must dispatch the protected evidence build with its registered identity. Stable publication retains its separate release request and handoff checks.

The signer derives the tag from the reviewed merge and run. It verifies both artifacts, their digests, and the protected CI result. It writes an annotated Git tag and reads back its commit and exact annotation. The receipt contains two outputs, `candidate-tag` and `tag-object` (the annotated object's Git SHA). An identical retry can recover the receipt after main advances. A conflicting record stops.

## Use the candidate package for a stable release

In the service's protected package workflow, use `service-release-candidate-package` for the stable request. Give that job `contents: read` and `actions: read`. The trusted trigger App must be the original actor for both runs. The caller supplies the requested RC tag, the separately approved stable version, and the admitted candidate signer's commit from its reviewed configuration.

```yaml
- id: candidate
  uses: teric-io/.github/.github/actions/service-release-candidate-package@<reviewed-action-sha>
  with:
    candidate-tag: ${{ inputs.release_candidate }}
    version: ${{ inputs.release_version }}
    signer-revision: <admitted-candidate-signer-sha>
```

The action reads the annotated tag and its successful signing run, downloads the recorded package artifact by ID and checks the GitHub archive digest. It stages the original `oci-layout.tar` in runner temporary storage. Use the `archive`, `image-reference`, `package-reference` and `tag-object` outputs to verify the service's approved request and the actual OCI contents. Pass the verified archive through the stable workflow's normal evidence and signing steps. A missing or expired package holds the release. Service onboarding still requires the candidate tag protections and the independent release-intent and promotion checks.

## Record a release outcome

A private service caller can dispatch its canonical receipt and digest on protected main. A read-only intake checks the original actor, repository, run and attempt. It applies the service's enrolled input contract, then retains exactly one bounded receipt. The protected issuer checks the original event inputs and exact intake artifact. It reads the unexpired event witness from the original publication attempt and matches its correlation ID to the receipt. It also verifies the witness workflow, release assets and note preimage. Only a fixed outcome and registered reason can appear in the note.

The service owns its private registration in `scripts/release-outcome-policy.json` and its receipt validator in `scripts/validate_release_outcome.py`. The credential owner admits the SHA-256 of the policy in `SERVICE_RELEASE_OUTCOME_POLICY_SHA256`. The policy pins the private validator bytes and records the approved identities, workflows and release resource names. The caller and publication verifier Git blobs are admitted in `SERVICE_RELEASE_OUTCOME_CALLER_BLOB` and `SERVICE_RELEASE_OUTCOME_VERIFIER_BLOB`. The policy also declares closed `evidence_fields`. Each failed or serving receipt must provide both an exact source/image/package attempt and an observation with the registered fields for that reason. A held receipt has no attempt or observation. It may carry only the complete optional evidence registered for its reason. An object shape requires every named field and rejects other names. Built-in field types are `id`, `uuid`, `sha`, `digest` and `count` (1–32). Definitions can be reused by name. `$enum` accepts an exact string, `$items` describes a bounded nonempty array, and `$oneOf` requires exactly one matching shape. See the synthetic service policy in `outcome-testdata`. Repository dispatch inputs cannot select these values. The protected issuer reads only the policy data; the service validator runs only in the read-only intake.

`SERVICE_RELEASE_OUTCOME_RECORD_ENABLED` controls intake. `SERVICE_RELEASE_OUTCOME_SOLE_EDITOR` admits a write only during the window when the publisher is the sole release-notes editor. GitHub permits editing immutable release notes but does not document conditional writes for that endpoint. The issuer preserves the prior body and appends one bounded result and digest. Changed notes or a different marker block the write. A matching marker returns a read-only success. A lost response requires readback; a missing marker holds the original request.

An input-free `identity-only` probe uses a short STS session limited to `GetCallerIdentity`. The admitted trigger must receive the exact role/account. A named coding identity must receive an explicit STS denial when calling the trusted workflow. A separate direct job repeats the attempt with the admitted trigger and an unrelated workflow identity. Unexpected STS success on either negative case stops the probe before using any credentials. `SERVICE_RELEASE_SIGNER_PROBE_ENABLED` and `SERVICE_RELEASE_SIGNER_PROBE_DENIED_ACTOR_ID` control this owner-run exercise. The probe never obtains a publication key.
