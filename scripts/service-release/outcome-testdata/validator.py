"""Validate the example service's admitted evidence in read-only intake."""
import json
import sys

receipt = json.load(sys.stdin)
if receipt["schema_version"] != "service_event.v1":
    raise ValueError("unsupported service schema")
if receipt["outcome"] in {"failed", "serving"} and receipt["observation"]["state"] != receipt["reason"]:
    raise ValueError("observation disagrees with result")
