"""The part of JSON Schema the working-day documents use, enforced with the standard library, and what their validator
shares: failures as a public file may name them, a plan's quota fields, times and files. harness/workday_schema.py is
the validator."""
import datetime as dt
import hashlib
import json
import math
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCHEMA_DIR = os.path.join(ROOT, "docs", "benchmark", "schema")
SCHEMAS = {"workday-scenario-1": "workday-scenario.schema.json", "workday-run-1": "workday-run.schema.json",
           "workday-1": "workday.schema.json", "workday-manifest-1": "workday-manifest.schema.json",
           "workday-notes-1": "workday-notes.schema.json"}

# What a schema file may say. Annotations are read by people and change nothing.
CHECKED = {"type", "required", "properties", "additionalProperties", "enum", "const", "pattern", "items",
           "minItems", "minimum", "anyOf", "$ref"}
ANNOTATIONS = {"$schema", "$id", "title", "description", "$defs"}
TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
# A key that names a plan's quota, by any of the names the vendors give it: a quota or allowance, a rate limit
# (rate_limit_info, rateLimitType, x-ratelimit-*, anthropic-ratelimit-unified-*), a utilization or a used share,
# a weekly or 5-hour window's figure (seven_day, five_hour, weekly, 7d, 5h). The site's schema check holds the same
# rule (providers.dev, src/core/workday.ts, QUOTA_KEY): keep the two alike.
QUOTA_KEY = re.compile(r"quota|allowance|rate[_-]?limit|utili[sz]ation|usage[_-]?percent|used[_-]?percent"
                       r"|weekly|five[_-]?hour|seven[_-]?day|(?<![a-z0-9])(5h|7d)(?![a-z0-9])", re.I)


# A failure in a public file is never in the provider's or the client's own words (a refusal can carry a plan's
# quota: "5-hour limit: 73% used"): only one of these categories, the HTTP status when known, and a run's hand-written
# error code (letters and underscores, no figure). The words go to <client-home>/workday/<run>/, private.
FAILURE_CATEGORIES = ("rate_limited", "plan_limit", "billing", "auth", "provider_error", "timeout", "client_exited")
FAILURE = r"(?:rate_limited|plan_limit|billing|auth|provider_error|timeout|client_exited)(?: \(HTTP [1-5][0-9]{2}\))?(?:: [a-z][a-z_]{0,79})?"
FAILURE_RE = re.compile(f"^{FAILURE}$")
# Pi's own refusal of a /compact (no provider in it), as run 1 recorded it
PI_OWN_RE = re.compile(r"^(?:Compaction failed: )?Nothing to compact \(session too small\)$")

_CLIENT_EXITED = re.compile(r"\bclient[_ ]exited\b|\bpi exited\b", re.I)
_BROKEN_PIPE = re.compile(r"\bbroken pipe\b|brokenpipeerror|\berrno 32\b|\bwrite to closed file\b", re.I)
_AUTH = re.compile(r"cannot be used for codex|codex_byok|not allowed|unauthori[sz]ed|forbidden|invalid (?:api )?key"
                   r"|invalid x-api-key|authentication|not logged in|\blog ?in\b|permission|organization (?:has been )?"
                   r"(?:disabled|restricted)", re.I)
_BILLING = re.compile(r"credit balance|billing|payment|insufficient[_ ]quota|insufficient funds|spend(?:ing)? limit", re.I)
_PLAN = re.compile(r"usage limit|limit reached|hour limit|weekly|session limit|plan|upgrade|quota|utili[sz]ation", re.I)
_RATE = re.compile(r"rate[_ -]?limit|too many requests|\b429\b", re.I)
_TIMEOUT = re.compile(r"time ?out|timed out|no answer within", re.I)
_STATUS = re.compile(r"(?<![\d.,])(400|401|402|403|404|408|409|413|422|429|500|502|503|504|529)(?![\d%]|[.,]\d)")


def failure_category(words, status=None):
    """The category of a provider's or a client's failure, from its own words and HTTP status: never the words."""
    w = str(words or "")
    if _CLIENT_EXITED.search(w):
        return "client_exited"
    if status in (401, 403) or _AUTH.search(w):
        return "auth"
    if status == 402 or _BILLING.search(w):
        return "billing"
    if _PLAN.search(w):
        return "plan_limit"
    if status == 429 or _RATE.search(w):
        return "rate_limited"
    if status in (408, 504) or _TIMEOUT.search(w):
        return "timeout"
    if status is None and _BROKEN_PIPE.search(w):
        return "client_exited"
    return "provider_error"


def public_failure(words, status=None):
    """A failure as a public file carries it: its category, and the HTTP status when known (given, or the first
    status code the words name), e.g. `rate_limited (HTTP 429)`. Never the words themselves. Local client exits
    (`client_exited`) never carry an HTTP status."""
    if status is None:
        m = _STATUS.search(str(words or ""))
        status = int(m.group(1)) if m else None
    cat = failure_category(words, status)
    if cat == "client_exited":
        return cat
    return cat + (f" (HTTP {status})" if isinstance(status, int) and 100 <= status <= 599 else "")


def public_refusal(words):
    """A client's refusal of a command as a public file carries it: Pi's own `Nothing to compact` as it is, any other
    as public_failure."""
    w = str(words or "").strip()
    return w if PI_OWN_RE.match(w) or FAILURE_RE.match(w) else public_failure(w)


