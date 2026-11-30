import sys,json
assert json.load(sys.stdin)["schema_version"] == "service_event.v1"
