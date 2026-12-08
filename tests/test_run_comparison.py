import json
from types import SimpleNamespace
import pytest
from cyber_agent_flow_orchestrator import run_comparison as comparison
from cyber_agent_flow_orchestrator.participant_evidence import _score_receipt


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def test_recorded_native_partial_credit_missing_data_and_retries(tmp_path, monkeypatch):
    owner = SimpleNamespace(runs=tmp_path / "runs", path=tmp_path)
    native = owner.runs / "real"
    put(native / "workflow.json", {"scenario_experiment": {"scenario": "Case A"}})
    task = {
        "id": "evidence",
        "verifier": {"type": "flags_found", "expected": {"one": "FLAG{A}", "two": "FLAG{B}"}},
    }
    put(native / "evaluation/manifest.json", {"spec": {"tasks": [task], "conditions": [{"id": "baseline"}]}})
    for attempt in (1, 2):
        directory = native / "evaluation/trials/1" / f"attempt-000{attempt}"
        put(
            directory / "attempt.json",
            {
                "trial_id": "1",
                "attempt": attempt,
                "task_id": "evidence",
                "condition_id": "baseline",
                "verified_success": False,
                "elapsed_seconds": 4,
                "hints_released": 0,
            },
        )
        put(directory / "worker-result.json", {"final_answer": '["FLAG{A}", "FLAG{B}"]'})
        put(
            directory / "evaluation.json",
            {
                "deterministic": {
                    "valid_format": False,
                    "checks": [{"name": "one", "passed": False}, {"name": "two", "passed": False}],
                }
            },
        )
    other = tmp_path / "evidence"
    put(
        other / "report.json",
        {
            "baseline_rows": [{"flags_recovered": 1, "flags_available": 2, "valid_format": True}],
            "confirmation_rows": [],
        },
    )
    monkeypatch.setattr(
        "cyber_agent_flow_orchestrator.artifact_reviews.comparison_runs",
        lambda w, with_names=False: {"r2": (other, "Follow-up")},
    )
    row, partner, empty = comparison.compare(owner, ["run:real", "evidence:r2"])["conditions"]
    assert row["trials"] == 1 and row["flags_in_answer"]["value"] == 2
    assert row["flags_recovered"] is None
    assert row["flags_observed"] is None and row["hints_released"]["value"] == 0
    assert row["valid_format"]["total"] == 1 and row["valid_format"]["value"] == 0
    assert partner["flags_in_answer"] is None and empty["trials"] == 0
    assert "FLAG{" not in json.dumps(comparison.compare(owner, ["run:real"]))
    with pytest.raises(KeyError):
        comparison.compare(owner, ["run:../other"])
    with pytest.raises(ValueError):
        comparison.compare(owner, ["run:real", "run:real"])


def test_unscored_budget_exhaustion_never_becomes_zero_flags(tmp_path):
    directory = tmp_path / "evaluation"
    root = "trials/one/attempt-0001"
    task = {"verifier": {"type": "flags_found", "expected": {"one": "FLAG{A}"}}}
    put(directory / root / "worker-result.json", {"status": "budget_exceeded", "final_answer": ""})
    put(directory / root / "evaluation.json", {"deterministic": {
        "valid_format": False, "checks": [{"name": "one", "passed": False}],
    }})
    result = comparison._credit_from_verifier(directory, {"attempt_path": root}, task)
    assert result["flags_available"] == 1
    assert result["flags_recovered"] is None
    assert result["scored"] is False


def test_native_tool_use_counts_recorded_failures_without_raw_outputs(tmp_path):
    directory = tmp_path / "evaluation"
    root = "trials/one/attempt-0001"
    task = {"verifier": {"type": "flags_found", "expected": {"one": "FLAG{A}"}}}
    put(directory / root / "worker-result.json", {"status": "completed", "final_answer": '{"flags":["FLAG{A}"]}'})
    put(directory / root / "evaluation.json", {"deterministic": {
        "valid_format": True, "checks": [{"name": "one", "passed": True}],
    }})
    for index, code in enumerate((0, 1), 1):
        put(directory / root / f"guest-output/runs/session/tool_calls/{index:03d}_tool.json",
            {"tool": "shell_dangerous", "exit_code": code, "result": "private output"})
    result = comparison._credit_from_verifier(directory, {"attempt_path": root}, task)
    assert result["tool_calls"] == 2 and result["failed_tool_calls"] == 1
    metrics = comparison.summarize([result])
    assert metrics["tool_calls"]["value"] == 2
    assert metrics["failed_tool_calls"]["value"] == 1
    assert "private output" not in json.dumps(metrics)


def test_real_guest_receipt_host_score_requires_complete_pair():
    spec = {"package_hash": "case", "enabled": ["skill-001"], "repetitions": 1}
    task = {
        "id": "handoff",
        "verifier": {"type": "flags_found", "expected": {"one": "FLAG{1}", "two": "FLAG{2}"}},
    }
    receipt = {
        "package_hash": "case",
        "enabled": ["skill-001"],
        "rows": [
            {"condition": label, "repetition": 1, "worker": {"status": "completed", "final_answer": answer}}
            for label, answer in [
                ("baseline", '["FLAG{1}", "FLAG{2}"]'),
                ("confirmation", '{"flags":["FLAG{1}"]}'),
            ]
        ],
    }
    r = _score_receipt(receipt, spec, task)
    assert r["additional_flags"] == 1 and r["baseline_rows"][0]["flags_in_answer"] == 2
    assert not r["baseline_rows"][0]["valid_format"] and r["confirmation_rows"][0]["flags_recovered"] == 1
    receipt["rows"].pop()
    with pytest.raises(ValueError, match="incomplete"):
        _score_receipt(receipt, spec, task)
    receipt["rows"] *= 2
    with pytest.raises(ValueError, match="duplicate"):
        _score_receipt(receipt, spec, task)
