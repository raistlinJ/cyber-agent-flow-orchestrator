"""Post-execution CAF analysis and generation of derived assisted experiments."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from cyber_agent_flow_eval import integration as ev
from cyber_agent_flow_eval.proxmox import authorized_operations

from .auth import private_file
from .samples import SampleRequestError
from .workspaces import Workspace


MAX_EVIDENCE_BYTES = 3 * 1024 * 1024
MAX_TRIALS = 12


def _latest_attempts(evaluation: Path) -> list[Path]:
    attempts = []
    for trial in sorted((evaluation / "trials").glob("trial-*")):
        candidates = sorted(
            (path for path in trial.glob("attempt-*") if path.is_dir()),
            key=lambda path: path.name,
        )
        if candidates:
            attempts.append(candidates[-1])
    # Errors, failures and partial results carry the most useful repair signal.
    def priority(path):
        try:
            result = ev.read_json(path / "evaluation.json")
            outcome = str((result.get("judge") or {}).get("outcome") or "").lower()
        except (FileNotFoundError, ValueError, TypeError):
            outcome = "error"
        return ({"error": 0, "fail": 1, "failed": 1, "partial": 2}.get(outcome, 3), path.name)
    return sorted(attempts, key=priority)[:MAX_TRIALS]


def collect_participant_evidence(run: Path) -> tuple[dict, list[dict]]:
    """Collect only evidence visible to the participant agent."""
    transcripts, annotations, calls, sources = [], [], [], []
    available_tools = set()
    total = 0
    for attempt in _latest_attempts(run / "evaluation"):
        roots = sorted((attempt / "guest-output" / "runs").glob("*/transcript.md"))
        if not roots:
            continue
        transcript_path = roots[-1]
        session = transcript_path.parent
        transcript = transcript_path.read_text(errors="replace")
        block = f"\n\n# Trial evidence: {attempt.parent.name} / {attempt.name}\n\n{transcript}"
        if total + len(block.encode()) > MAX_EVIDENCE_BYTES:
            break
        transcripts.append(block)
        total += len(block.encode())
        sources.append({"path": str(transcript_path.relative_to(run)),
                        "sha256": hashlib.sha256(transcript_path.read_bytes()).hexdigest()})
        annotation_path = session / "annotations.jsonl"
        if annotation_path.is_file() and not annotation_path.is_symlink():
            text = annotation_path.read_text(errors="replace")
            if total + len(text.encode()) <= MAX_EVIDENCE_BYTES:
                annotations.append(text)
                total += len(text.encode())
                sources.append({"path": str(annotation_path.relative_to(run)),
                                "sha256": hashlib.sha256(annotation_path.read_bytes()).hexdigest()})
        metadata_path = session / "metadata.json"
        if metadata_path.is_file() and not metadata_path.is_symlink():
            try:
                metadata = ev.read_json(metadata_path)
                available_tools.update(str(name) for name in metadata.get("available_tools", []) if name)
            except (ValueError, TypeError):
                pass
        for path in sorted((session / "tool_calls").glob("*.json")):
            if path.is_symlink() or len(calls) >= 2_000:
                continue
            try:
                record = ev.read_json(path)
            except (ValueError, TypeError):
                continue
            if not isinstance(record, dict):
                continue
            record = {key: record.get(key) for key in (
                "seq", "timestamp", "tool", "args", "duration_ms", "exit_code",
                "result", "stderr", "graceful_stop", "cancelled"
            )}
            record["trial"] = attempt.parent.name
            encoded = json.dumps(record).encode()
            if total + len(encoded) > MAX_EVIDENCE_BYTES:
                break
            calls.append(record)
            total += len(encoded)
            sources.append({"path": str(path.relative_to(run)),
                            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    if not transcripts:
        raise SampleRequestError("No collected CAF transcript is available for post-execution analysis")
    payload = {
        "run_id": "post-" + uuid.uuid4().hex,
        "transcript": "".join(transcripts),
        "annotations": "\n".join(annotations),
        "tool_calls": calls,
        "metadata": {"available_tools": sorted(available_tools)},
    }
    return payload, sources


def analyze(access, root, run_id, progress=lambda step, message: None, *, projected_binding=None):
    """Run CAF's headless analyzer inside the participant VM."""
    if not isinstance(run_id, str) or not re.fullmatch(r"scenario-[0-9a-f]{32}", run_id):
        raise SampleRequestError("Choose a saved scenario experiment")
    workspace = Workspace(root, access.username)
    run = workspace.run_path(run_id)
    record = ev.read_json(run / "workflow.json")
    if not record.get("scenario_experiment") or record.get("status") not in {
        "completed", "completed_with_errors", "failed", "interrupted", "cancelled"
    }:
        raise SampleRequestError("Post-execution analysis requires a finished scenario experiment")
    progress(1, "Selecting participant-visible transcripts and tool evidence")
    if projected_binding is None:
        payload, sources = collect_participant_evidence(run)
    else:
        from .live_artifact_review import collect_projected_evidence
        payload, sources = collect_projected_evidence(run, projected_binding)
    runtime = record["runtime"]
    access.require_vm(runtime["backend"]["participant_vmid"])
    with authorized_operations(access.qm):
        return _analyze_guest(runtime, run_id, payload, sources, progress, redact_errors=projected_binding is not None)


