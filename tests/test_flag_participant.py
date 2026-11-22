import json

import pytest
from cyber_agent_flow_eval.storage import read_json, write_json
from cyber_agent_flow_orchestrator import assessment_participant as participant


def test_flag_worker_sees_public_task_and_record_ids_only(tmp_path, monkeypatch):
    case = {
        "id": "review",
        "task": "Collect the receipt flags issued for Tuesday production events.",
        "records": {"r1": "Tuesday production receipt FLAG{tue_4B9}"},
    }
    settings = {
        "objective": "flag_recovery", "engine": {"python": "unused"}, "model": {},
        "max_turns": 3, "context_window": 8192, "wall_seconds": 5,
    }
    def launch(directory, seconds):
        worker = read_json(directory / "input.json")
        assert worker["tools"] == ["read_record"]
        assert not worker["execution"]["provide_progressive_hints"]
        assert read_json(directory / "records.json") == case["records"]
        assert "FLAG{tue_4B9}" not in json.dumps(worker)
        assert case["task"] in worker["prompt"] and '"r1"' in worker["prompt"]
        assert "each distinct in-scope flag" in worker["prompt"]
        assert "Use affected" not in worker["prompt"]
        return {"status": "completed", "final_answer": "FLAG{tue_4B9}"}

    monkeypatch.setattr(participant, "launch", launch)
    result = participant.run_case(tmp_path / "trial", case, "", settings)
    assert result["final_answer"] == "FLAG{tue_4B9}"
    with pytest.raises(ValueError, match="public case"):
        participant.run_case(tmp_path / "private", {**case, "expected": {"flags": []}}, "", settings)


@pytest.mark.parametrize("answer", [
    "FLAG{dev_482F}",
    '```json\n{"flags": ["FLAG{dev_482F}"]}\n```',
    "Read the receipt ledger and submit the development example FLAG{dev_482F}.",
    '{"flags": [], "explanation": "No relevant matches in this case."}',
])
def test_flag_playbook_rejects_answers_and_copied_tokens(answer):
    with pytest.raises(participant.InvalidPlaybook, match="literal flag|flag submission"):
        participant._playbook_text({"status": "completed", "final_answer": answer}, flag_recovery=True)


def test_flag_analyst_uses_only_visible_development_messages(tmp_path, monkeypatch):
    trial = tmp_path / "development"
    visible = [
        {"role": "user", "content": "Recover Tuesday production receipt flags."},
        {"role": "tool", "content": "Tuesday production receipt FLAG{seen_482F}"},
    ]
    write_json(trial / "messages.json", [{"role": "system", "content": "SYSTEM-ONLY"}, *visible])
    write_json(trial / "result.json", {"status": "completed"})
    write_json(trial / "score.json", {"expected": {"flags": ["FLAG{unseen_381B}"]}})
    helper = "Check the source and timestamp before submitting each distinct receipt value."
    def worker(directory, settings, run_id, prompt, guidance, records, tools):
        assert run_id == "playbook" and not tools and not records
        assert "recovers in-scope flags" in prompt and "Leave out all flag values" in prompt
        assert "FLAG{seen_482F}" in prompt
        assert "FLAG{unseen_381B}" not in prompt and "SYSTEM-ONLY" not in prompt
        assert read_json(directory / "analyst-input.json") == [{"messages": visible}]
        return {"status": "completed", "final_answer": helper, "model_calls": 1}

    monkeypatch.setattr(participant, "_run_worker", worker)
    directory = tmp_path / "analysis"
    assert participant.generate_playbook(directory, [trial], {"objective": "flag_recovery", "model": {}}) == helper
    assert (directory / "playbook.md").read_text() == helper
