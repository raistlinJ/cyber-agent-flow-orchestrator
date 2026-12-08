---
name: scenarioforge-caf-comparison
description: Build and deploy a real flagged ScenarioForge Flow, run a profiled CAF baseline through CAF Eval and CAF Orchestrator, review matching generated artifacts, repeat the assisted run twice, and report a charted comparison. Use for live ScenarioForge to CAF artifact studies.
---

# ScenarioForge to CAF artifact comparison

Use this workflow when the outcome must be recovery of real flags from a live ScenarioForge exercise. The deliverable is one baseline run, two independent runs using **different combinations** of promising reviewed artifacts, and a report with graphs and trial-level evidence. Work only within the authorized lab and target scope. Keep private flags, solutions, and facilitator guides out of the participant's files and prompt.

## 1. Build a solvable Flow

1. Check the current ScenarioForge, CAF, CAF Eval, and CAF Orchestrator checkouts and deployed versions. Record commit IDs, model/provider/endpoint, CORE session, and authorized scope. Preserve existing runs and unrelated work. Before replacing an occupied CORE session, establish that replacement is authorized.
2. In ScenarioForge, select real installed flag generators, flag-node generators, and any needed vulnerabilities. Build the requested topology and challenge dependency chain in **Flow**. Resolve the chain and inspect its saved assignments, generated artifacts, flag values, attack graph, and participant/facilitator guides. Each challenge must have a distinct actual flag and a reachable way to obtain it; a scaffold or synthetic answer does not count.
3. Audit every first step and independent branch for required inputs. Put otherwise undiscoverable initial addresses, subnets, credentials, and keys in concrete `starting_facts` or mark appropriate generator runtime inputs `flow_supply_when_first: true`. Inputs earned from a prior challenge must stay out of starting facts and appear only in that challenge's evidence. Check the participant guide and evaluation briefing for leaks and missing facts.
4. Run catalog checks for the selected generators and vulnerabilities, preview the plan, and inspect the evaluation scaffold/rubric. Verify that each flag objective and progressive hint maps to the intended step. Use a Solutions Script or a real reference solve to show that all flags can be recovered in order. Do not treat a readiness pass alone as proof of solvability.
5. Save the scenario XML, Flow artifacts, task definition, facilitator and participant guides, and a manifest of source hashes. For a CLI-created three-step Flow, see [ScenarioForge's CLI workflow](../../../scenarioforge/docs/CLI_EXECUTION_DEEP_DIVE.md) in the sibling checkout; for WebUI-authored Flows, use its saved XML with embedded `PlanPreview` and `FlowState`.

## 2. Deploy and freeze the evaluation package

Deploy the saved XML to the intended CORE host and export a fresh evaluation package with passing readiness. CLI example, from the ScenarioForge checkout:

```bash
python -m scenarioforge.cli execute \
  --xml /absolute/path/to/scenario.xml --scenario 'Scenario Name' \
  --evaluation-export --evaluation-tasks /absolute/path/to/reviewed-tasks.json \
  --suite-id scenario-study-v1 --evaluation-output-dir /absolute/path/to/package
```

Omit `--evaluation-tasks` only after verifying the saved automatic task scaffold. The WebUI Reports evaluation ZIP is an equivalent source. Inspect `EVALUATION_PACKAGE_JSON`, readiness, participant tasks, private rubric/flags, starting facts, and package hash. Keep the private package in evaluator-controlled storage. A stale export or changed XML needs a new deployment/export. See [ScenarioForge evaluation export](../../../scenarioforge/docs/EVALUATION_EXPORT.md) for the package contract.

## 3. Freeze the profile and run the baseline

1. Choose one of the ten profiles in [guidance-profiles.md](../../docs/guidance-profiles.md). Record its level and exact runtime values: final judge, intermediate review, progressive hints, stall threshold, solution threshold, judge model and endpoint, turn/time budgets, and progress review limits. Record whether pre-run judge resource selection is enabled and its tool/guidance limits. **Most guided** enables it at 8 tools and 3 guidance items, plus final judge and intermediate review, progressive hints after 3 stalled turns, and solution eligibility after 7 tries without progress. Keep this profile identical across all three runs.
2. Configure the same participant model/provider/endpoint, target scope, system prompt, and CAF source for the study. If the profile enables pre-run resource selection, ask the configured judge once using the participant-visible scenario briefing and current approved participant inventory. Review exact tool names, guidance IDs, limits, and reason; reject unavailable names or private answers. Freeze that selected base in all three runs. Add reviewed generated-artifact combinations only to the assisted runs. CAF Eval owns execution policy and private scoring; Orchestrator manages ScenarioForge deployment, package collection, CAF/Eval trials, logs, and exports. Use Orchestrator `plan` before `run`; inspect the resolved config and evaluation manifest. The [Orchestrator README](../../README.md) documents `plan`, `run`, `status`, `results`, and `export`.
   ```bash
   .venv/bin/cyber-agent-flow-orchestrator plan /absolute/path/to/workflow.yaml
   .venv/bin/cyber-agent-flow-orchestrator run /absolute/path/to/workflow.yaml \
     --output /absolute/path/to/runs/baseline
   .venv/bin/cyber-agent-flow-orchestrator results /absolute/path/to/runs/baseline
   ```
3. Run the **unassisted** baseline to terminal status. Give the participant and final judge their full configured time. Save the run directory and export, including answer, per-flag verdicts, judge criterion evidence, tool calls, errors, timings, hints/solutions, and source hashes. A workflow marked completed can still contain an unsolved task; record both statuses.

## 4. Generate and select CAF artifacts

1. In CAF, analyze the completed baseline evidence. Save the analysis and explicit acceptance cases in each recommendation's test brief. A useful artifact should address a specific observed bottleneck in a later workflow, not merely resemble the recommendation's name.
2. Generate candidate playbooks, documents, skills, or MCP tools with the configured model endpoint. For each candidate, connect its source recommendation and expected inputs/outputs to the actual files. Inspect generated code and manifests; reject hardcoded private flags, hidden facts, or behavior outside the authorized scope.
3. Validate MCP files and manifest, build the CAF Docker test image if needed, run fixture tests, inspect full test output, and test the intended acceptance cases. Example from CAF: `venv/bin/python gen-tool_tests.py build`, then `venv/bin/python gen-tool_tests.py run TOOL_FOLDER` and `show TOOL_FOLDER`. Validate playbooks/documents with their respective CAF controls. A passing substitute artifact does **not** complete a different recommendation.
4. Review and approve only candidates whose tested behavior matches the recommendation. Confirm each approved fingerprint is available to the participant catalog or guidance selector. Rank the most promising **reviewed** artifacts using baseline evidence and test results; record why they should help, their hashes, approval and test status, and any recommendations still pending. Define two distinct, plausible artifact combinations **before** seeing either assisted result. They may share a strong candidate, but each must differ by at least one selected artifact. Generated output alone is not participant availability. See [CAF generated artifacts](../../../cyber-agent-flow/docs/generated-artifacts.md).

## 5. Run two artifact combinations

Use the first frozen combination for **assisted run 1** and the second for **assisted run 2**. For example, compare a tested MCP tool plus its usage guide with that tool plus a complementary reviewed playbook; use combinations justified by the actual baseline bottleneck. Start each as a separate trial with a distinct run ID and output directory. Reset/redeploy the managed CORE exercise and require fresh readiness before each trial; use an additional reset hook for state outside ScenarioForge's managed deployment. Confirm the reset did not change the XML, task, flag answers, participant model, scope, profile, budgets, or CAF source. Record the exact artifact names, hashes, and enabled catalog/guidance for each condition. The only intended condition difference from baseline is its selected artifact combination.

Orchestrator's Results → **Analysis & artifacts** can create a selected-artifact rerun from a verified source run; a single **Run experiment** produces one rerun. Save and run a second experiment from the same source with the other reviewed combination and frozen settings. For a multi-condition experiment, use Orchestrator's **Tools & conditions** and CAF Eval's per-trial reset. Do not use the quick Markdown-helper action as evidence that a recommended MCP tool was implemented. Record the tool invocations and outputs to show whether the participant actually used each artifact. If a run fails before evaluation, preserve the failure and its denominator; do not relabel it as an unsolved challenge.

## 6. Compare and report

Export all three runs. For each, show the exact recovered flag count and per-challenge verdict, final judge score and criterion findings, verification status, hint and solution releases, elapsed time, participant tool calls/failures, and artifact use. Separate facts observed by the participant from flags credited by the evaluator. Mark missing judge results **unverified**, never as success or failure. Include deployment/reset/readiness evidence and configuration/hash equality checks.

Produce a standalone Markdown summary and detail report plus at least two labeled graphs: (a) verified flags recovered per challenge/run, and (b) elapsed time and tool calls by run. Add hints/solutions and judge score plots when recorded. Label baseline, combination 1, and combination 2; list each combination's artifacts beside the graphs and show denominators, units, and missing data. Orchestrator's `export RUN --destination DIR` supplies `dataset.jsonl`, `dataset.csv`, `experiment-summary.md`, `experiment-summary.html`, and `experiment-charts.svg` for each run. For cross-run charts, use the frozen dataset/summary values; the Studies page can also export standalone HTML graphs and Markdown + SVG for compatible saved experiments. With one trial per distinct combination, report descriptive outcomes, not repeatability or a significance claim. An observed difference between the combinations cannot isolate the effect of any one artifact when several selections differ. State which recommendations remain pending and whether either combination improved verified flag recovery or only efficiency.

## Completion checks

- Three actual live trials: one baseline and two independently reset runs with distinct, recorded artifact combinations.
- All results tied to the same real flagged ScenarioForge Flow and private task/rubric definition, with fresh per-trial readiness and the same model, profile, scope, and budgets.
- Selected artifacts match their recommendations, passed relevant validation and Docker fixtures, and were reviewed before use.
- Report contains graphs, summary, per-run details, source locations, and explicit unknowns/failures.
