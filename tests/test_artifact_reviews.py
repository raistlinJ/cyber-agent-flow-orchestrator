import json
from pathlib import Path
from types import SimpleNamespace
import time
from unittest.mock import Mock

import pytest

from cyber_agent_flow_orchestrator import artifact_reviews as review
from cyber_agent_flow_orchestrator.workspaces import Workspace


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path / "runs", "researcher")
    other = Workspace(tmp_path / "runs", "other")
    dash = SimpleNamespace(workspace=lambda access: workspace if access == "researcher" else other)
    key = "evidence-" + "1" * 32
    out = tmp_path / "source"
    out.mkdir()
    (out / "report.json").write_text("{}")
    record = {"name": "Case file", "created": "2026", "type": "source", "package_hash": "case",
              "venue": "CAF host", "profile": {"instance": "instance", "config": "config"},
              "output": str(out)}
    review._publish(workspace, key, record)
    def invoke(profile, action, *args):
        if action in ("generate", "analyze"):
            dest = Path(args[args.index("--review") + 1])
            dest.mkdir(exist_ok=True)
            (dest / "analysis.txt").write_text("checked")
        if action == "save":
            selected = json.loads(args[args.index("--enabled") + 1])
            if any(s != "tool-001" for s in selected):
                raise ValueError("Ineligible artifact")
            Path(args[args.index("--experiment") + 1]).mkdir()
        if action == "run":
            dest = Path(args[args.index("--output") + 1])
            dest.mkdir()
            (dest / "report.json").write_text("{}")
        return {"analysis":["analysis"], "baseline":{"flags_recovered":2,"flags_available":2}}
    caf = Mock(side_effect=invoke)
    monkeypatch.setattr(review, "_caf", caf)
    return SimpleNamespace(key=key, workspace=workspace, dash=dash, caf=caf, record=record)


def call(lab, action, **data):
    return review.dispatch(lab.dash, "researcher", action, data)


def finish(lab, action, **data):
    job = call(lab, action, **data)["job_id"]
    for _ in range(200):
        state = call(lab, "job", id=job)
        if state["status"] != "working":
            return state
        time.sleep(.005)
    pytest.fail("Worker did not complete")


def test_analysis_generation_save_and_explicit_run(lab):
    analysis = finish(lab, "analyze", id=lab.key, request_id="2"*32)["result"]["id"]
    created = finish(lab, "generate", id=analysis, counts={"tool":1}, request_id="3"*32)["result"]["id"]
    assert call(lab, "open", id=created)["view"]["analysis"] == ["analysis"]
    saved = finish(lab, "save", id=created, enabled=["tool-001"], name="Chosen tool", request_id="4"*32)["result"]["id"]
    assert not any(args[1] == "run" for args, _ in lab.caf.call_args_list)
    assert call(lab, "open", id=saved)["item"]["enabled"] == ["tool-001"]
    assert len(review.comparison_runs(lab.workspace)) == 1
    result = finish(lab, "run", id=saved, request_id="5"*32)["result"]["id"]
    assert set(review.comparison_runs(lab.workspace)) == {lab.key, result}
    assert call(lab, "open", id=result)["view"]["baseline"]["flags_recovered"] == 2
    followup = finish(lab, "generate", id=result, counts={}, request_id="6"*32)["result"]["id"]
    assert call(lab, "open", id=followup)["item"]["base"] == result
    same = finish(lab, "run", id=saved, request_id="5"*32)
    assert same["result"]["id"] == result and sum(args[1] == "run" for args, _ in lab.caf.call_args_list) == 1


def test_invalid_proposals_and_isolation(lab):
    assert review.dispatch(lab.dash, "other", "list", {}) == {"items": [], "jobs": []}
    with pytest.raises(ValueError):
        review.dispatch(lab.dash, "other", "open", {"id":lab.key})
    with pytest.raises(ValueError):
        call(lab, "open", id="../keys")
    with pytest.raises(ValueError):
        call(lab, "generate", id=lab.key, counts={"tool":True}, request_id="8"*32)
    with pytest.raises(ValueError):
        call(lab, "open", id=lab.key, python="/bin/echo")
    created = finish(lab, "generate", id=lab.key, counts={}, request_id="8"*32)["result"]["id"]
    invalid = finish(lab, "save", id=created, enabled=["lora_suggestion-001"], name="No", request_id="9"*32)
    assert invalid["status"] == "failed"
    assert not any(i["type"] == "experiment" for i in call(lab, "list")["items"])
    with pytest.raises(ValueError):
        call(lab, "generate", id=lab.key, counts={"tool":2}, request_id="8"*32)


def test_native_projection_and_provenance(lab, monkeypatch):
    lab.dash.run_detail = lambda *args: {"workflow":{"recorded_status":"completed"},
        "evaluation":{"attempts":[{"verified_success":True,"hints_released":0,"final_answer":"private value"}]}}
    lab.record["profile"]["native_run"] = "native"
    review._publish(lab.workspace, lab.key, lab.record)
    monkeypatch.setattr(review, "_live_package", lambda *a:"different")
    data = call(lab, "native", run_id="native")
    assert data["sources"] == [] and "private value" not in json.dumps(data)
    monkeypatch.setattr(review, "_live_package", lambda *a:"case")
    assert call(lab, "native", run_id="native")["sources"][0]["id"] == lab.key


def test_registered_participant_routes_without_host_fallback(lab, monkeypatch):
    import sys
    guest = Mock(side_effect=ValueError("Deployment evidence mismatch"))
    monkeypatch.setitem(sys.modules, "cyber_agent_flow_orchestrator.participant_evidence",
                        SimpleNamespace(run_on_participant=guest))
    lab.record["venue"] = "Participant VM"
    lab.record["profile"].update(native_run="native", guest_instance="/opt/evidence", guest_config="/opt/config")
    review._publish(lab.workspace, lab.key, lab.record)
    monkeypatch.setattr(review, "_live_package", lambda *a:"case")
    created = finish(lab, "generate", id=lab.key, counts={}, request_id="a"*32)["result"]["id"]
    saved = finish(lab, "save", id=created, enabled=[], name="Guest", request_id="b"*32)["result"]["id"]
    failed = finish(lab, "run", id=saved, request_id="c"*32)
    assert failed["status"] == "failed" and guest.call_count == 1
    assert not any(args[1] == "run" for args, _ in lab.caf.call_args_list)


def test_historical_ready_export_uses_actual_progress_receipt(lab, monkeypatch):
    from cyber_agent_flow_eval import scenarioforge
    run = lab.workspace.run_path("native")
    run.mkdir()
    journal = {"status":"completed", "workflow":{"max_readiness_age_seconds":1234},
               "stages":{"fetch":{"status":"completed"}},
               "progress_steps":{"readiness":{"status":"completed", "ended_at":"2026-11-11T00:00:00+00:00"}}}
    (run/"workflow.json").write_text(json.dumps(journal))
    monkeypatch.setattr(scenarioforge, "load_suite", lambda _: ([], {"package_hash":"real"}))
    ready = Mock()
    monkeypatch.setattr(scenarioforge, "require_ready", ready)
    assert review._live_package(lab.workspace, "native") == "real"
    assert ready.call_args.args[1] == 1234
    assert ready.call_args.kwargs["now"].isoformat() == journal["progress_steps"]["readiness"]["ended_at"]
    assert review.comparison_runs(lab.workspace, with_names=True)[lab.key][1] == "Case file"
