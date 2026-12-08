"""Owner-scoped source records for live ScenarioForge artifact reviews.

The existing evidence review deliberately accepts only sealed, read-only cases.
Live assessments enter through this separate adapter so that arbitrary native
tools are never misrepresented as case readers.
"""

from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re
import shutil
from uuid import uuid4

from cyber_agent_flow_eval import integration as ev
from cyber_agent_flow_eval.proxmox import authorized_operations
from cyber_agent_flow_eval import reporting
from cyber_agent_flow_eval.runner import verify
from cyber_agent_flow_eval.scenarioforge import load_suite

from .auth import private_file


NATIVE_ID = re.compile(r"scenario-[0-9a-f]{32}\Z")
FLAG_PATTERN = re.compile(r"FLAG\{[^}\r\n]{1,128}\}")
# CAF post_run_analysis._load_input accepts at most 2,000 records.
MAX_TOOL_RECORDS = 2_000
TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,79}\Z")
PLAIN_LABEL = re.compile(r"[A-Za-z][A-Za-z0-9 _-]{0,79}\Z")
GENERATOR_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:/[A-Za-z0-9][A-Za-z0-9_-]*)?\Z")
DESCRIPTIVE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9 _:-]{0,79}\Z")


def _read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("Native experiment input is unavailable")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("Native experiment input is invalid")
    return value


