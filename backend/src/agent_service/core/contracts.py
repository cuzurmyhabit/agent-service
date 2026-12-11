"""Access to the machine contracts in backend/contracts (read-only)."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from agent_service.core.config import BACKEND_ROOT

CONTRACTS_DIR = BACKEND_ROOT / "contracts"


@lru_cache(maxsize=1)
def domain_schema() -> dict[str, Any]:
    return json.loads((CONTRACTS_DIR / "domain.schema.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def validator_for(defname: str) -> Draft202012Validator:
    root = domain_schema()
    schema = {"$schema": root.get("$schema"), "$defs": root["$defs"], "$ref": f"#/$defs/{defname}"}
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate(defname: str, instance: Any) -> list[str]:
    """Return a list of human readable errors (empty when valid)."""
    v = validator_for(defname)
    return [f"{'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message}" for e in v.iter_errors(instance)]


def json_schema_for(defname: str) -> dict[str, Any]:
    """Self-contained JSON schema for a definition (used as Ollama `format`)."""
    root = domain_schema()
    seen: dict[str, Any] = {}

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node and node["$ref"].startswith("#/$defs/"):
                name = node["$ref"].rsplit("/", 1)[1]
                return resolve(root["$defs"][name])
            return {k: resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    del seen
    return resolve(root["$defs"][defname])