def quota_fields(doc, path=""):
    """Where a document holds a plan's quota (the owner, 2026-12-02: never published, not even as null): a key
    `meter` whose value is not a price's meter name, or a key that names a quota by any name (QUOTA_KEY), at any
    depth, inside a client's settings too."""
    out = []
    if isinstance(doc, dict):
        for k, v in doc.items():
            here = f"{path}.{k}" if path else k
            if (k == "meter" and not isinstance(v, str)) or QUOTA_KEY.search(k):
                out.append(here)
            out += quota_fields(v, here)
    elif isinstance(doc, list):
        for i, v in enumerate(doc):
            out += quota_fields(v, f"{path}[{i}]")
    return out


# ---------------------------------------------------------------------------------------------------------------
# 1. The shapes

_loaded = {}


def load_schema(file_name):
    """A schema file by its name, read once, its keywords checked against the part this module enforces."""
    if file_name not in _loaded:
        with open(os.path.join(SCHEMA_DIR, file_name)) as f:
            schema = json.load(f)
        problems = []
        _vet(schema, file_name + "#", problems)
        if problems:
            raise ValueError("a schema uses what this validator does not enforce: " + "; ".join(problems))
        _loaded[file_name] = schema
    return _loaded[file_name]


def _vet(node, where, problems):
    if not isinstance(node, dict):
        problems.append(f"{where}: not an object")
        return
    for k, v in node.items():
        if k not in CHECKED and k not in ANNOTATIONS:
            problems.append(f"{where}: keyword {k!r}")
        elif k == "additionalProperties" and v is not False:
            problems.append(f"{where}: additionalProperties other than false")
        elif k == "type":
            for t in (v if isinstance(v, list) else [v]):
                if t not in TYPES:
                    problems.append(f"{where}: type {t!r}")
        elif k in ("properties", "$defs"):
            for name, sub in v.items():
                _vet(sub, f"{where}/{k}/{name}", problems)
        elif k == "items":
            _vet(v, f"{where}/items", problems)
        elif k == "anyOf":
            for i, sub in enumerate(v):
                _vet(sub, f"{where}/anyOf/{i}", problems)
        elif k == "$ref" and not (v.startswith("#/$defs/") or v.split("#")[0] in SCHEMAS.values()
                                   and ("#" not in v or v.split("#", 1)[1].startswith("/"))):
            problems.append(f"{where}: $ref {v!r}")


def _type_ok(value, t):
    if t == "null":
        return value is None
    if t == "boolean":
        return isinstance(value, bool)
    if t == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and math.isfinite(value) and value.is_integer())
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if t == "string":
        return isinstance(value, str)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return False


def _check(value, schema, file_name, path, out):
    if "$ref" in schema:
        ref = schema["$ref"]
        if ref.startswith("#/$defs/"):
            target = load_schema(file_name)["$defs"][ref[len("#/$defs/"):]]
            _check(value, target, file_name, path, out)
        elif "#" in ref:
            other, pointer = ref.split("#", 1)
            target = load_schema(other)
            for part in pointer.strip("/").split("/"):
                target = target[part]
            _check(value, target, other, path, out)
        else:
            _check(value, load_schema(ref), ref, path, out)
    if "anyOf" in schema:
        if not any(not _collect(value, sub, file_name, path) for sub in schema["anyOf"]):
            out.append(f"{path}: fits none of the allowed shapes")
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(value, t) for t in types):
            out.append(f"{path}: {_kind(value)} where {' or '.join(types)} is required")
            return
    if "const" in schema and value != schema["const"]:
        out.append(f"{path}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str) and "pattern" in schema and not re.search(schema["pattern"], value):
        out.append(f"{path}: {_short(value)} does not match {schema['pattern']}")
    if _type_ok(value, "number") and "minimum" in schema and value < schema["minimum"]:
        out.append(f"{path}: {value} is under {schema['minimum']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            out.append(f"{path}: fewer than {schema['minItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                _check(item, schema["items"], file_name, f"{path}[{i}]", out)
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                out.append(f"{path}: {k!r} is missing")
        for k, v in value.items():
            if k in props:
                _check(v, props[k], file_name, f"{path}.{k}", out)
            elif schema.get("additionalProperties") is False:
                out.append(f"{path}: {k!r} is not in the schema")


def _collect(value, schema, file_name, path):
    out = []
    _check(value, schema, file_name, path, out)
    return out


def _kind(value):
    return {type(None): "null", bool: "boolean", int: "integer", float: "number", str: "string", list: "array",
            dict: "object"}.get(type(value), type(value).__name__)


def _short(s):
    return repr(s if len(s) <= 60 else s[:57] + "...")


def check_shape(value, schema_name, pointer=None):
    """The reasons `value` does not fit the named schema file (or the part of it at `pointer`, "#/properties/x" or
    "#/$defs/x"), each with its path; [] when it fits."""
    file_name = SCHEMAS[schema_name]
    schema = load_schema(file_name)
    if pointer:
        for part in pointer.lstrip("#/").split("/"):
            schema = schema[part]
    out = []
    _check(value, schema, file_name, "$", out)
    return out


# ---------------------------------------------------------------------------------------------------------------
# Helpers shared with the report

def iso(ts):
    """A POSIX time as the schemas' UTC timestamp, to the millisecond."""
    if ts is None:
        return None
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def ts_of(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def local_time(ts, timezone):
    from zoneinfo import ZoneInfo
    return dt.datetime.fromtimestamp(ts, ZoneInfo(timezone))


def read_json(path):
    with open(path) as f:
        return json.load(f)


def read_jsonl(path):
    """The lines of a JSON-lines file; a line that is not JSON (a write cut by a crash) is skipped."""
    if not os.path.exists(path):
        return []
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def scenario_path(root, scenario_id, version):
    return os.path.join(root, "plan", "workday", f"{scenario_id}-{version}.json")


def is_extra(step_id):
    return "@after-" in step_id


def after_of(step_id):
    return step_id.split("@after-", 1)[1] if is_extra(step_id) else None