def native_source(workspace, run_id: str) -> dict:
    """Validate a completed owned run and return only nonsecret binding data."""
    if not isinstance(run_id, str) or not NATIVE_ID.fullmatch(run_id):
        raise ValueError("Choose a saved ScenarioForge experiment")
    run = workspace.run_path(run_id)
    from .artifact_reviews import _live_package

    package = _live_package(workspace, run_id)
    workflow = _read(run / "workflow.json")
    post_execution = workflow.get("post_execution") or {}
    if (not package or not workflow.get("scenario_experiment")
            or not isinstance(post_execution, dict)
            or post_execution.get("kind") == "caf-live-artifact-comparison"):
        raise ValueError("Choose a completed live ScenarioForge run with verified readiness")
    tasks, suite = load_suite(run / "suite")
    if (
        suite.get("package_hash") != package or len(tasks) != 1
        or not isinstance(tasks[0], dict)
        or tasks[0].get("verifier", {}).get("type") != "flags_found"
    ):
        raise ValueError("Live artifact review requires one verified flag-recovery task")
    manifest_file = run / "evaluation" / "manifest.json"
    manifest = _read(manifest_file)
    conditions = manifest.get("spec", {}).get("conditions")
    if not isinstance(conditions, list) or not conditions:
        raise ValueError("The native run has no frozen participant condition")
    baseline = next((row for row in conditions if row.get("id") == "baseline"), conditions[0])
    if baseline.get("generated_tools"):
        raise ValueError("The native source already contains generated tools")
    condition_id = baseline.get("id")
    if not isinstance(condition_id, str) or not condition_id:
        raise ValueError("The native baseline condition is invalid")
    schedule = manifest.get("schedule", [])
    planned = [row for row in schedule if row.get("condition_id") == condition_id
               and row.get("task_id") == tasks[0].get("id")]
    if not planned:
        raise ValueError("The native run has no scheduled baseline trial")
    expected = tasks[0]["verifier"].get("expected")
    if (not isinstance(expected, dict) or not expected
            or any(not isinstance(value, str) or not value for value in expected.values())
            or len(set(expected.values())) != len(expected)):
        raise ValueError("The native flag verifier needs distinct flags")
    latest = {row["trial_id"]: row for row in reporting.attempts(run / "evaluation")}
    selected = []
    for row in planned:
        attempt = latest.get(row["trial_id"])
        if not attempt:
            raise ValueError("The native baseline trial is missing")
        relative = Path(attempt["attempt_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("The native baseline attempt path is invalid")
        worker_file = run / "evaluation" / relative / "worker-result.json"
        worker = _read(worker_file)
        status = worker.get("status")
        if status not in {"completed", "timeout", "budget_exceeded"}:
            raise ValueError("The native baseline has no evaluable worker outcome")
        answer = worker.get("final_answer") or ""
        if not isinstance(answer, str):
            raise ValueError("The native baseline answer is invalid")
        score = verify(answer if status == "completed" else "", tasks[0]["verifier"])
        scored = status == "completed" and bool(score["valid_format"])
        selected.append({
            "trial_id": row["trial_id"], "attempt_path": relative.as_posix(),
            "worker_sha256": sha256(worker_file.read_bytes()).hexdigest(),
            "status": status, "scored": scored,
            "flags_recovered": sum(bool(c["passed"]) for c in score["checks"]) if scored else None,
        })
    return {
        "run_id": run_id,
        "package_hash": package,
        "task_id": tasks[0]["id"],
        "flags_available": len(expected),
        "baseline_condition": condition_id,
        "selected_attempts": selected,
        "workflow_sha256": sha256((run / "workflow.json").read_bytes()).hexdigest(),
        "manifest_sha256": sha256(manifest_file.read_bytes()).hexdigest(),
    }


def condition_score(workspace, run_id: str, condition_id: str) -> dict:
    """Official flags_found score, or null if any selected trial is unscored."""
    run = workspace.run_path(run_id)
    tasks, _ = load_suite(run / "suite")
    if len(tasks) != 1 or tasks[0].get("verifier", {}).get("type") != "flags_found":
        raise ValueError("The native run has no single flag verifier")
    expected = tasks[0]["verifier"].get("expected", {})
    if (not isinstance(expected, dict) or not expected
            or any(not isinstance(value, str) or not value for value in expected.values())
            or len(set(expected.values())) != len(expected)):
        raise ValueError("The native flag verifier contains duplicate flags")
    manifest = _read(run / "evaluation" / "manifest.json")
    planned = [row for row in manifest.get("schedule", [])
               if row.get("condition_id") == condition_id and row.get("task_id") == tasks[0]["id"]]
    if not planned:
        raise ValueError("The requested native condition is missing")
    latest = {row["trial_id"]: row for row in reporting.attempts(run / "evaluation")}
    credited = []
    for plan in planned:
        row = latest.get(plan["trial_id"])
        if not row:
            raise ValueError("Native condition trial is missing")
        relative = Path(row["attempt_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Invalid native attempt path")
        worker = _read(run / "evaluation" / relative / "worker-result.json")
        status = worker.get("status")
        answer = worker.get("final_answer") or ""
        if not isinstance(answer, str):
            raise ValueError("Invalid native final answer")
        result = verify(answer if status == "completed" else "", tasks[0]["verifier"])
        if status != "completed" or result.get("valid_format") is not True:
            credited.append(None)
        else:
            credited.append(sum(bool(item["passed"]) for item in result["checks"]))
    count = len(expected)
    return {"flags_recovered": sum(credited) if all(value is not None for value in credited) else None,
            "flags_available": count * len(planned)}


def _baseline_score(binding: dict) -> dict:
    selected = binding["selected_attempts"]
    scores = [row["flags_recovered"] for row in selected if row["scored"]]
    return {"flags_recovered": sum(scores) if len(scores) == len(selected) else None,
            "flags_available": binding["flags_available"] * len(selected)}


def prepare_native(dashboard, access, workspace, run_id, root, key):
    """Register a completed live run without importing private verifier values."""
    binding = native_source(workspace, run_id)
    report = dashboard.run_detail(access, run_id, "results")
    source = root / "source"
    source.mkdir(mode=0o700, exist_ok=True)
    files = {
        "binding.json": json.dumps(binding, sort_keys=True).encode(),
        "report.json": json.dumps({
        "case": binding["task_id"], "metric": "flags_recovered",
        "baseline": _baseline_score(binding),
        "source_run_id": run_id,
        }, sort_keys=True).encode(),
    }
    for name, content in files.items():
        path = source / name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
                raise ValueError("The interrupted live source changed before retry")
        else:
            private_file(path, content)
    from .artifact_reviews import _publish, _now

    _publish(workspace, key, {
        "type": "source", "name": str(report.get("name") or run_id)[:120],
        "profile": {"mode": "live", "native_run": run_id},
        "output": str(source), "package_hash": binding["package_hash"],
        "created": _now(), "provenance": "Native live ScenarioForge assessment",
        "venue": "Participant VM",
    })
    return {"id": key}


def _action_category(tool: str, args) -> str:
    fixed = {"nmap": "network-scan", "arp_scan": "network-scan",
             "netdiscover": "network-scan", "tcpdump": "packet-inspection",
             "tshark": "packet-inspection", "msf_run": "exploit-framework"}
    if tool in fixed:
        return fixed[tool]
    if not tool.startswith("shell") or not isinstance(args, dict):
        return "other-native-tool"
    command = args.get("args", "")
    if not isinstance(command, str):
        return "shell-other"
    for label, pattern in (("network-scan", r"\b(?:nmap|masscan|netdiscover)\b"),
                           ("dns-inspection", r"\b(?:dig|nslookup|host)\b"),
                           ("http-probe", r"\b(?:curl|wget|httpie)\b"),
                           ("file-inspection", r"\b(?:cat|grep|find|ls|strings)\b"),
                           ("script-execution", r"\b(?:python\d*|ruby|perl|bash)\b")):
        if re.search(pattern, command, re.I):
            return label
    return "shell-other"


def _error_category(text: str) -> str:
    value = text.casefold()
    for category, tokens in (
        ("timeout", ("timed out", "timeout")),
        ("permission", ("permission denied", "operation not permitted")),
        ("connection", ("connection refused", "connection reset", "no route to host")),
        ("dns", ("could not resolve", "name or service not known")),
        ("authorization", ("unauthorized", "forbidden")),
    ):
        if any(token in value for token in tokens):
            return category
    return "other" if value else "none"


def _bounded_number(value, *, minimum=0, maximum=100_000_000):
    if type(value) in (int, float) and math.isfinite(value) and minimum <= value <= maximum:
        return value
    return None


def generated_tool_name(candidate: dict) -> str:
    slug = candidate["name"].replace("-", "_")
    digest = sha256(json.dumps(candidate, sort_keys=True).encode()).hexdigest()[:8]
    return f"evidence_{slug[:46]}_{digest}"


def _plain_label(value, literals: set[str], pattern=PLAIN_LABEL):
    if not isinstance(value, str) or len(value) > 80 or not pattern.fullmatch(value):
        return None
    if FLAG_PATTERN.search(value) or any(literal in value for literal in literals):
        return None
    return value


def _public_context(run: Path, binding: dict, literals: set[str]) -> dict:
    """Project only short descriptive fields, never fact values or graph I/O."""
    tasks, snapshot = load_suite(run / "suite")
    if snapshot.get("package_hash") != binding["package_hash"]:
        raise ValueError("Frozen live suite identity changed")
    task = next((row for row in tasks if row.get("id") == binding["task_id"]), None)
    if not task:
        raise ValueError("Frozen live task is unavailable")
    graph = snapshot.get("graph") or {}
    nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
    if not isinstance(nodes, list):
        raise ValueError("Frozen live graph is invalid")
    nodes = nodes[:32]
    indices = {str(node.get("id")): index for index, node in enumerate(nodes, 1)
               if isinstance(node, dict)}
    dependencies = {index: set() for index in indices.values()}
    edges = graph.get("fact_dependencies", []) if isinstance(graph, dict) else []
    if isinstance(edges, list):
        for edge in edges[:64]:
            if isinstance(edge, dict):
                source, target = indices.get(str(edge.get("source"))), indices.get(str(edge.get("target")))
                if source and target and source != target:
                    dependencies[target].add(source)
    objectives = []
    for index, node in enumerate(nodes, 1):
        if not isinstance(node, dict):
            continue
        generator = node.get("generator") if isinstance(node.get("generator"), dict) else {}
        objectives.append({
            "step": index,
            "label": _plain_label(node.get("label"), literals),
            "node_type": _plain_label(node.get("type"), literals),
            "vulnerability_node": node.get("is_vuln") is True,
            "generator_id": _plain_label(generator.get("id"), literals, GENERATOR_ID),
            "generator_name": _plain_label(generator.get("name"), literals, DESCRIPTIVE_NAME),
            "generator_kind": _plain_label(generator.get("kind"), literals),
            "generator_source": _plain_label(generator.get("source"), literals, GENERATOR_ID),
            "prerequisite_steps": sorted(dependencies[index]),
        })
    context = {"task_family": _plain_label(task.get("family"), literals),
               "scenario_name": _plain_label(snapshot.get("scenario", {}).get("name"), literals),
               "objectives": objectives}
    _safe_text(context, literals)
    return context


def collect_projected_evidence(run: Path, binding: dict):
    """Give CAF metadata about real calls without commands, results or answers."""
    run = Path(run)
    for name, expected in (("workflow.json", binding["workflow_sha256"]),
                           ("evaluation/manifest.json", binding["manifest_sha256"])):
        path = run / name
        if path.is_symlink() or sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError("Frozen live experiment inputs changed")
    calls, sources, lines, available = [], [], [], set()
    for selected in binding["selected_attempts"]:
        seen_flags = set()
        relative = Path(selected["attempt_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Invalid frozen attempt path")
        attempt = run / "evaluation" / relative
        worker = attempt / "worker-result.json"
        if worker.is_symlink() or sha256(worker.read_bytes()).hexdigest() != selected["worker_sha256"]:
            raise ValueError("Frozen live participant result changed")
        lines.append(f"Trial {selected['trial_id']}: status={selected['status']}; "
                     f"scored={selected['scored']}; "
                     f"flags_recovered={selected['flags_recovered'] if selected['scored'] else 'unscored'} "
                     f"of {binding['flags_available']}.")
        sources.append({"path": str(worker.relative_to(run)),
                        "sha256": selected["worker_sha256"]})
        for session in sorted((attempt / "guest-output" / "runs").glob("*")):
            meta = session / "metadata.json"
            if meta.is_file() and not meta.is_symlink():
                value = _read(meta)
                names = value.get("available_tools", [])
                if isinstance(names, list):
                    available.update(name for name in names
                                     if isinstance(name, str) and TOOL_NAME.fullmatch(name))
            for path in sorted((session / "tool_calls").glob("*.json")):
                if len(calls) >= MAX_TOOL_RECORDS:
                    raise ValueError("Live tool evidence exceeds the CAF analysis limit of 2,000 calls")
                if path.is_symlink() or path.stat().st_size > 2_000_000:
                    raise ValueError("Live tool evidence is oversized or invalid")
                item = _read(path)
                tool = item.get("tool")
                if not isinstance(tool, str) or not TOOL_NAME.fullmatch(tool):
                    raise ValueError("Invalid native tool evidence")
                result = item.get("result", "")
                stderr = item.get("stderr", "")
                if not isinstance(result, str) or not isinstance(stderr, str):
                    raise ValueError("Invalid native tool output")
                found_flags = set(FLAG_PATTERN.findall(result))
                newly_seen = found_flags - seen_flags
                seen_flags.update(found_flags)
                result_length = _bounded_number(item.get("result_length"))
                calls.append({
                    "trial": selected["trial_id"], "seq": _bounded_number(item.get("seq")),
                    "tool": tool, "action_category": _action_category(tool, item.get("args")),
                    "duration_ms": _bounded_number(item.get("duration_ms")),
                    "exit_code": _bounded_number(item.get("exit_code"), minimum=-255, maximum=255),
                    "result_length": len(result) if result_length is None else result_length,
                    "error_category": _error_category(stderr),
                    "new_flag_like_count": len(newly_seen),
                    "cancelled": bool(item.get("cancelled")),
                })
                sources.append({"path": str(path.relative_to(run)),
                                "sha256": sha256(path.read_bytes()).hexdigest()})
    literals = _private_literals(run)
    public_context = _public_context(run, binding, literals)
    payload = {
        "run_id": "live-" + sha256(binding["run_id"].encode()).hexdigest()[:32],
        "transcript": "Authorized live ScenarioForge flag-recovery assessment. "
                      "Only bounded action categories and outcomes are supplied; "
                      "no raw commands, outputs, targets, credentials, answer keys or solutions.\n"
                      "Public scenario context: " + json.dumps(public_context, sort_keys=True) + "\n"
                      + "\n".join(lines),
        "annotations": "", "tool_calls": calls,
        "metadata": {"available_tools": sorted(available),
                     "public_scenario_context": public_context},
    }
    encoded = json.dumps(payload, allow_nan=False).encode()
    if len(encoded) > 3 * 1024 * 1024:
        raise ValueError("Projected live evidence exceeds the analysis limit")
    return payload, sources


def _binding(source: Path, workspace) -> dict:
    saved = _read(source / "binding.json")
    current = native_source(workspace, saved["run_id"])
    if current != saved:
        raise ValueError("The registered live baseline changed")
    return saved


def _private_literals(run: Path) -> set[str]:
    tasks, snapshot = load_suite(run / "suite")
    task = tasks[0]
    literals = {str(value) for value in task["verifier"]["expected"].values()}
    metadata = (snapshot.get("task_metadata") or {}).get(task["id"], task)
    for key in ("starting_facts", "discoverable_facts"):
        for fact in metadata.get(key, []):
            if not isinstance(fact, dict):
                continue
            label = str(fact.get("artifact", "")).casefold()
            value = fact.get("value")
            if (isinstance(value, str) and len(value) >= 8
                    and any(token in label for token in ("credential", "password", "api", "token", "secret"))):
                literals.add(value)
    return literals


def _safe_text(value, literals: set[str]):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    if FLAG_PATTERN.search(text) or any(literal in text for literal in literals):
        raise ValueError("Generated analysis or artifact contains private task material")


def inspect(record: dict, workspace) -> dict:
    """Review-page projection; never returns private execution evidence."""
    root = Path(record["output"])
    if record["type"] == "source":
        binding = _binding(root, workspace)
        return {"case": binding["task_id"], "package_hash": binding["package_hash"],
                "baseline": _baseline_score(binding), "analysis": [], "analysis_complete": False,
                "candidates": []}
    if record["type"] == "review":
        binding = _binding(Path(record["source_output"]), workspace)
        review = _read(root / "review.json")
        rows = []
        for item in review.get("candidates", []):
            candidate = _read(root / "candidates" / item["id"] / "candidate.json") if item["status"] in {"validated", "advisory"} else None
            rows.append({"id": item["id"], "kind": item["kind"], "name": candidate.get("name", item["id"]) if candidate else item["id"],
                         "description": candidate.get("description", "") if candidate else item.get("reason", ""),
                         "preview": (candidate.get("markdown") or json.dumps({k: candidate[k] for k in ("operation", "keyword") if k in candidate})) if candidate else "",
                         "status": item["status"], "eligible": item["status"] == "validated" and item["kind"] != "lora_suggestion",
                         "rank": item.get("rank")})
        return {"case": binding["task_id"], "package_hash": binding["package_hash"],
                "baseline": _baseline_score(binding),
                "analysis": [_read(root / "analysis.json")["analysis"]],
                "analysis_complete": True, "candidates": rows}
    if record["type"] == "result":
        native_id = record["native_run_id"]
        native_run = workspace.run_path(native_id)
        journal = _read(native_run / "workflow.json")
        lineage = journal.get("post_execution") or {}
        if not isinstance(lineage, dict):
            raise ValueError("Invalid assisted run lineage")
        source_binding = _binding(Path(record["source_output"]), workspace)
        baseline = _baseline_score(source_binding)
        confirmation = {"flags_recovered": None, "flags_available": baseline["flags_available"]}
        if journal.get("status") in {"completed", "completed_with_errors"}:
            try:
                assisted = lineage["assisted_condition"]
                confirmation = condition_score(workspace, native_id, assisted)
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return {"native_run_id": native_id,
                "source_run_id": source_binding["run_id"],
                "status": journal.get("status"),
                "root_tool_parity": lineage.get("root_tool_parity"),
                "mcp_launcher_source": lineage.get("mcp_launcher_source"),
                "baseline": baseline, "confirmation": confirmation}
    return {}


def analyze_source(access, workspace, source_record, review_dir: Path):
    """Use CAF's model on a metadata-only projection of the frozen live trace."""
    source = Path(source_record["output"])
    binding = _binding(source, workspace)
    from .post_execution import analyze

    result = analyze(access, workspace.path.parent, binding["run_id"],
                     projected_binding=binding)
    _safe_text(result, _private_literals(workspace.run_path(binding["run_id"])))
    review_dir.mkdir(mode=0o700)
    private_file(review_dir / "analysis.json", json.dumps(result, ensure_ascii=False, allow_nan=False).encode())
    private_file(review_dir / "review.json", json.dumps({"version": 1, "candidates": []}).encode())
    return binding


def _author_remote(access, workspace, binding, kind, index, analysis, previous):
    """Ask CAF on the selected participant VM to author and test one candidate."""
    record = _read(workspace.run_path(binding["run_id"]) / "workflow.json")
    runtime = record["runtime"]
    backend = runtime["backend"]
    participant = backend["participant_vmid"]
    access.require_vm(participant)
    model = runtime["model"]
    keys = ("provider", "url", "name", "api_key_env", "ssl_verify")
    if any(key not in model for key in keys):
        raise ValueError("The frozen participant model is incomplete")
    seconds = int(runtime.get("artifact_generation", {}).get("wall_seconds", 900))
    if not 1 <= seconds <= 3_600:
        raise ValueError("Artifact generation timeout is invalid")
    limits = {key: runtime["execution"][key] for key in
              ("max_turns", "context_window", "tool_timeout")}
    limits["wall_seconds"] = seconds
    request = {"kind": kind, "index": index, "analysis": analysis,
               "model": {key: model[key] for key in keys}, "limits": limits,
               "previous": previous}
    token = uuid4().hex
    remote = backend["workspace"].rstrip("/") + "/live-artifact-" + token
    # GuestAgent.mkdir reserves the user-owned writable area at /attempt;
    # the parent UUID directory is root-owned and deliberately read-only.
    input_file, output_file, script_file = (remote + "/attempt/" + name for name in
                                            ("request.json", "result.json", "author.py"))
    agent = ev.GuestAgent(backend)
    unit = "caf-eval-hook-" + token
    source = Path(__file__).with_name("live_artifact_guest.py").read_bytes()
    try:
        with authorized_operations(access.qm):
            agent.call(participant, "mkdir", path=remote, user=backend["user"], timeout=60)
            try:
                agent.put(participant, script_file, source)
                agent.put(participant, input_file, json.dumps(request, allow_nan=False).encode())
                result = agent.call(
                    participant, "hook", timeout=seconds + 90, unit=unit, seconds=seconds + 30,
                    argv=[runtime["engine"]["python"], script_file, input_file, output_file],
                    user=backend["user"], cwd=runtime["engine"]["path"],
                    environment_file=backend.get("environment_file"),
                )
                try:
                    if result["exitcode"]:
                        raise ValueError("CAF model author or artifact validation failed")
                    candidate = json.loads(agent.get(participant, output_file))
                finally:
                    agent.call(participant, "unlink", path=result["log_path"])
            finally:
                try:
                    agent.call(participant, "stop", unit=unit, timeout=30)
                except Exception:
                    pass
                # The author can leave private intermediate proposal files on
                # an error. Remove only this UUID workspace.
                cleanup = (
                    "import pathlib,re,shutil,sys; "
                    "candidate=pathlib.Path(sys.argv[1]); "
                    "assert not candidate.is_symlink(); "
                    "root=candidate.resolve(); "
                    "base=pathlib.Path(sys.argv[2]).resolve(); "
                    "assert root.parent==base and re.fullmatch(r'live-artifact-[0-9a-f]{32}',root.name); "
                    "shutil.rmtree(root) if root.exists() else None; "
                    "assert not root.exists()"
                )
                cleaned = agent.call(participant, "hook", timeout=45,
                    unit="caf-eval-hook-clean-" + token, seconds=30,
                    argv=[runtime["engine"]["python"], "-c", cleanup,
                          remote, backend["workspace"]], cwd=runtime["engine"]["path"])
                try:
                    if cleaned["exitcode"]:
                        raise ValueError("Guest artifact workspace cleanup failed")
                finally:
                    agent.call(participant, "unlink", path=cleaned["log_path"])
    except Exception:
        # Guest errors and model output can contain participant data.
        raise ValueError("CAF artifact author or guest cleanup failed") from None
    if not isinstance(candidate, dict) or set(candidate) != {"candidate", "validation", "generated_tool_name"}:
        raise ValueError("CAF returned an invalid candidate receipt")
    return candidate


def generate_candidates(access, workspace, source_record, review_dir, counts, *, copy_analysis=None):
    if (not isinstance(counts, dict) or set(counts) - {"playbook", "skill", "tool", "lora_suggestion"}
            or any(type(value) is not int or not 0 <= value <= 12 for value in counts.values())
            or sum(counts.values()) > 12):
        raise ValueError("Choose at most twelve candidate proposals")
    binding = _binding(Path(source_record["output"]), workspace)
    run = workspace.run_path(binding["run_id"])
    literals = _private_literals(run)
    if copy_analysis is None:
        analyze_source(access, workspace, source_record, review_dir)
    else:
        review_dir.mkdir(mode=0o700)
        shutil.copy2(Path(copy_analysis) / "analysis.json", review_dir / "analysis.json")
        private_file(review_dir / "review.json", json.dumps({"version": 1, "candidates": []}).encode())
    analysis = _read(review_dir / "analysis.json")["analysis"]
    _safe_text(analysis, literals)
    rows = []
    order = ("playbook", "skill", "tool", "lora_suggestion")
    for kind in order:
        previous = []
        for index in range(1, counts.get(kind, 0) + 1):
            key = f"{kind}-{index:03d}"
            failures = []
            for attempt in range(1, 4):
                try:
                    generated = _author_remote(access, workspace, binding, kind, index, analysis, previous)
                    candidate = generated["candidate"]
                    validation = generated["validation"]
                    if (not isinstance(candidate, dict) or candidate.get("kind") != kind
                            or not isinstance(validation, dict) or validation.get("status") != "passed"):
                        raise ValueError("CAF returned an invalid candidate")
                    _safe_text(candidate, literals)
                    if kind == "tool" and not isinstance(generated["generated_tool_name"], str):
                        raise ValueError("CAF did not name the generated tool")
                    folder = review_dir / "candidates" / key
                    folder.mkdir(parents=True, mode=0o700)
                    private_file(folder / "candidate.json", json.dumps(candidate, sort_keys=True, ensure_ascii=False).encode())
                    private_file(folder / "validation.json", json.dumps(validation, sort_keys=True).encode())
                    if kind == "tool":
                        private_file(folder / "tool-name.json", json.dumps(generated["generated_tool_name"]).encode())
                    previous.append({"name": candidate["name"], "description": candidate["description"]})
                    rows.append({"id": key, "kind": kind, "status": "validated" if kind != "lora_suggestion" else "advisory",
                                 "rank": len(rows) + 1, "candidate_sha256": sha256((folder / "candidate.json").read_bytes()).hexdigest(),
                                 "validation_sha256": sha256((folder / "validation.json").read_bytes()).hexdigest()})
                    break
                except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
                    failures.append(type(exc).__name__)
            else:
                rows.append({"id": key, "kind": kind, "status": "rejected",
                             "reason": "CAF proposal or validation failed in three attempts"})
    private_file(review_dir / "review.json", json.dumps({"version": 1, "candidates": rows}, sort_keys=True).encode(), replace=True)
    return binding


def save_selection(workspace, source_record, review_dir, enabled, name, experiment_dir):
    if (not isinstance(enabled, list) or len(enabled) > 12
            or any(not isinstance(item, str) for item in enabled)
            or len(enabled) != len(set(enabled))):
        raise ValueError("Choose distinct validated artifacts")
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ValueError("Name the runnable experiment")
    binding = _binding(Path(source_record["output"]), workspace)
    review = _read(Path(review_dir) / "review.json")
    eligible = {row["id"]: row for row in review["candidates"] if row["status"] == "validated"}
    if set(enabled) - set(eligible):
        raise ValueError("Only validated runnable artifacts may be selected")
    if sum(eligible[key]["kind"] == "tool" for key in enabled) > 3:
        raise ValueError("Select at most three generated text tools")
    literals = _private_literals(workspace.run_path(binding["run_id"]))
    experiment_dir.mkdir(mode=0o700)
    copied = []
    selected_tool_names = set()
    for key in enabled:
        record = eligible[key]
        source = Path(review_dir) / "candidates" / key
        candidate_file = source / "candidate.json"
        validation_file = source / "validation.json"
        if (sha256(candidate_file.read_bytes()).hexdigest() != record["candidate_sha256"]
                or sha256(validation_file.read_bytes()).hexdigest() != record["validation_sha256"]):
            raise ValueError("Selected artifact changed after CAF validation")
        candidate = _read(candidate_file)
        validation = _read(validation_file)
        if candidate.get("kind") != record["kind"] or validation.get("status") != "passed":
            raise ValueError("Selected artifact failed its validation receipt")
        _safe_text(candidate, literals)
        destination = experiment_dir / "artifacts" / key
        destination.mkdir(parents=True, mode=0o700)
        shutil.copy2(candidate_file, destination / "candidate.json")
        shutil.copy2(validation_file, destination / "validation.json")
        tool_name = None
        if record["kind"] == "tool":
            tool_name = json.loads((source / "tool-name.json").read_text())
            if not isinstance(tool_name, str) or tool_name != generated_tool_name(candidate):
                raise ValueError("Generated tool has an invalid MCP name")
            if tool_name in selected_tool_names:
                raise ValueError("Select distinct generated tools")
            selected_tool_names.add(tool_name)
            shutil.copy2(source / "tool-name.json", destination / "tool-name.json")
        copied.append({"id": key, "kind": record["kind"], "candidate_sha256": record["candidate_sha256"],
                       "validation_sha256": record["validation_sha256"], "tool_name": tool_name})
    spec = {"version": 1, "name": name.strip(), "source_run_id": binding["run_id"],
            "package_hash": binding["package_hash"], "source_binding_sha256":
            sha256((Path(source_record["output"]) / "binding.json").read_bytes()).hexdigest(),
            "review_sha256": sha256((Path(review_dir) / "review.json").read_bytes()).hexdigest(),
            "enabled": copied}
    private_file(experiment_dir / "experiment.json", json.dumps(spec, sort_keys=True).encode())
    return spec
