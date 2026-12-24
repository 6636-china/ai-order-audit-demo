"""GB10 constrained decoding. The full local audit.v7 validator remains authoritative."""

import json
from copy import deepcopy
from pathlib import Path


def response_format(start_count, end_count):
    contract = Path(__file__).resolve().parents[1] / "contracts" / "output.schema.json"
    schema = json.loads(contract.read_text(encoding="utf-8"))

    # XGrammar cannot compile uniqueItems and the contract's text patterns.
    # Keep those checks in screening.validate, never modify the saved contract.
    def project(node):
        if isinstance(node, dict):
            for key in ("uniqueItems", "pattern", "$schema"):
                node.pop(key, None)
            for child in node.values():
                project(child)
        elif isinstance(node, list):
            for child in node:
                project(child)

    project(schema)
    props = schema["properties"]
    observations = props["photo_observations"]
    item = observations.pop("items")
    manifest = []
    for stage, count in (("开始", start_count), ("结束", end_count)):
        for number in range(1, count + 1):
            entry = deepcopy(item)
            entry["properties"]["stage"] = {"enum": [stage]}
            entry["properties"]["photo_id"] = {"enum": [f"{stage}第{number}张"]}
            manifest.append(entry)
    observations.update(prefixItems=manifest, maxItems=len(manifest))

    # Encode the same recommendation/reference dependency as screening.validate.
    action = props["review_summary"]
    empty = deepcopy(action)
    empty["properties"]["recommendation"] = {"type": "string", "enum": [""]}
    empty["properties"]["recommendation_reference"] = {"type": "null"}
    fields = action["properties"]
    fields["recommendation"]["minLength"] = 1
    fields["recommendation_reference"] = next(
        choice for choice in fields["recommendation_reference"]["anyOf"] if choice["type"] == "object"
    )
    props["review_summary"] = {"anyOf": [empty, action]}
    return {"type": "json_schema", "json_schema": {"name": "audit_v7", "strict": True, "schema": schema}}
