"""Exercise the real CAF worker, record tool and analyst with a scripted model."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading

import pytest

from cyber_agent_flow_orchestrator import assessment_participant as participant
from cyber_agent_flow_orchestrator.assessment_participant import InvalidPlaybook, generate_playbook, run_case


def test_worker_rejects_private_fields(tmp_path):
    with pytest.raises(ValueError, match="public case"):
        run_case(tmp_path, dict(id="case", task="Review", records={}, expected={}), "", {})


@pytest.mark.parametrize("result,exception,reason", [
    (dict(status="timeout"), InvalidPlaybook, "budget exhausted"),
    (dict(status="budget_exceeded"), InvalidPlaybook, "budget exhausted"),
    (dict(status="completed", turn_budget_exhausted=True, final_answer="x" * 55),
     InvalidPlaybook, "budget exhausted"),
    (dict(status="completed", final_answer="   "), InvalidPlaybook, "Empty playbook"),
    (dict(status="completed", final_answer="x" * 39), InvalidPlaybook, "shorter than 40"),
    (dict(status="completed", final_answer="x" * 16001), InvalidPlaybook, "exceeds 16000"),
    (dict(status="completed", final_answer='{"status":"affected","citations":["record"]}'),
     InvalidPlaybook, "assessment answer"),
    (dict(status="completed", final_answer='```json\n{"status":"affected","citations":["r"]}\n```'),
     InvalidPlaybook, "assessment answer"),
    (dict(status="error", final_answer="", turn_budget_exhausted=True), RuntimeError, "generation failed"),
])
def test_generation_classifies_and_preserves_failed_attempts(tmp_path, monkeypatch, result, exception, reason):
    trial = tmp_path / "development"
    trial.mkdir()
    (trial / "messages.json").write_text("[]")
    (trial / "result.json").write_text('{"status":"completed"}')
    settings = dict(engine=dict(python="unused"), model={}, max_turns=1, context_window=8192, wall_seconds=10)
    monkeypatch.setattr(participant, "launch", lambda directory, seconds: result)
    attempt = tmp_path / "candidate"
    with pytest.raises(exception, match=reason):
        generate_playbook(attempt, [trial], settings)
    assert json.loads((attempt / "result.json").read_text()) == result
    assert not (attempt / "playbook.md").exists()


def test_development_assessment_and_analysis_with_caf(tmp_path):
    engine = Path(os.environ.get("CAF_TEST_ENGINE_DIR", Path(__file__).resolve().parents[2] / "cyber-agent-flow"))
    python = Path(os.environ.get("CAF_TEST_ENGINE_PYTHON", engine / "venv/bin/python"))
    if not (engine / "mcp_client.py").is_file() or not python.is_file():
        pytest.skip("Configure CAF_TEST_ENGINE_DIR and CAF_TEST_ENGINE_PYTHON to run native CAF")
    captured = []
    final = json.dumps(dict(status="insufficient_evidence", citations=["r2"]))
    helper = "Check the date of each supporting record before deciding whether it applies."

    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, value):
            content = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            self.reply({"data": [{"id": "study-test"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            captured.append(body)
            if body.get("tools"):
                results = [m for m in body["messages"] if m["role"] == "tool"]
                if len(results) < 2:
                    record_id = "../oracle.json" if not results else "r2"
                    call = dict(id=f"call{len(results)}", type="function", function=dict(
                        name="read_record", arguments=json.dumps({"record_id": record_id})))
                    message = dict(role="assistant", content="", tool_calls=[call])
                else:
                    message = dict(role="assistant", content=final)
            else:
                message = dict(role="assistant", content=helper)
            self.reply(dict(choices=[dict(message=message)], usage=dict(prompt_tokens=10, completion_tokens=5)))

    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    worker = threading.Thread(target=model.serve_forever, daemon=True)
    worker.start()
    try:
        settings = dict(engine=dict(path=str(engine), python=str(python)),
                        model=dict(provider="openai", url=f"http://127.0.0.1:{model.server_port}", name="study-test"),
                        context_window=8192, max_turns=4, wall_seconds=40)
        (tmp_path / "oracle.json").write_text("SCORER-ONLY-SENTINEL")
        directory = tmp_path / "development trace"
        long_record = "Review period starts Friday." + "x" * 9000 + "TRUNCATED-MIDDLE" + "x" * 9000
        case = dict(id="case", task="Assess the date on the record.", records={"r2": long_record})
        result = run_case(directory, case, "", settings)
        assert result["status"] == "completed", result
        assert result["final_answer"] == final
        assert result["read_records"] == ["r2"]
        assert all([tool["function"]["name"] for tool in call["tools"]] == ["read_record"] for call in captured)
        assert "Unknown record ID" in json.dumps(captured[-1]["messages"])
        assert "Review period starts Friday." in json.dumps(captured[-1]["messages"])
        (directory / "evaluation.json").write_text('{"expected":"SCORER-ONLY-SENTINEL"}')
        analysis = tmp_path / "candidate"
        assert generate_playbook(analysis, [directory], settings) == helper
        evidence = (analysis / "analyst-input.json").read_text()
        assert "Review period starts Friday." in evidence and "SCORER-ONLY-SENTINEL" not in evidence
        assert not captured[-1].get("tools")
        assert "ONE concise Markdown playbook" in json.dumps(captured[-1]["messages"])
        assert "SCORER-ONLY-SENTINEL" not in json.dumps(captured)
        assert "TRUNCATED-MIDDLE" not in evidence
        assert "TRUNCATED-MIDDLE" not in json.dumps(captured)
        assert json.loads((analysis / "records.json").read_text()) == {}
        assert json.loads((analysis / "input.json").read_text())["tools"] == []
        assert (analysis / "playbook.md").read_text() == helper
        assert len(list((analysis / "model_calls").glob("call-*.json"))) == 1
        with pytest.raises(ValueError, match="must be empty"):
            run_case(directory, case, "", settings)
    finally:
        model.shutdown()
        model.server_close()
        worker.join()
