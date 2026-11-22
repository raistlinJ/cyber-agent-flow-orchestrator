"""Evaluate reviewed read-only evidence on the participant VM of an owned CORE run."""

import base64
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import xml.etree.ElementTree as ET
from uuid import uuid4

from cyber_agent_flow_eval import integration as ev
from cyber_agent_flow_eval.backends import guest_path
from cyber_agent_flow_eval.proxmox import authorized_operations
from cyber_agent_flow_eval.runner import verify
from .run_artifacts import saved_json


def _bundle(directory):
    spec = saved_json(directory, "experiment.json")
    names = {"experiment.json"}
    contents = {"playbook": "playbook.md", "skill": "SKILL.md", "tool": "tool.json"}
    for ident in spec["enabled"]:
        if not re.fullmatch(r"(?:playbook|skill|tool)-[0-9]{3,}", ident):
            raise ValueError("Unexpected selected artifact")
        kind = ident.split("-")[0]
        names.update(
            "artifacts/" + ident + "/" + n for n in ("candidate.json", "validation.json", contents[kind])
        )
    from .run_artifacts import open_saved

    files = {}
    total = 0
    for name in sorted(names):
        with open_saved(directory, name) as stream:
            raw = stream.read(512 * 1024 + 1)
        total += len(raw)
        if len(raw) > 512 * 1024 or total > 5 * 1024 * 1024:
            raise ValueError("Reviewed evidence artifacts exceed the transfer limit")
        files[name] = base64.b64encode(raw).decode("ascii")
    return spec, files


def _score_receipt(receipt, spec, task):
    if receipt.get("package_hash") != spec["package_hash"] or receipt.get("enabled") != spec["enabled"]:
        raise ValueError("Guest returned a different case or artifact selection")
    reps = spec["repetitions"]
    groups = {"baseline": [], "confirmation": []}
    seen = set()
    expected = task["verifier"]["expected"]
    for item in receipt["rows"]:
        label, rep, worker = item["condition"], item["repetition"], item["worker"]
        if label not in groups or type(rep) is not int or not 1 <= rep <= reps or (label, rep) in seen:
            raise ValueError("Unexpected or duplicate trial in guest results")
        seen.add((label, rep))
        status = worker["status"]
        if status == "completed" and worker.get("turn_budget_exhausted"):
            status = "budget_exceeded"
        if status not in ("completed", "timeout", "budget_exceeded"):
            raise ValueError("Participant trial did not produce an evaluable outcome")
        raw = worker["final_answer"]
        if not isinstance(raw, str):
            raise ValueError("Participant returned a malformed final answer")
        score = verify(raw if status == "completed" else "", task["verifier"])
        flags = json.loads(raw)["flags"] if score["valid_format"] else []
        groups[label].append(
            dict(
                condition=label,
                repetition=rep,
                status=status,
                valid_format=score["valid_format"],
                verified_success=score["passed"],
                flags_available=len(expected),
                flags_recovered=sum(c["passed"] for c in score["checks"]),
                flags_in_answer=sum(flag in raw for flag in expected.values()),
                incorrect_submissions=score["unknown_flags_count"],
                duplicate_submissions=len(flags) - len(set(flags)),
                model_calls=worker.get("model_calls"),
                tool_calls=worker.get("tool_calls"),
                tool_calls_by_name=worker.get("tool_calls_by_name", {}),
                elapsed_seconds=worker.get("elapsed_seconds"),
            )
        )
    if len(seen) != 2 * reps:
        raise ValueError("Participant returned an incomplete comparison")

    def totals(rows):
        return {
            k: sum(r[k] for r in rows)
            for k in ("flags_available", "flags_recovered", "incorrect_submissions")
        }

    base, confirmation = totals(groups["baseline"]), totals(groups["confirmation"])
    return dict(
        case=task["id"],
        metric="flags_recovered",
        verifier="cyber_agent_flow_eval.flags_found",
        baseline=base,
        confirmation=confirmation,
        retained=spec["enabled"],
        repetitions=reps,
        individual_rows={},
        additional_flags=confirmation["flags_recovered"] - base["flags_recovered"],
        baseline_rows=groups["baseline"],
        confirmation_rows=groups["confirmation"],
    )


def _check_deployed_evidence(run, snapshot, spec):
    """Bind public files mounted on the participant to the signed-off scenario XML."""
    from .run_artifacts import open_saved

    with open_saved(run, "suite/evaluator/scenario.xml") as stream:
        tree = ET.parse(stream)
    case_name = snapshot["scenario"]["name"]
    scenarios = [node for node in tree.iter("Scenario") if node.get("name") == case_name]
    if len(scenarios) != 1:
        raise ValueError("Could not identify the reviewed case in the deployed scenario")
    flows = list(scenarios[0].iter("FlowState"))
    if len(flows) != 1:
        raise ValueError("The deployed case lacks a single saved evidence-delivery definition")
    delivery = json.loads(flows[0].text or "{}").get("evidence_delivery", {})
    hashes = spec["participant_sha256"]
    if hashes.get("tasks.json") != snapshot["files"]["participant/tasks.json"]:
        raise ValueError("Participant task differs from the deployed evaluation task")
    for entry, filename in (("ticket", "handoff-ticket.txt"), ("case_notes", "case-notes.sealed")):
        obj = delivery.get(entry, {})
        if obj.get("file") != filename or not hashes.get(filename) or obj.get("sha256") != hashes[filename]:
            raise ValueError("The mounted evidence binding differs from the deployed scenario")


