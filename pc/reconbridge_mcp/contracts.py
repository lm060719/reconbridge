"""Shared, transport-independent capability and receipt rules."""
from copy import deepcopy

API_VERSION = 1
FEATURES = frozenset({"review", "compare", "matrix", "dashboard", "timeline", "dependencies",
                      "scenario_diff", "receipts", "plugins", "migration"})


def negotiate(health, required, not_loaded=()):
    """Check reported capability versions without connecting or inferring device support."""
    if not isinstance(health, dict) or not isinstance(required, dict):
        raise ValueError("health and required must be objects")
    available = health.get("capabilities") or {}
    if not isinstance(available, dict) or not isinstance(not_loaded, (list, tuple)) or not all(
            isinstance(k, str) for k in not_loaded):
        raise ValueError("invalid capability inventory")
    result = {}
    for name, minimum in required.items():
        if not isinstance(name, str) or not name or type(minimum) is not int or minimum < 1:
            raise ValueError("expected positive capability versions")
        actual = available.get(name)
        if name in not_loaded:
            status = "not_loaded"
        elif actual is None:
            status = "unsupported"
        elif type(actual) is not int or actual < minimum:
            status = "version_mismatch"
        elif name == "resource_status" and (actual != 1 or type(health.get("protocol_version")) is not int
                or health["protocol_version"] != 1 or not health.get("service_instance_id")):
            status = "version_mismatch"
        else:
            status = "ready"
        result[name] = status
    return result


def normalize_receipt(receipt):
    """Preserve source fields and never silently authorize a retry of attempted input."""
    if not isinstance(receipt, dict) or type(receipt.get("ok")) is not bool:
        raise ValueError("receipt requires boolean ok")
    result = deepcopy(receipt)
    for key in ("input_attempted", "input_sent", "effect_unknown", "retryable", "verified", "no_effect"):
        if key in result and type(result[key]) is not bool:
            raise ValueError("invalid receipt flag: " + key)
    if result.get("no_effect") and result["ok"]:
        raise ValueError("contradictory receipt")
    attempted = result.get("input_attempted", False) or result.get("input_sent", False)
    uncertain = result.get("effect_unknown", False) or (
        attempted and not result["ok"] and not (result.get("no_effect") and result.get("verified")))
    result.update(input_attempted=attempted, effect_unknown=uncertain,
                  retryable=bool(result.get("retryable") and not result["ok"] and not uncertain and not attempted))
    result.setdefault("stage", result.get("failure_stage") or "unknown")
    result.setdefault("error_code", None if result["ok"] else "STEP_FAILED")
    result.setdefault("message", result.get("error", result.get("reason", "")))
    return result
