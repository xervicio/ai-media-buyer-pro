"""Minimal JSON-Schema subset validator (no third-party dependency).

Supports: type, enum, required, properties, additionalProperties(false),
pattern, minLength, maxLength, minimum, maximum, exclusiveMinimum, items.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float),
}


def _is_type(value, t):
    if t in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES[t])


def validate(instance, schema, path="$") -> list[str]:
    errs: list[str] = []
    t = schema.get("type")
    if t and not _is_type(instance, t):
        return [f"{path}: expected {t}"]
    if "enum" in schema and instance not in schema["enum"]:
        errs.append(f"{path}: must be one of {schema['enum']}")
    if isinstance(instance, str):
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errs.append(f"{path}: does not match required format")
        if len(instance) < schema.get("minLength", 0):
            errs.append(f"{path}: too short")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errs.append(f"{path}: too long")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errs.append(f"{path}: must be >= {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errs.append(f"{path}: must be <= {schema['maximum']}")
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            errs.append(f"{path}: must be > {schema['exclusiveMinimum']}")
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        for req in schema.get("required", []):
            if req not in instance:
                errs.append(f"{path}.{req}: required")
        if schema.get("additionalProperties") is False:
            for k in instance:
                if k not in props:
                    errs.append(f"{path}.{k}: unknown field")
        for k, sub in props.items():
            if k in instance:
                errs.extend(validate(instance[k], sub, f"{path}.{k}"))
    if isinstance(instance, list) and "items" in schema:
        for i, item in enumerate(instance):
            errs.extend(validate(item, schema["items"], f"{path}[{i}]"))
    return errs


def plugin_root() -> Path:
    return Path(__file__).resolve().parents[3]


def load_json(rel: str):
    return json.loads((plugin_root() / rel).read_text())


def validate_account_config(cfg: dict) -> list[str]:
    errs = validate(cfg, load_json("config/account.schema.json"))
    if not errs:
        bl = cfg["budget_limits"]
        if bl["max_daily_budget_per_entity"] > bl["max_total_daily_budget"]:
            errs.append("$.budget_limits: per-entity max cannot exceed total max")
        if "drive.google.com" in json.dumps(cfg):
            errs.append("$: store Drive folder IDs only, never URLs")
    return errs


def load_rules(override: dict | None = None) -> dict:
    rules = load_json("config/default-rules.json")
    if override:
        rules = _deep_merge(rules, override)
    return rules


def _deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out
