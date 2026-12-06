"""Run from the participant CAF checkout, using its installed scaffold writer."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def analyze(source, output, *, brief_only=False):
    import app as caf
    from post_run_analysis import run

    with TemporaryDirectory(prefix="caf-orchestrator-analysis-") as tmp:
        root = Path(tmp)
        previous = caf.RUNS_DIR
        try:
            options = {"include_trial_helper": False, "draft_path": Path(str(output) + ".draft")} if brief_only else {}
            result = run(source, root / "analysis.json", **options)
            writer = getattr(caf, "_create_scaffolding_from_analysis", None)
            if writer is not None:
                caf.RUNS_DIR = str(root)
                writer(result["run_id"], result["analysis"])
                directory = root / result["run_id"] / "scaffolding"
                result["scaffolding"] = {
                    path.parent.name: path.read_text(encoding="utf-8")
                    for path in sorted(directory.glob("*/CLAUDE_PROMPT.md"))
                }
        finally:
            caf.RUNS_DIR = previous
        with os.fdopen(os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            json.dump(result, stream, ensure_ascii=False)


if __name__ == "__main__":
    analyze(Path(sys.argv[1]), Path(sys.argv[2]), brief_only="--brief-only" in sys.argv[3:])
