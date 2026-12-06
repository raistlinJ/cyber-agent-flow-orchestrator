import json
from types import SimpleNamespace

import pytest
import yaml
from cyber_agent_flow_eval.runner import PreparationError
from cyber_agent_flow_orchestrator.trial_review import with_review


def test_selected_package_needs_current_approval_before_each_trial(tmp_path):
    name, pin = "read_csv", "a" * 64
    manifest = {"name": name, "command": "python3", "base_args": ["/opt/caf/plugins/mcp_tools/read_csv/main.py"]}
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"tools": [manifest], "_caf_reviews": {name: pin}}))
    conditions = [{"id": "records", "tools": [name], "catalog": str(catalog)}]
    runtime = tmp_path / "runtime.yaml"
    runtime.write_text(yaml.safe_dump(dict(conditions=conditions, engine=dict(python="/bin/python3", path="/opt/caf"),
                                          backend=dict(participant_vmid=11, user="participant"))))
    status = [0, 1]
    def call(vmid, action, **kwargs):
        assert vmid == 11
        if action == "hook":
            assert kwargs["user"] == "participant"
            assert json.loads(kwargs["argv"][-1]) == [dict(manifest, _caf_review_sha256=pin)]
            return dict(exitcode=status.pop(0), log_path="/tmp/hook.log")
        assert action in {"stop", "unlink"}
    wf = SimpleNamespace(agent=SimpleNamespace(call=call))
    trial = {"condition_id": "records"}
    prepare = with_review(wf, runtime, lambda *_: {"passed": True, "reset": True})
    assert prepare(tmp_path, trial) == {"passed": True, "reset": True, "reviewed_caf_tools": {name: pin}}
    with pytest.raises(PreparationError, match="approval"):
        prepare(tmp_path, trial)
    catalog.write_text(json.dumps({"tools": [manifest]}))
    with pytest.raises(PreparationError, match="predates"):
        with_review(wf, runtime)(tmp_path, trial)
