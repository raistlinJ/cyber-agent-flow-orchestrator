# Private-reference artifact analysis

For a finished local Fusion workflow, run:

```sh
.venv/bin/cyber-agent-flow-orchestrator analyze-local /path/to/run \
  --with-ground-truth \
  --ground-truth-file /path/to/optional-operator-note.md \
  --analysis-engine /path/to/cyber-agent-flow
```

`--with-ground-truth` asks CAF Eval to assemble a bounded private reference from the frozen task rubric, ScenarioForge challenge solutions, saved final or intermediate criterion findings, and recorded trial status. Additional operator files are optional. The reference is sent only to a host-side CAF analysis process. Its temporary input is deleted after the process finishes; the participant VM receives no private reference. The saved `post-run/` directory contains the analysis, recommendation briefs, and source names/digests. The job runs in brief-only mode and does not produce a participant trial helper.

The host analysis defaults to the workflow's configured judge model, then its participant model if no judge model exists. `--analysis-provider`, `--analysis-url`, `--analysis-model`, `--analysis-api-key-env`, and `--analysis-no-verify-tls` can override those settings for this job.

Without these options, `analyze-local` retains its existing participant-visible analysis path. The quick **Analyze, generate helper & rerun** flow also continues to use participant-visible evidence. Review generated files and Docker results before enabling an artifact, then evaluate it on fresh scenario variants for a blind comparison.
