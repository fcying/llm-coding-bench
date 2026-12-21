"""Structured programming answers. No candidate-supplied filename is opened."""


def assemble_project(project, files):
    """Link the declared modules in driver order, independent of JSON key order."""
    if not isinstance(files, dict) or files.keys() != project["files"].keys():
        raise ValueError("invalid project files")
    parts = [project["prefix"]]
    for name in project["files"]:
        source = files[name]
        if not isinstance(source, str) or not source.strip():
            raise ValueError("invalid module source")
        parts.append(source)
    parts.append(project["suffix"])
    return "\n".join(parts)


def regression_cases(spec, answer):
    """Accept only distinct, in-domain integer vectors, never executable tests."""
    if not isinstance(answer, dict) or answer.keys() != {"cases"}:
        raise ValueError("expected cases")
    cases = answer["cases"]
    if not isinstance(cases, list) or not 1 <= len(cases) <= spec["max_cases"]:
        raise ValueError("invalid case count")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or case.keys() != {"args", "expected"} or type(case["expected"]) is not int:
            raise ValueError("invalid case")
        args = case["args"]
        if not isinstance(args, list) or len(args) != len(spec["bounds"]):
            raise ValueError("invalid argument count")
        for arg, (low, high) in zip(args, spec["bounds"]):
            if type(arg) is not int or not low <= arg <= high:
                raise ValueError("out of domain")
        key = tuple(args)
        if key in seen:
            raise ValueError("duplicate input")
        seen.add(key)
    return cases


def score_regressions(spec, cases, outcome):
    """A broken trusted harness is not a failed answer or a mutant kill."""
    details = {"duration_seconds": outcome.duration_seconds,
               "compile_duration_seconds": outcome.compile_duration_seconds,
               "execution_duration_seconds": sum(row.duration_seconds for row in outcome.cases)}
    broken = {"status": "Infrastructure Error", "reason": "invalid_test_harness", "execution": details}
    if outcome.status != "ok" or len(outcome.cases) != 1 or outcome.cases[0].status != "ok":
        broken["error"] = outcome.error or outcome.compile_stderr or outcome.status
        return broken
    mutants = spec["mutants"]
    lines = outcome.cases[0].stdout.splitlines()
    if len(lines) != len(cases):
        return broken
    killed = set()
    errors = []
    for index, (case, line) in enumerate(zip(cases, lines)):
        try:
            row = [int(value) for value in line.split()]
        except ValueError:
            return broken
        if len(row) != 2 + len(mutants) or row[0] != row[1]:
            return broken
        if case["expected"] != row[0]:
            errors.append(index)
            continue
        killed.update(name for name, value in zip(mutants, row[2:]) if value != row[0])
    surviving = [name for name in mutants if name not in killed]
    metrics = {"submitted": len(cases), "incorrect_indices": errors, "killed": len(killed),
               "total": len(mutants), "surviving": surviving}
    result = {"execution": details, "mutation_metrics": metrics, "status": "Passed", "reason": None}
    if errors:
        result.update(status="Failed", reason="incorrect_test_expectation")
    elif surviving:
        result.update(status="Failed", reason="surviving_mutants")
    return result
