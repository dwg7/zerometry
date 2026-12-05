#!/usr/bin/env python3
"""JSON Schema の一部だけを確かめる（標準ライブラリ）。

扱う語：type、properties、additionalProperties、patternProperties、required、
items、minItems、maxItems、enum、const、oneOf、anyOf、$ref（文書内）、
minimum、exclusiveMinimum、exclusiveMaximum。ほかの語があれば、確かめていないとして返す。
"""
import re

KNOWN = {"type", "properties", "additionalProperties", "patternProperties", "required", "items",
         "minItems", "maxItems", "enum", "const", "oneOf", "anyOf", "$ref", "minimum",
         "exclusiveMinimum", "exclusiveMaximum", "$schema", "$defs", "title", "description"}
TYPES = {"object": dict, "array": list, "string": str, "number": (int, float), "boolean": bool}


def unchecked(schema, out=None):
    out = set() if out is None else out
    if isinstance(schema, dict):
        for k, v in schema.items():
            if k not in KNOWN:
                out.add(k)
            if k in ("properties", "$defs", "patternProperties"):
                for s in v.values():
                    unchecked(s, out)
            elif k in ("items", "additionalProperties"):
                unchecked(v, out)
            elif k in ("oneOf", "anyOf"):
                for s in v:
                    unchecked(s, out)
    return out


def check(value, schema, root, path="$"):
    """違反の一覧。"""
    errs = []
    if "$ref" in schema:
        target = root
        for part in schema["$ref"].lstrip("#/").split("/"):
            target = target[part]
        errs += check(value, target, root, path)
    t = schema.get("type")
    if t and (not isinstance(value, TYPES[t]) or (t == "number" and isinstance(value, bool))):
        return errs + [f"{path}: type {t}"]
    if "const" in schema and value != schema["const"]:
        errs.append(f"{path}: const")
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: enum")
    for key in ("oneOf", "anyOf"):
        if key in schema:
            ok = sum(not check(value, s, root, path) for s in schema[key])
            if (key == "oneOf" and ok != 1) or (key == "anyOf" and ok == 0):
                errs.append(f"{path}: {key} matched {ok}")
    if "minimum" in schema and value < schema["minimum"]:
        errs.append(f"{path}: minimum")
    if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
        errs.append(f"{path}: exclusiveMinimum")
    if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
        errs.append(f"{path}: exclusiveMaximum")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        pats = schema.get("patternProperties", {})
        errs += [f"{path}: missing {k}" for k in schema.get("required", []) if k not in value]
        for k, v in value.items():
            matched = [s for p, s in pats.items() if re.search(p, k)]
            if k in props:
                errs += check(v, props[k], root, f"{path}.{k}")
            for s in matched:
                errs += check(v, s, root, f"{path}.{k}")
            if k not in props and not matched:
                extra = schema.get("additionalProperties", True)
                if extra is False:
                    errs.append(f"{path}: unexpected {k}")
                elif isinstance(extra, dict):
                    errs += check(v, extra, root, f"{path}.{k}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 10 ** 9):
            errs.append(f"{path}: item count {len(value)}")
        if "items" in schema:
            for i, v in enumerate(value):
                errs += check(v, schema["items"], root, f"{path}[{i}]")
    return errs
