"""Account-owned human review and saved experiments for immutable CAF evidence runs."""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading

from .auth import private_file
from .case_artifact_study import add_review_command as add_command
from .workspaces import Workspace, private_directory

KINDS = {"playbook", "tool", "skill", "lora_suggestion"}
KEY = re.compile(r"evidence-[a-f0-9]{32}")
TOKEN = re.compile(r"[a-f0-9]{32}")


def _now():
    return datetime.now(timezone.utc).isoformat()


def _home(workspace):
    return private_directory(workspace.path / "evidence-studies")


def _entry(workspace, key):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("Invalid evidence experiment ID")
    root = _home(workspace) / key
    if root.is_symlink():
        raise ValueError("Invalid evidence experiment directory")
    return root


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Evidence record unavailable")
    return json.loads(path.read_text())


def _record(workspace, key):
    return _read(_entry(workspace, key) / "record.json")


def _write(path, data):
    if path.is_symlink():
        raise ValueError("Invalid evidence record")
    private_file(path, json.dumps(data, allow_nan=False).encode(), replace=path.exists())


def _publish(workspace, key, data):
    root = _entry(workspace, key)
    root.mkdir(mode=0o700, exist_ok=True)
    _write(root / "record.json", data)


def _all(workspace):
    for entry in sorted(_home(workspace).iterdir()):
        if KEY.fullmatch(entry.name) and not entry.is_symlink() and (entry / "record.json").is_file():
            yield entry.name, _record(workspace, entry.name)


def comparison_runs(workspace, *, with_names=False):
    """Return only completed, operator-registered or generated runs for this owner."""
    completed = {}
    for key, data in _all(workspace):
        # Live sources are compared through their native evaluator runs. Their
        # compact review report is not an evidence-study comparison report.
        if data.get("profile", {}).get("mode") == "live":
            continue
        if data["type"] in ("source", "result"):
            output = Path(data["output"])
            if (output / "report.json").is_file():
                completed[key] = (output, data["name"]) if with_names else output
    return completed


def _caf(profile, *args):
    config = Path(profile["config"])
    if hashlib.sha256(config.read_bytes()).hexdigest() != profile["config_sha256"]:
        raise ValueError("The registered model configuration changed. Register the source again.")
    process = subprocess.run([profile["python"], profile["review_entry"], *map(str, args)],
                             capture_output=True, text=True, check=False)
    if process.returncode:
        # Worker errors can contain participant data, platform paths or endpoint credentials.
        raise ValueError("CAF could not complete this stage. Check the registered case, model access and CAF version.")
    try:
        result = json.loads(process.stdout)
    except (TypeError, ValueError) as exc:
        raise ValueError("CAF returned an unreadable review result") from exc
    if not isinstance(result, dict):
        raise ValueError("CAF returned an invalid review result")
    return result


