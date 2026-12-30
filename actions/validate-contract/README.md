# Validate an infrastructure contract

Use this composite action in a dedicated job on a fresh GitHub-hosted Ubuntu runner. Give the job only `contents: read`. Use the reviewed full 40-character commit of this repository. Do not check out the caller, use a mutable ref, pass inputs or inherit credentials. Keep existing project checks.

Use a trusted default-branch workflow with `pull_request_target` to check the pull request head commit. Never check out, build or execute pull request code in this job. For pushes to the default branch the action reads the event SHA. Other event types fail. It uses the automatic repository token for the GitHub Git API. It checks the root tree and reads only the regular `infra.contracts.yaml` blob. It rejects incomplete responses, links, missing files, other repository identities, legacy contracts and invalid declarations. During the INFRA-040 migration a valid partial version 1.1 contract passes with a fixed warning. A recorded exception needs a rule, reason and approver. It may name a workload. Plan and expiry are optional. An explicitly set expiry that has passed, malformed entries, invalid contracts and secret values still fail. Complete contracts pass silently in the validator. The inventory still requires complete coverage and independent evidence. It prints no contract content. The caller workflow and its pin still need review.

## Test locally

Use Go 1.22 or later and Python 3.10 or later. From this directory, run the following commands on Linux.

```sh
sha256sum --check --strict SHA256SUMS
export INVENTORY_CONTRACT_SCHEMA="$PWD/infra.contracts.schema.json"
GOWORK=off CGO_ENABLED=0 go test -mod=readonly ./...
export CONTRACT_VALIDATOR="$(mktemp -d)/validate"
GOWORK=off CGO_ENABLED=0 go build -mod=readonly -trimpath -buildvcs=false -o "$CONTRACT_VALIDATOR" ./tools/validate-contract
python3 -I -B -m unittest discover -s . -v
```

For diagnostics, run the binary with the bundled schema path, the full repository name and the local root contract path, in that order. A pass establishes format and internal consistency. Owners must separately verify real dependencies, reverse mappings and safeguards.

## Update the distribution

Use only reviewed upstream commits. The release manifest in `sources.json` maps source objects to their destination paths. Export each file with `git show COMMIT:PATH` from a trusted checkout. Compare the exported bytes with the listed upstream objects. Keep the upstream module name for the internal Go import and include only the required modules and their checksums. Do not include any inventory data, caller files or access material.

Regenerate the checksums from this directory and review every changed file.

```sh
sha256sum sources.json infra.contracts.schema.json internal/contractspec/spec.go internal/contractspec/spec_test.go tools/validate-contract/main.go go.mod go.sum check.py > SHA256SUMS
```

The reviewed action commit is the trust anchor. Checksums detect release drift. Repeat the tests before updating consumer pins. To roll back, restore the last verified action commit by reviewed change.