def _analyze_guest(runtime, run_id, payload, sources, progress, *, timeout=3600, draft_path=None, redact_errors=False):
    model = deepcopy(runtime["model"])
    required = ("provider", "name", "url", "ssl_verify")
    if any(key not in model for key in required):
        raise SampleRequestError("The frozen participant model is incomplete; URL, model, TLS setting and credential binding are required")
    payload["model"] = {key: model[key] for key in required}
    payload["model"]["api_key_env"] = model.get("api_key_env", "")
    content = json.dumps(payload, separators=(",", ":")).encode()
    if len(content) > 4 * 1024 * 1024:
        raise SampleRequestError("Participant evidence exceeds the post-analysis input limit")

    backend = runtime["backend"]
    vmid = backend["participant_vmid"]
    token = uuid.uuid4().hex
    remote_root = backend["workspace"].rstrip("/") + "/post-analysis-" + token
    input_path = remote_root + "/attempt/input.json"
    output_path = remote_root + "/attempt/output.json"
    unit = "caf-eval-hook-" + token
    agent = ev.GuestAgent(backend)
    progress(2, f"Preparing CAF analysis workspace on participant VM {vmid}")
    agent.call(vmid, "mkdir", path=remote_root, user=backend["user"], timeout=60)
    try:
        agent.put(vmid, input_path, content)
        progress(3, "CAF is analyzing the completed transcript and tool use")
        command = [runtime["engine"]["python"], "-B", "-c",
                   Path(__file__).with_name("guest_post_analysis.py").read_text(),
                   input_path, output_path]
        if draft_path is not None:
            command.append("--brief-only")
        try:
            result = agent.call(vmid, "hook", timeout=timeout + 45, unit=unit,
                seconds=timeout, argv=command, user=backend["user"], cwd=runtime["engine"]["path"],
                environment_file=backend.get("environment_file"))
            try:
                log = agent.get(vmid, result["log_path"]).decode(errors="replace")
            finally:
                agent.call(vmid, "unlink", path=result["log_path"])
            if result["exitcode"]:
                if redact_errors:
                    raise SampleRequestError("CAF post-run analysis failed")
                raise SampleRequestError("CAF post-run analysis failed: " + (log[-2000:] or "no command output"))
            progress(4, "Collecting the analysis and recommendation briefs" if draft_path is not None
                     else "Collecting and validating the generated helper")
            analysis = json.loads(agent.get(vmid, output_path))
        finally:
            try:
                agent.call(vmid, "stop", unit=unit, timeout=30)
            except Exception:
                pass
    except Exception:
        if draft_path is not None:
            try:
                draft = agent.get(vmid, output_path + ".draft")
            except (OSError, ValueError, RuntimeError):
                draft = None
            if draft:
                private_file(draft_path, draft, replace=True)
        raise
    finally:
        for path in (input_path, output_path, output_path + ".draft"):
            try:
                agent.call(vmid, "unlink", path=path)
            except Exception:
                pass
    if not isinstance(analysis, dict) or analysis.get("version") != 1:
        raise SampleRequestError("CAF returned an invalid post-run analysis result")
    helper = analysis.get("helper")
    if draft_path is None and (not isinstance(helper, str) or not 40 <= len(helper) <= 16_000):
        raise SampleRequestError("CAF did not generate a usable helper")
    analysis["evidence"] = sources
    analysis["source_run_id"] = run_id
    analysis["created_at"] = datetime.now(timezone.utc).isoformat()
    return analysis


def _development_references(run, additional_files=()):
    """Read frozen evaluator references on the host, outside participant inputs."""
    attempts = _latest_attempts(run / "evaluation")
    if len(attempts) + len(additional_files) > 8:
        raise ValueError("Choose at most eight private reference files or trials")
    artifacts = [ev.development_reference(run / "evaluation", attempt) for attempt in attempts]
    for supplied in additional_files:
        source = Path(supplied).expanduser()
        if source.is_symlink():
            raise ValueError("Ground truth must be a regular text file up to 64 KiB")
        path = source.resolve(strict=True)
        if not path.is_file() or path.stat().st_size > 64 * 1024:
            raise ValueError("Ground truth must be a regular text file up to 64 KiB")
        artifacts.append({"name": path.name, "content": path.read_text(encoding="utf-8")})
    if sum(len(item["content"].encode("utf-8")) for item in artifacts) > 128 * 1024:
        raise ValueError("Ground truth exceeds the 128 KiB analysis limit")
    return artifacts


