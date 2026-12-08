"""Compare saved, owner-scoped results without contacting a participant or model."""

import math
from pathlib import Path

from cyber_agent_flow_eval import reporting
from .run_artifacts import saved_json


def _optional(root, name):
    try:
        return saved_json(root, name)
    except FileNotFoundError:
        return {}


def _tool_use(directory, attempt_path):
    """Count durable CAF calls without exposing their arguments or output."""
    sessions = directory / attempt_path / "guest-output" / "runs"
    if sessions.is_symlink() or not sessions.is_dir():
        return None, None
    files = []
    for session in sessions.iterdir():
        calls = session / "tool_calls"
        if session.is_symlink() or calls.is_symlink():
            return None, None
        if calls.is_dir():
            files.extend(calls.glob("*.json"))
            if len(files) > 5_000:
                return None, None
    failed = 0
    for path in files:
        try:
            if path.is_symlink() or path.stat().st_size > 2_000_000:
                return len(files), None
            record = saved_json(directory, path.relative_to(directory).as_posix())
        except (OSError, ValueError, TypeError):
            return len(files), None
        if not isinstance(record, dict) or type(record.get("exit_code")) is not int:
            return len(files), None
        failed += record["exit_code"] != 0 or record.get("cancelled") is True
    return len(files), failed


def choices(workspace):
    from .artifact_reviews import comparison_runs

    options = {}
    for folder in sorted(workspace.runs.iterdir(), key=lambda p: p.name):
        if folder.is_symlink() or not folder.is_dir() or not (folder / "evaluation/manifest.json").is_file():
            continue
        journal = _optional(folder, "workflow.json")
        if not journal:
            continue
        label = (
            (journal.get("scenario_experiment") or {}).get("scenario")
            or journal.get("workflow_id")
            or folder.name
        )
        options["run:" + folder.name] = (folder, "Evaluator", str(label), folder.name)
    for ident, (path, label) in comparison_runs(workspace, with_names=True).items():
        options["evidence:" + ident] = (Path(path), "Evidence study", label, ident)
    return options


def _credit_from_verifier(directory, row, task):
    verifier = task.get("verifier", {})
    if verifier.get("type") not in ("flags_found", "flags_match"):
        return {}
    expected = verifier.get("expected", {})
    if not expected or not all(isinstance(value, str) and value for value in expected.values()):
        return {}
    root = row["attempt_path"]
    evaluation = _optional(directory, root + "/evaluation.json")
    exact = evaluation.get("deterministic", evaluation)
    progress = _optional(directory, root + "/progress.json")
    worker = _optional(directory, root + "/worker-result.json")
    raw = worker.get("final_answer")
    checks = exact.get("checks", [])
    valid_checks = (
        len(checks) == len(expected)
        and {c.get("name") for c in checks} == set(expected)
        and all(type(c.get("passed")) is bool for c in checks)
    )
    scored = worker.get("status") == "completed" and exact.get("valid_format") is True and valid_checks
    tool_calls, failed_tool_calls = _tool_use(directory, root)
    return {
        "flags_available": len(expected),
        "flags_in_answer": sum(value in raw for value in expected.values()) if isinstance(raw, str) else None,
        "flags_recovered": sum(c["passed"] for c in checks) if scored else None,
        "flags_observed": progress.get("flags_observed", row.get("flags_observed")),
        "valid_format": exact.get("valid_format"),
        "scored": scored,
        "tool_calls": tool_calls,
        "failed_tool_calls": failed_tool_calls,
    }


def _native_conditions(path):
    directory = path / "evaluation"
    manifest = saved_json(path, "evaluation/manifest.json")
    spec = manifest["spec"]
    tasks = {t["id"]: t for t in spec.get("tasks", [])}
    groups = {c["id"]: [] for c in spec.get("conditions", [])}
    for row in reporting.attempts(directory):
        result = _credit_from_verifier(directory, row, tasks.get(row.get("task_id"), {}))
        for key in ("elapsed_seconds", "hints_released", "solutions_released", "verified_success", "score"):
            result[key] = row.get(key) if key not in {"verified_success", "score"} or result.get("scored") else None
        groups.setdefault(row["condition_id"], []).append(result)
    return groups


def _evidence_conditions(path):
    report = saved_json(path, "report.json")
    groups = {
        "baseline": report["baseline_rows"],
        **report.get("individual_rows", {}),
        "confirmation": report["confirmation_rows"],
    }
    return groups


def _valid_count(value):
    return type(value) is int and value >= 0


def summarize(rows):
    metrics = {}
    for key in ("flags_in_answer", "flags_recovered", "flags_observed"):
        pairs = [
            (r[key], r["flags_available"])
            for r in rows
            if _valid_count(r.get(key))
            and _valid_count(r.get("flags_available"))
            and r[key] <= r["flags_available"]
        ]
        metrics[key] = (
            {"value": sum(n for n, _ in pairs), "total": sum(d for _, d in pairs), "trials": len(pairs)}
            if pairs
            else None
        )
    for key in ("valid_format", "verified_success"):
        values = [r[key] for r in rows if type(r.get(key)) is bool]
        metrics[key] = {"value": sum(values), "total": len(values)} if values else None
    for key in ("hints_released", "solutions_released", "elapsed_seconds", "tool_calls", "failed_tool_calls"):
        values = [
            r[key] for r in rows if type(r.get(key)) in (int, float) and math.isfinite(r[key]) and r[key] >= 0
        ]
        metrics[key] = (
            {
                "value": sum(values) / len(values) if key == "elapsed_seconds" else sum(values),
                "trials": len(values),
            }
            if values
            else None
        )
    scores = [
        r["score"]
        for r in rows
        if type(r.get("score")) in (int, float) and math.isfinite(r["score"]) and 0 <= r["score"] <= 1
    ]
    metrics["mean_score"] = {"value": sum(scores) / len(scores), "trials": len(scores)} if scores else None
    return {"trials": len(rows), **metrics}


def compare(workspace, requested):
    if len(requested) > 16 or len(set(requested)) != len(requested):
        raise ValueError("Choose up to 16 different runs")
    available = choices(workspace)
    if any(key not in available for key in requested):
        raise KeyError("Unknown run")
    catalog = [
        {"id": key, "kind": value[1], "name": value[2], "run": value[3]} for key, value in available.items()
    ]
    rows = []
    for key in requested:
        path, kind, name, ident = available[key]
        groups = _native_conditions(path) if kind == "Evaluator" else _evidence_conditions(path)
        for condition, records in groups.items():
            rows.append(
                dict(id=key, name=name, run=ident, kind=kind, condition=condition, **summarize(records))
            )
    return {"runs": catalog, "conditions": rows}
