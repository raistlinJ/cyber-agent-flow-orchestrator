"""Import completed evidence-only native trials, using their real participant outputs."""

from collections import Counter
import json
from pathlib import Path
import tempfile

from cyber_agent_flow_eval import reporting
from cyber_agent_flow_eval.runner import verify
from cyber_agent_flow_eval.scenarioforge import load_suite
from .run_artifacts import saved_json


def import_receipt(profile, receipt, output_dir):
    from .artifact_reviews import _caf

    with tempfile.TemporaryDirectory(prefix="caf-scored-import-") as work:
        file = Path(work) / "scored.json"
        file.write_text(json.dumps(receipt, allow_nan=False))
        _caf(
            profile,
            "import-scored",
            "--instance",
            profile["instance"],
            "--config",
            profile["config"],
            "--input",
            file,
            "--output",
            output_dir,
        )


def import_completed(workspace, profile, run_id, output_dir):
    from .artifact_reviews import _live_package

    run = workspace.run_path(run_id)
    package_hash = _live_package(workspace, run_id)
    tasks, snapshot = load_suite(Path(profile["instance"]) / "host/suite")
    if not package_hash or snapshot["package_hash"] != package_hash or len(tasks) != 1:
        raise ValueError("The native run must have the same verified CORE case")
    task = tasks[0]
    if task["id"] != "alderbank-case-file-handoff" or task["verifier"]["type"] != "flags_found":
        raise ValueError("Choose a native read-only handoff evidence assessment")
    directory = run / "evaluation"
    manifest = saved_json(run, "evaluation/manifest.json")
    spec = manifest["spec"]
    conditions = spec["conditions"]
    baseline = next((c for c in conditions if c["id"] == "baseline"), conditions[0] if conditions else {})
    allowed = baseline.get("tools")
    if not isinstance(allowed, list) or not set(allowed) <= {"read_ticket", "open_case_notes"}:
        raise ValueError("This execution did not configure an evidence-only baseline")
    latest = {r["trial_id"]: r for r in reporting.attempts(directory)}
    planned = [
        t for t in manifest["schedule"] if t["condition_id"] == baseline["id"] and t["task_id"] == task["id"]
    ]
    rows = []
    for rep, trial in enumerate(planned, 1):
        row = latest.get(trial["trial_id"])
        if not row:
            raise ValueError("A native baseline attempt is missing")
        folder = row["attempt_path"]
        raw = saved_json(directory, folder + "/worker-result.json")
        if raw.get("status") not in ("completed", "timeout", "budget_exceeded"):
            raise ValueError("The native baseline includes an unevaluable worker failure")
        totals = Counter()
        files = sorted((directory / folder).glob("guest-output/runs/*/tool_calls/*.json"))
        for file in files:
            call = saved_json(directory, file.relative_to(directory).as_posix())
            name = call.get("tool")
            if name not in allowed:
                raise ValueError("The participant used a tool outside the read-only evidence baseline")
            totals[name] += 1
        final_answer = raw.get("final_answer", "")
        outcome = {
            "status": raw["status"],
            "final_answer": final_answer,
            "tool_calls_by_name": dict(totals),
            "tool_calls": sum(totals.values()) if files else raw.get("tool_calls"),
            "elapsed_seconds": row.get("elapsed_seconds"),
            "model_calls": raw.get("model_calls"),
        }
        official = verify(final_answer if raw["status"] == "completed" else "", task["verifier"])
        rows.append(
            {
                "condition": "baseline",
                "repetition": rep,
                "worker": outcome,
                "score": {
                    "flags_recovered": sum(check["passed"] for check in official["checks"]),
                    "flags_available": len(official["checks"]),
                    "valid_format": official["valid_format"],
                },
            }
        )
    if not rows:
        raise ValueError("No completed native baseline for this handoff task")
    receipt = {
        "package_hash": package_hash,
        "rows": rows,
        "provenance": {
            "native_run_id": run_id,
            "baseline_condition": baseline["id"],
            "core_session_id": snapshot["scenario"]["core_session_id"],
        },
    }
    import_receipt(profile, receipt, output_dir)
    return Path(output_dir)
