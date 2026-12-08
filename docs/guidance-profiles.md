# Evaluation guidance profiles

These profiles give long ScenarioForge trials ten repeatable levels of assistance. They set the evaluator's judge and hint policy and, at higher levels, a pre-run judge choice of tools and CAF guidance. Keep the scenario, participant model, target scope, and execution budget fixed when comparing levels. Record the exact selected resources because they may differ between profiles.

| Level | Profile | Final judge | Progressive hints | Hint after stalled turns | Solution after tries without progress | Intermediate judge review | Pre-run resource selection (max tools / guidance) |
| --- | --- | --- | --- | ---: | ---: | --- | --- |
| 1 | Baseline | Off | Off | — | — | Off | Off |
| 2 | Scored | On | Off | — | — | Off | Off |
| 3 | Late coaching | On | On | 12 | 30 | Off | Off |
| 4 | Light coaching | On | On | 10 | 24 | Off | Off |
| 5 | Moderate coaching | On | On | 8 | 18 | Off | Off |
| 6 | Steady coaching | On | On | 6 | 14 | Off | Off |
| 7 | Reviewed coaching | On | On | 5 | 12 | On | On (5 / 1) |
| 8 | Active review | On | On | 4 | 10 | On | On (6 / 2) |
| 9 | High guidance | On | On | 3 | 8 | On | On (7 / 3) |
| 10 | **Most guided** | **On** | **On** | **3** | **7** | **On** | **On (8 / 3)** |

The final judge scores the completed trial. With intermediate review enabled, a separate judge checks bounded execution evidence during the trial and supplies progress observations to the hint policy. A stall is a turn without newly observed progress; evidence that satisfies a new rubric criterion resets the counter. Hint and solution thresholds make assistance eligible when the current challenge has suitable private material. They do not guarantee a release on that exact turn.

Level 1 requires a task with a non-judge verifier. Scenario1 uses judge verification, so use levels 2–10 for it. These thresholds assume a 120-turn trial; keep `execution.hint_stalled_turns` below `execution.max_turns` when adapting them to shorter runs.

## Applying a profile

Set the listed values in the run's `runtime.yaml` before starting a new run. `Final judge` maps to `judge.enabled`, `Progressive hints` to `execution.provide_progressive_hints`, and `Intermediate judge review` to `judge.monitor_progress`. The two numeric columns map to `execution.hint_stalled_turns` and `execution.max_tries_before_solution`.

Pre-run resource selection is an Orchestrator preparation step, not a `runtime.yaml` judge field. In **New experiment → Agent tools and guidance**, load the participant catalog, select the saved ScenarioForge scenario, set the table's limits, and choose **Ask judge to select for this configuration**. The judge uses the current participant-visible tasks, available tool descriptions, and CAF guidance excerpts. Review the choices, then save the experiment. The selected names are frozen in its condition and, if unchanged, the reason, limits, model, and scenario ID are saved in `inputs/resource-selections.json`. For a CLI workflow, call CAF Eval's `select_resources` with the same public briefing and inventory, validate the exact names against the frozen catalog, then put those names and copied guidance files in the condition before `plan` and `run`. Never enable an unavailable or unreviewed generated artifact. The judge selection call does not run during a trial.

For an artifact comparison under one profile, make one pre-run selection and use that same base catalog and guidance in all three runs. Add a different reviewed generated-artifact combination to each assisted run; record those additions separately from the profile selection.

For a 120-turn **Most guided** run, use:

```yaml
execution:
  provide_progressive_hints: true
  hint_stalled_turns: 3
  max_tries_before_solution: 7
judge:
  enabled: true
  monitor_progress: true
  progress_timeout_seconds: 600
  progress_max_checks: 128
```

For **Most guided**, also select resources before launch with limits of 8 tools and 3 guidance items. Keep the judge's model, endpoint, credentials, and final review limit configured in the run. `progress_max_checks: 128` allows one intermediate review per turn of a 120-turn trial. The monitor requires a task rubric; Scenario1 has one. Check the saved evaluation manifest, resource selection, and assistance record after launch to confirm the selected profile took effect.
