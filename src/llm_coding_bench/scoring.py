"""Transparent scoring with fixed denominators."""

import json
from decimal import Decimal


UNRESOLVED = {"Unsupported", "Infrastructure Error", "API Error", "Skipped"}
MODEL_FAILURES = {"Failed", "Timeout", "Compile Error", "Compile Timeout", "Runtime Error",
                  "Runtime Timeout", "Output Limit", "Truncated Response"}


def unique_object(pairs):
    """Do not let the last of two conflicting answer fields win silently."""
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def _json_equal(left, right):
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, Decimal)) and isinstance(right, (int, Decimal)):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    return left == right


def _parse_jsonl(text):
    if not text:
        return []
    if not text.endswith("\n"):
        raise ValueError("JSON lines must end with LF")
    result = []
    for line in text[:-1].split("\n"):
        quoted = False
        escaped = False
        for char in line:
            if quoted:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    quoted = False
            elif char == '"':
                quoted = True
            elif char in " \t\r\n":
                raise ValueError("JSON output is not compact")
        def reject_constant(value):
            raise ValueError("invalid JSON constant")
        result.append(json.loads(line, parse_float=Decimal, parse_constant=reject_constant,
                                 object_pairs_hook=unique_object))
    return result


def output_matches(actual, expected, comparison="exact"):
    """Compare byte-exact text or compact JSON lines with semantic object equality."""
    if comparison == "exact":
        return actual == expected
    if comparison != "jsonl":
        raise ValueError("unknown output comparison")
    try:
        return _json_equal(_parse_jsonl(actual), _parse_jsonl(expected))
    except (ValueError, TypeError, RecursionError):
        return False


def score_review(text, expected_ids, candidate_ids, witnesses=None):
    """Score a closed-set review response without rewarding duplicates."""
    try:
        data = json.loads(text, object_pairs_hook=unique_object)
    except (ValueError, TypeError, RecursionError):
        return {"status": "Failed", "reason": "invalid_json", "tp": 0,
                "fp": 0, "fn": len(expected_ids)}
    invalid = {"status": "Failed", "reason": "invalid_schema", "tp": 0, "fp": 0, "fn": len(expected_ids)}
    if not isinstance(data, dict):
        return invalid
    if witnesses is None:
        if data.keys() != {"selected_ids"}:
            return invalid
        selected = data["selected_ids"]
        if not isinstance(selected, list) or not all(isinstance(x, str) for x in selected):
            return invalid
    else:
        if data.keys() != {"findings"} or not isinstance(data["findings"], list):
            return invalid
        selected = []
        for item in data["findings"]:
            if (not isinstance(item, dict) or item.keys() != {"id", "witness"}
                    or not isinstance(item["id"], str) or not isinstance(item["witness"], str)):
                return invalid
            selected.append(item["id"])
    expected = set(expected_ids)
    available = set(candidate_ids)
    chosen = set(selected)
    tp = len(chosen & expected)
    fp = len(chosen - expected) + len(selected) - len(chosen)
    fn = len(expected - chosen)
    # Unknown identifiers count as false positives, not as correct selections.
    valid = chosen <= available
    result = {"status": "Passed" if not fp and not fn and valid else "Failed",
              "reason": None if valid else "unknown_candidate", "tp": tp, "fp": fp, "fn": fn}
    if witnesses is not None:
        proved = {item["id"] for item in data["findings"] if item["witness"] in witnesses.get(item["id"], ())}
        result["witnesses_correct"] = len(proved)
        if result["status"] == "Passed" and proved != expected:
            result.update(status="Failed", reason="incorrect_witness")
    return result


def score_diagnosis(text, expected):
    """Require the cause, all supporting evidence, and the precise impact."""
    try:
        data = json.loads(text, object_pairs_hook=unique_object)
    except (ValueError, TypeError, RecursionError):
        return {"status": "Failed", "reason": "invalid_json"}
    if not isinstance(data, dict) or data.keys() != expected.keys():
        return {"status": "Failed", "reason": "invalid_schema"}
    evidence = data["evidence"]
    if (not isinstance(data["root_cause"], str) or not isinstance(data["impact"], str)
            or not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence)):
        return {"status": "Failed", "reason": "invalid_schema"}
    if data["root_cause"] != expected["root_cause"]:
        return {"status": "Failed", "reason": "incorrect_root_cause"}
    if len(evidence) != len(expected["evidence"]) or set(evidence) != set(expected["evidence"]):
        return {"status": "Failed", "reason": "incorrect_evidence"}
    if data["impact"] != expected["impact"]:
        return {"status": "Failed", "reason": "incorrect_impact"}
    if "fix" in expected:
        regression = data["regression"]
        if (not isinstance(data["fix"], str) or not isinstance(regression, list)
                or not all(isinstance(item, str) for item in regression)):
            return {"status": "Failed", "reason": "invalid_schema"}
        if data["fix"] != expected["fix"]:
            return {"status": "Failed", "reason": "incorrect_fix"}
        if len(regression) != len(expected["regression"]) or set(regression) != set(expected["regression"]):
            return {"status": "Failed", "reason": "incorrect_regression"}
    return {"status": "Passed", "reason": None}


def summarize(results):
    """Keep unresolved tasks in the denominator instead of inflating scores."""
    total = len(results)
    passed = sum(item["status"] == "Passed" for item in results)
    unresolved = sum(item["status"] in UNRESOLVED for item in results)
    if any(item["status"] not in UNRESOLVED | MODEL_FAILURES | {"Passed"}
           for item in results):
        raise ValueError("unknown task status")
    percent = None
    bounds = None
    if total:
        bounds = [100 * passed / total, 100 * (passed + unresolved) / total]
        if not unresolved:
            percent = 100 * passed / total
    return {"passed": passed, "total": total, "unresolved": unresolved,
            "percent": percent, "bounds": bounds}


def review_metrics(results):
    counts = {key: sum(item.get(key, 0) for item in results) for key in ("tp", "fp", "fn")}
    tp, fp, fn = counts["tp"], counts["fp"], counts["fn"]
    counts["precision"] = tp / (tp + fp) if tp + fp else None
    counts["recall"] = tp / (tp + fn) if tp + fn else None
    counts["f1"] = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None
    return counts