def register(args):
    workspace = Workspace(args.runs_root, args.username)
    engine = args.engine.resolve(strict=True)
    config = args.config.resolve(strict=True)
    instance = args.instance.resolve(strict=True)
    python = args.engine_python or engine / "venv/bin/python"
    profile = {"review_entry": str((engine / "evidence_review.py").resolve(strict=True)),
               "python": str(python.absolute()), "instance": str(instance),
               "config": str(config), "config_sha256": hashlib.sha256(config.read_bytes()).hexdigest()}
    from cyber_agent_flow_eval.scenarioforge import load_suite
    _, snapshot = load_suite(instance / "host/suite")
    package_hash = snapshot["package_hash"]
    if any((args.native_run, args.guest_instance, args.guest_config)):
        if not all((args.native_run, args.guest_instance, args.guest_config)):
            raise ValueError("Supply the native run, guest instance and guest config together")
        for value in (args.guest_instance, args.guest_config):
            if not Path(value).is_absolute() or ".." in Path(value).parts or any(ord(c) < 32 for c in value):
                raise ValueError("Guest paths must be absolute")
        if _live_package(workspace, args.native_run) != package_hash:
            raise ValueError("The native execution lacks a matching verified CORE package")
        profile.update(native_run=args.native_run, guest_instance=args.guest_instance, guest_config=args.guest_config)
    if args.source:
        source = args.source.resolve(strict=True)
        provenance = "Registered CAF evidence study"
    elif args.native_run:
        from .native_evidence_source import import_completed
        import_key = hashlib.sha256(json.dumps([profile, package_hash], sort_keys=True).encode()).hexdigest()
        import_root = private_directory(_home(workspace) / ("native-" + import_key))
        source = import_root / "source"
        with (import_root / ".import.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (source / "report.json").is_file():
                import_completed(workspace, profile, args.native_run, source)
        provenance = "Native CAF execution"
    else:
        raise ValueError("Supply a completed CAF source or a registered native execution")
    inspected = _caf(profile, "inspect", source)
    if package_hash != inspected["package_hash"]:
        raise ValueError("The registered case differs from the completed run")
    seed = json.dumps([str(source), profile], sort_keys=True).encode()
    key = "evidence-" + hashlib.sha256(seed).hexdigest()[:32]
    record = {"type": "source", "name": str(args.name or args.native_run or source.name)[:120], "profile": profile,
              "output": str(source), "package_hash": package_hash, "created": _now(), "provenance": provenance,
              "venue": "Participant VM" if args.native_run else "CAF host"}
    _publish(workspace, key, record)
    return {"id": key, "name": record["name"]}


def _live_package(workspace, run_id):
    """Validate identity at execution time, including historical readiness freshness."""
    from cyber_agent_flow_eval.scenarioforge import load_suite, require_ready
    try:
        run = workspace.run_path(run_id)
        journal = _read(run / "workflow.json")
        readiness = journal.get("progress_steps", {}).get("readiness", {})
        if (journal.get("status") not in {"completed", "completed_with_errors"} or
                readiness.get("status") != "completed"):
            return None
        _, snapshot = load_suite(run / "suite")
        at = datetime.fromisoformat(readiness["ended_at"])
        require_ready(snapshot, journal["workflow"]["max_readiness_age_seconds"], now=at)
        return snapshot["package_hash"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _native(dashboard, access, workspace, run_id):
    report = dashboard.run_detail(access, run_id, "results")
    status = report["workflow"].get("recorded_status")
    if status not in {"completed", "completed_with_errors", "failed", "interrupted", "cancelled"}:
        raise ValueError("Wait for execution to finish before reviewing results")
    rows = (report.get("evaluation") or {}).get("attempts") or []
    verified = [row["verified_success"] for row in rows if isinstance(row.get("verified_success"), bool)]
    analysis = [f"{len(rows)} recorded trial attempts. " +
                (f"The evaluator verified success in {sum(verified)} of {len(verified)} scored attempts."
                 if verified else "The evaluator did not record a verified success outcome.")]
    for field, label in [("hints_released", "hints released"), ("solutions_released", "solutions released")]:
        counts = [r[field] for r in rows if type(r.get(field)) is int]
        if counts:
            analysis.append(f"{sum(counts)} {label} across {len(counts)} recorded attempts.")
    package = _live_package(workspace, run_id)
    sources = [{"id": key, "name": r["name"], "provenance": r.get("provenance", "Registered CAF evidence study")} for key, r in _all(workspace)
               if package and r["type"] == "source" and r.get("package_hash") == package
               and r["profile"].get("native_run") == run_id]
    try:
        from .live_artifact_review import native_source
        native_source(workspace, run_id)
        can_prepare_live = True
    except (OSError, ValueError, KeyError, TypeError):
        can_prepare_live = False
    return {"mode": "native", "name": run_id, "analysis": analysis,
            "sources": sources, "can_prepare_live": can_prepare_live}


def _public(key, data):
    return {"id": key, **{k: data[k] for k in ("name", "type", "created", "parent", "source", "base", "enabled", "venue", "provenance", "operation") if k in data}}


def _validate_counts(counts):
    if (not isinstance(counts, dict) or set(counts) - KINDS or
            any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("Choose nonnegative counts for supported artifact types")


def _record_type(workspace, key, kinds):
    record = _record(workspace, key)
    if record["type"] not in kinds:
        raise ValueError("This action requires a different record type")
    return record


def _source(workspace, data):
    return data if data["type"] == "source" else _record_type(workspace, data["source"], {"source"})


def _lease(workspace):
    handle = (_home(workspace) / ".job.lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def _job(workspace, key, *, check=True):
    path = _entry(workspace, key) / "job.json"
    data = _read(path)
    if check and data["status"] == "working":
        handle = _lease(workspace)
        if handle:
            try:
                data = _read(path)
                if data["status"] == "working":
                    data.update(status="interrupted", error="The service stopped before completion. Retry this stage.")
                    _write(path, data)
            finally:
                handle.close()
    return {k: v for k, v in data.items() if k != "request"}


def _start(workspace, request, execute):
    token = request.get("request_id")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("Invalid action request ID")
    key = "evidence-" + token
    root = _entry(workspace, key)
    path = root / "job.json"
    handle = _lease(workspace)
    if path.exists():
        saved = _read(path)
        if saved["request"] != request:
            if handle:
                handle.close()
            raise ValueError("Request ID already belongs to a different action")
        if not handle or saved["status"] == "complete":
            if handle:
                handle.close()
            return {"job_id": key}
    if not handle:
        raise ValueError("Another evidence action is in progress for this account")
    try:
        if not path.exists() and root.exists():
            raise ValueError("Request ID already belongs to a different record")
        root.mkdir(mode=0o700, exist_ok=True)
        envelope = {"id": key, "action": request["action"], "status": "working", "created": _now(), "request": request}
        _write(path, envelope)
        def work():
            try:
                value = {"id": key} if (root / "record.json").is_file() else execute(root, key)
                _write(path, dict(envelope, status="complete", result=value))
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                detail = str(exc) if isinstance(exc, ValueError) else "Check the registered inputs and worker availability."
                _write(path, dict(envelope, status="failed", error=detail))
            finally:
                handle.close()
        threading.Thread(target=work, daemon=True, name="evidence-review").start()
    except BaseException:
        handle.close()
        raise
    return {"job_id": key}


def dispatch(dashboard, access, action, data):
    fields = {"list": set(), "native": {"run_id"}, "prepare-native": {"run_id", "request_id"},
              "open": {"id"}, "job": {"id"}, "retry": {"id"},
              "generate": {"id", "counts", "request_id"}, "save": {"id", "enabled", "name", "request_id"},
              "run": {"id", "request_id"}, "analyze": {"id", "request_id"}}
    if action not in fields or not isinstance(data, dict) or set(data) != fields[action]:
        raise ValueError("Invalid artifact review request")
    workspace = dashboard.workspace(access)
    if action == "list":
        records = [_public(key, d) for key, d in _all(workspace)]
        jobs = []
        for entry in _home(workspace).glob("evidence-*/job.json"):
            if KEY.fullmatch(entry.parent.name) and not entry.parent.is_symlink():
                job = _job(workspace, entry.parent.name)
                if job["status"] != "complete":
                    jobs.append(job)
        return {"items": sorted(records, key=lambda r: r["created"], reverse=True), "jobs": jobs}
    if action == "native":
        return _native(dashboard, access, workspace, data["run_id"])
    if action == "prepare-native":
        from .live_artifact_review import prepare_native

        def execute(root, new_key):
            return prepare_native(dashboard, access, workspace, data["run_id"], root, new_key)

        return _start(workspace, dict(data, action=action), execute)
    key = data["id"]
    if action == "job":
        return _job(workspace, key)
    if action == "retry":
        job = _job(workspace, key)
        if job["status"] not in ("interrupted", "failed"):
            raise ValueError("Only a failed or interrupted stage can be retried")
        saved = _read(_entry(workspace, key) / "job.json")["request"].copy()
        operation = saved.pop("action")
        if operation not in {"prepare-native", "analyze", "generate", "save", "run"}:
            raise ValueError("Invalid saved action")
        return dispatch(dashboard, access, operation, saved)
    entry = _entry(workspace, key)
    record = _record(workspace, key)
    source = _source(workspace, record)
    profile = source["profile"]
    venue = source.get("venue", "CAF host")
    if profile.get("mode") == "live":
        return _dispatch_live(dashboard, access, workspace, action, data,
                              key, entry, record, source)
    arguments = ("--instance", profile["instance"], "--config", profile["config"])
    if action == "open":
        if record["type"] in ("source", "result"):
            view = _caf(profile, "inspect", record["output"])
        elif record["type"] == "review":
            view = _caf(profile, "show-review", entry / "review")
        else:
            view = {}
        return {"item": _public(key, record), "view": view}
    if action in ("analyze", "generate"):
        reuse_analysis = action == "generate" and record.get("operation") == "analyze"
        if record["type"] not in ("source", "result") and not reuse_analysis:
            raise ValueError("Open a completed evidence source or an analysis to create a review")
        base_id = record["base"] if reuse_analysis else key
        baseline = _record_type(workspace, base_id, {"source", "result"})
        if action == "generate":
            _validate_counts(data["counts"])
        def execute(root, new_key):
            if reuse_analysis and not (root / "review").exists():
                shutil.copytree(entry / "review", root / "review")
            args = [action, baseline["output"], *arguments, "--review", root / "review"]
            if action == "generate":
                args.extend(["--counts", json.dumps(data["counts"])])
            _caf(profile, *args)
            item = {"type": "review", "venue": venue, "operation": action, "name": source["name"] + " review", "source": record.get("source", key), "parent": key, "base": base_id, "created": _now()}
            _publish(workspace, new_key, item)
            return {"id": new_key}
    elif action == "save":
        _record_type(workspace, key, {"review"})
        name, enabled = data["name"], data["enabled"]
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise ValueError("Give the experiment a name of up to 120 characters")
        if (not isinstance(enabled, list) or not all(isinstance(x, str) for x in enabled) or
                len(set(enabled)) != len(enabled)):
            raise ValueError("Choose distinct artifact IDs")
        def execute(root, new_key):
            _caf(profile, "save", entry / "review", "--enabled", json.dumps(enabled),
                 "--experiment", root / "experiment", "--name", name.strip())
            _publish(workspace, new_key, {"type": "experiment", "venue": venue, "name": name.strip(), "source": record["source"],
                                          "parent": key, "enabled": enabled, "created": _now()})
            return {"id": new_key}
    else:
        _record_type(workspace, key, {"experiment"})
        def execute(root, new_key):
            out = root / "output"
            if profile.get("native_run"):
                if _live_package(workspace, profile["native_run"]) != source["package_hash"]:
                    raise ValueError("The registered CORE package identity changed")
                from .participant_evidence import run_on_participant
                run_on_participant(access, workspace, profile["native_run"], entry / "experiment",
                                   profile["guest_instance"], profile["guest_config"], out, profile=profile)
            else:
                _caf(profile, "run", entry / "experiment", *arguments, "--output", out)
            _publish(workspace, new_key, {"type": "result", "venue": venue, "provenance": venue + " comparison", "name": record["name"] + " results",
                                          "source": record["source"], "parent": key, "output": str(out),
                                          "package_hash": source["package_hash"], "created": _now()})
            return {"id": new_key}
    return _start(workspace, dict(data, action=action), execute)


def _dispatch_live(dashboard, access, workspace, action, data, key, entry, record, source):
    """Route a verified native assessment through the live CAF adapter."""
    from . import live_artifact_review as live

    if action == "open":
        return {"item": _public(key, record), "view": live.inspect(record, workspace)}
    if action in {"analyze", "generate"}:
        reuse_analysis = action == "generate" and record.get("operation") == "analyze"
        if record["type"] != "source" and not reuse_analysis:
            raise ValueError("Open the completed live source or its analysis")
        if action == "generate":
            _validate_counts(data["counts"])
        source_id = key if record["type"] == "source" else record["source"]
        def execute(root, new_key):
            review_dir = root / "review"
            if review_dir.is_symlink():
                raise ValueError("Invalid live review directory")
            if review_dir.exists():
                shutil.rmtree(review_dir)
            if action == "analyze":
                live.analyze_source(access, workspace, source, review_dir)
            else:
                live.generate_candidates(access, workspace, source, review_dir, data["counts"],
                    copy_analysis=Path(record["output"]) if reuse_analysis else None)
            _publish(workspace, new_key, {
                "type": "review", "operation": action, "name": source["name"] + " review",
                "source": source_id, "parent": key, "base": source_id,
                "source_output": source["output"], "output": str(review_dir),
                "created": _now(), "venue": "Participant VM",
            })
            return {"id": new_key}
    elif action == "save":
        _record_type(workspace, key, {"review"})
        def execute(root, new_key):
            experiment_dir = root / "experiment"
            if experiment_dir.is_symlink():
                raise ValueError("Invalid live experiment directory")
            if experiment_dir.exists():
                shutil.rmtree(experiment_dir)
            spec = live.save_selection(workspace, source, Path(record["output"]),
                                       data["enabled"], data["name"], experiment_dir)
            _publish(workspace, new_key, {
                "type": "experiment", "name": spec["name"], "source": record["source"],
                "parent": key, "enabled": [item["id"] for item in spec["enabled"]],
                "output": str(experiment_dir), "source_output": source["output"],
                "created": _now(), "venue": "Participant VM",
            })
            return {"id": new_key}
    elif action == "run":
        _record_type(workspace, key, {"experiment"})
        def execute(root, new_key):
            created = dashboard.scenarios.create_artifact_assisted(
                access, source["profile"]["native_run"], data["request_id"],
                Path(record["output"]), record["source"], source["package_hash"])
            launch_id = hashlib.sha256(("live-artifact-launch:" + data["request_id"]).encode()).hexdigest()[:32]
            launched = dashboard.scenarios.run_saved(access, created["run_id"], launch_id)
            _publish(workspace, new_key, {
                "type": "result", "name": record["name"] + " results",
                "source": record["source"], "parent": key,
                "native_run_id": launched["run_id"], "output": str(root),
                "source_output": source["output"], "package_hash": source["package_hash"],
                "created": _now(), "venue": "Participant VM",
            })
            return {"id": new_key}
    else:
        raise ValueError("Unsupported live artifact review action")
    return _start(workspace, dict(data, action=action), execute)
