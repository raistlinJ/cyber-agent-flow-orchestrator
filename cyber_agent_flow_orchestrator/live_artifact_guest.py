"""CAF-side author job for a projected live ScenarioForge assessment.

The orchestrator transfers this script and a projected analysis to the selected
participant VM. No verifier, raw command, tool output or reference solution is
sent to the author model.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args(argv)
    job = json.loads(options.input.read_text(encoding="utf-8"))
    if not isinstance(job, dict) or set(job) != {
        "kind", "index", "analysis", "model", "limits", "previous"
    }:
        raise ValueError("Invalid projected live author request")
    if job["kind"] not in {"playbook", "skill", "tool", "lora_suggestion"}:
        raise ValueError("Unknown artifact kind")
    if type(job["index"]) is not int or job["index"] < 1:
        raise ValueError("Invalid artifact index")
    from evidence_artifacts import load_candidate, save_candidate, validate_candidate
    from evidence_worker import propose_candidate
    from evidence_server import tool_name

    proposal_dir = options.output.parent / "proposal"
    package = options.output.parent / "candidate"
    try:
        proposal = propose_candidate(
            job["kind"], job["analysis"], proposal_dir,
            job["model"], job["limits"], index=job["index"],
            previous=job["previous"], backend="model", assessment_mode="live",
        )
        candidate = validate_candidate(job["kind"], proposal)
        validation = save_candidate(package, candidate)
        if validation.get("status") != "passed" or load_candidate(package) != candidate:
            raise ValueError("CAF candidate failed validated round trip")
        result = {"candidate": candidate, "validation": validation,
                  "generated_tool_name": tool_name(candidate) if job["kind"] == "tool" else None}
        options.output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    finally:
        shutil.rmtree(proposal_dir, ignore_errors=True)
        shutil.rmtree(package, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