def run_on_participant(
    access,
    workspace,
    native_run_id,
    experiment_dir,
    guest_instance,
    guest_config,
    output_dir,
    *,
    profile=None,
):
    """Use the saved deployment/guest binding. Keep expected flag values on the host."""
    access.current()
    run = workspace.run_path(native_run_id)
    record = saved_json(run, "workflow.json")
    runtime = record["runtime"]
    backend = runtime["backend"]
    participant = backend["participant_vmid"]
    access.require_vm(participant)
    guest_path(guest_instance, "Mounted participant evidence")
    guest_path(guest_config, "Participant study configuration")
    output_dir = Path(output_dir)
    if output_dir.exists() or output_dir.is_symlink():
        raise ValueError("Participant results need a new output directory")
    spec, files = _bundle(experiment_dir)
    tasks, snapshot = ev.load_suite(run / "suite")
    ev.require_ready(snapshot, record["workflow"]["max_readiness_age_seconds"])
    if (
        snapshot["package_hash"] != spec["package_hash"]
        or len(tasks) != 1
        or tasks[0]["id"] != spec["case"]
        or tasks[0]["verifier"]["type"] != "flags_found"
        or len(tasks[0]["verifier"]["expected"]) != 2
    ):
        raise ValueError("The live source differs from the reviewed two-flag case")
    _check_deployed_evidence(run, snapshot, spec)
    token = uuid4().hex
    remote = str(PurePosixPath(backend["workspace"]) / ("evidence-" + token))
    unit = "caf-eval-hook-" + token
    request, response = remote + "/attempt/request.json", remote + "/attempt/summary.json"
    command = [
        runtime["engine"]["python"],
        str(PurePosixPath(runtime["engine"]["path"]) / "participant_evidence_job.py"),
        request,
        guest_instance,
        guest_config,
        response,
    ]
    seconds = 120 + 2 * spec["repetitions"] * (spec["wall_seconds"] + 30)
    with authorized_operations(access.qm):
        agent = ev.GuestAgent(backend)
        agent.call(participant, "mkdir", path=remote, user=backend["user"], timeout=60)
        agent.put(
            participant, request, json.dumps({"files": files, "package_hash": spec["package_hash"]}).encode()
        )
        try:
            job = agent.call(
                participant,
                "hook",
                timeout=seconds + 45,
                unit=unit,
                seconds=seconds,
                argv=command,
                user=backend["user"],
                cwd=runtime["engine"]["path"],
                environment_file=backend.get("environment_file"),
            )
            try:
                if job["exitcode"]:
                    raise ValueError(
                        "Participant evidence runner failed. Check the installed CAF version, mounted evidence and configuration."
                    )
                receipt = json.loads(agent.get(participant, response))
            finally:
                agent.call(participant, "unlink", path=job["log_path"])
        finally:
            try:
                agent.call(participant, "stop", unit=unit, timeout=30)
            finally:
                agent.call(participant, "unlink", path=request)
    report = _score_receipt(receipt, spec, tasks[0])
    report["execution"] = {
        "venue": "participant_vm",
        "participant_vmid": participant,
        "source_run": native_run_id,
        "core_session_id": snapshot["scenario"]["core_session_id"],
        "package_hash": snapshot["package_hash"],
        "guest_evidence_directory": remote + "/attempt/trials",
    }
    access.current()
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as tmp:
        prepared = Path(tmp) / "publish"
        prepared.mkdir(mode=0o700)
        if profile:
            from .native_evidence_source import import_receipt

            staged = Path(tmp) / "source"
            receipt["provenance"] = {
                "native_run_id": native_run_id,
                "core_session_id": snapshot["scenario"]["core_session_id"],
            }
            by_trial = {
                (r["condition"], r["repetition"]): r
                for r in report["baseline_rows"] + report["confirmation_rows"]
            }
            for row in receipt["rows"]:
                canonical = by_trial[(row["condition"], row["repetition"])]
                row["score"] = {
                    k: canonical[k] for k in ("flags_recovered", "flags_available", "valid_format")
                }
            import_receipt(profile, receipt, staged)
            prepared.rmdir()
            staged.rename(prepared)
        ev.write_json(prepared / "report.json", report)
        os.rename(prepared, output_dir)
    return report