def _analyze_host(runtime, run_id, payload, sources, progress, *, timeout, engine_path=None, model_override=None):
    """Keep private references on the host during artifact-development analysis."""
    model = dict(runtime.get("judge", {}).get("model") or runtime["model"])
    model.update({key: value for key, value in (model_override or {}).items() if value is not None})
    required = ("provider", "name", "url", "ssl_verify")
    if any(key not in model for key in required):
        raise ValueError("The frozen analysis model configuration is incomplete")
    payload["model"] = {key: model[key] for key in required}
    payload["model"]["api_key_env"] = model.get("api_key_env", "")
    root = Path(engine_path or Path(__file__).resolve().parents[2] / "cyber-agent-flow").expanduser().resolve()
    python = next((candidate for candidate in (root / "venv/bin/python", root / ".venv/bin/python")
                   if candidate.is_file()), None)
    if python is None or not (root / "post_run_analysis.py").is_file():
        raise ValueError("Choose an updated host CAF checkout for private analysis")
    progress(2, "Preparing host-only development analysis")
    with tempfile.TemporaryDirectory(prefix="caf-private-analysis-") as temporary:
        source, output = Path(temporary) / "input.json", Path(temporary) / "output.json"
        private_file(source, json.dumps(payload, ensure_ascii=False).encode())
        command = [str(python), "-B", "-c", Path(__file__).with_name("guest_post_analysis.py").read_text(),
                   str(source), str(output), "--brief-only"]
        progress(3, "Comparing saved execution with private references on the host")
        try:
            result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise SampleRequestError("Host private analysis exceeded its configured time limit") from None
        if result.returncode:
            raise SampleRequestError("Host private analysis failed; inspect the host model configuration")
        analysis = json.loads(output.read_text())
    if not isinstance(analysis, dict) or analysis.get("version") != 1 or "helper" in analysis:
        raise SampleRequestError("CAF returned an invalid private development analysis")
    analysis["evidence"] = sources
    analysis["source_run_id"] = run_id
    analysis["created_at"] = datetime.now(timezone.utc).isoformat()
    return analysis


def analyze_local(run, timeout=3600, *, include_ground_truth=False, ground_truth_files=(), analysis_engine=None,
                  analysis_model=None):
    """Analyze a trusted local Fusion run and publish its briefs together."""
    import tempfile
    import yaml

    if type(timeout) is not int or timeout <= 0:
        raise ValueError("Analysis timeout must be a positive number of seconds")
    run = Path(run).resolve(strict=True)
    record = ev.read_json(run / "workflow.json")
    if record["status"] not in {"completed", "completed_with_errors"}:
        raise ValueError("Choose a finished local workflow")
    runtime = yaml.safe_load((run / "runtime.yaml").read_text())
    if runtime["backend"]["type"] != "fusion":
        raise ValueError("Local analysis requires a Fusion workflow")
    destination = run / "post-run"
    with ev.lease(run / ".post-analysis.lock"):
        if destination.exists():
            raise FileExistsError(f"Analysis already saved at {destination}")
        payload, sources = collect_participant_evidence(run)
        if include_ground_truth or ground_truth_files:
            payload["ground_truth_artifacts"] = _development_references(run, ground_truth_files)
            result = _analyze_host(runtime, run.name, payload, sources,
                lambda _, msg: print(msg, flush=True), timeout=timeout,
                engine_path=analysis_engine, model_override=analysis_model)
        else:
            result = _analyze_guest(runtime, run.name, payload, sources,
                lambda _, msg: print(msg, flush=True), timeout=timeout, draft_path=run / "post-run-draft.md")
        with tempfile.TemporaryDirectory(dir=run) as temporary:
            staging = Path(temporary) / "post-run"
            private_file(staging / "analysis.json", json.dumps(result, indent=2).encode())
            private_file(staging / "analysis.md", result["analysis"].encode())
            for name, brief in result.get("scaffolding", {}).items():
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or not isinstance(brief, str):
                    raise ValueError("Invalid CAF recommendation brief")
                private_file(staging / "scaffolding" / name / "CLAUDE_PROMPT.md", brief.encode())
            staging.rename(destination)
    return destination
