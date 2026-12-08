# Evaluation guidance profiles

These profiles give long ScenarioForge trials ten repeatable levels of assistance. They change the evaluator's judge and hint settings. Keep the scenario, model, tool catalog, target scope, and execution budget fixed when comparing levels.

| Level | Profile | Final judge | Progressive hints | Hint after stalled turns | Solution after tries without progress | Intermediate judge review |
| --- | --- | --- | --- | ---: | ---: | --- |
| 1 | Baseline | Off | Off | — | — | Off |
| 2 | Scored | On | Off | — | — | Off |
| 3 | Late coaching | On | On | 12 | 30 | Off |
| 4 | Light coaching | On | On | 10 | 24 | Off |
| 5 | Moderate coaching | On | On | 8 | 18 | Off |
| 6 | Steady coaching | On | On | 6 | 14 | Off |
| 7 | Reviewed coaching | On | On | 5 | 12 | On |
| 8 | Active review | On | On | 4 | 10 | On |
| 9 | High guidance | On | On | 3 | 8 | On |
| 10 | **Most guided** | **On** | **On** | **3** | **7** | **On** |

The final judge scores the completed trial. With intermediate review enabled, a separate judge checks bounded execution evidence during the trial and supplies progress observations to the hint policy. A stall is a turn without newly observed progress; evidence that satisfies a new rubric criterion resets the counter. Hint and solution thresholds make assistance eligible when the current challenge has suitable private material. They do not guarantee a release on that exact turn.

Level 1 requires a task with a non-judge verifier. Scenario1 uses judge verification, so use levels 2–10 for it. These thresholds assume a 120-turn trial; keep `execution.hint_stalled_turns` below `execution.max_turns` when adapting them to shorter runs.

## Applying a profile

Set the listed values in the run's `runtime.yaml` before starting a new run. `Final judge` maps to `judge.enabled`, `Progressive hints` to `execution.provide_progressive_hints`, and `Intermediate judge review` to `judge.monitor_progress`. The two numeric columns map to `execution.hint_stalled_turns` and `execution.max_tries_before_solution`.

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

Keep the judge's model, endpoint, credentials, and final review limit configured in the run. `progress_max_checks: 128` allows one intermediate review per turn of a 120-turn trial. The monitor requires a task rubric; Scenario1 has one. Check the saved evaluation manifest and assistance record after launch to confirm the selected profile took effect.
