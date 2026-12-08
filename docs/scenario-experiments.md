# ScenarioForge scenarios in the WebUI

Both bundled sample presets deploy their fixed ScenarioForge XML and evaluate the resulting lab. To evaluate your own ScenarioForge scenario, use **Experiments → New experiment → ScenarioForge XML or bundle**.

1. In **Lab setup**, select and save the ScenarioForge and participant VM roles.
2. Load scenarios from the ScenarioForge VM. Search by file path or scenario name.
3. Select a named scenario with a saved, resolved Flow chain. Unresolved XML is listed but cannot be selected for evaluation. Saved sequences are recognized from either `FlowState.chain` or `FlowState.chain_ids`, including XML saved by older Preview clients.
4. Review the allowed and excluded target IP addresses/CIDRs, model settings, and trial limits.
5. Create the experiment. This saves a separate copy of the selected XML and freezes the run settings; it does not deploy yet.
6. Choose **Deploy and run**. The existing ScenarioForge CLI workflow deploys the saved XML, exports tasks and verifiers, checks readiness, and runs CAF evaluation.

This initial option uses one repetition with baseline tools `nmap`, `curl`, and `python3`. It clears template trial-reset commands because those may belong to a different scenario. The XML's CORE connection is used for deployment; choosing a CoreVM role does not rewrite that connection. Stop requests take effect at stage/trial boundaries and leave the deployed scenario in place.

## Judge-selected tools and guidance

On **Agent tools and guidance**, load the participant catalog, select a ScenarioForge scenario, and enable the judge. Set the maximum number of tools (1–20) and guidance items (0–12), then choose **Ask judge to select for this configuration**. The judge receives the participant-visible task briefing, available tool descriptions, and short excerpts of available CAF guidance. It returns exact catalog names and IDs with a reason. The proposed choices fill only the active run configuration and remain editable before saving. Resource selection is a single preparation call; it does not change tools during a trial.

The experiment freezes each configuration's actual tool and guidance choices. If you save a judge selection unchanged, its model, limits, choices, and reason are also saved in `inputs/resource-selections.json`. Editing a choice or changing the scenario clears the judge-selection record. Unknown names are rejected; a tool named `msf_search` cannot be selected unless it exists in the participant catalog. The current `msf_run` tool can issue Metasploit search commands. Generated MCP tools must have passed CAF's review before they appear in the participant catalog.

For a comparison, keep the selected base tools and guidance the same in the assisted configurations, then vary only the reviewed generated artifacts selected for each assisted run.

The saved XML is hash-checked before launch. Changes to the original selected file do not change the saved experiment. Run again creates a separate result using the same saved scenario and settings.

## Where XML is found

By default the selector searches these directories on the selected ScenarioForge VM:

- `<scenarioforge repo>/uploads`
- `<scenarioforge repo>/outputs`
- `/tmp/scenarioforge-eval-out/webui-xml`

It also checks the server workflow's configured `scenarioforge.xml`, if present. Configure additional or alternative search roots in the server workflow:

```yaml
monitoring:
  scenarioforge_xml_roots:
    - /opt/scenarioforge/uploads
    - /tmp/scenarioforge-eval-out/webui-xml
    - /srv/demo-scenarios
```

Listing is bounded and skips symbolic links. Search narrows returned scenarios; it does not accept arbitrary file paths from the browser. Access uses the signed-in user's authorized VM scope.

## Generating a scenario first

ScenarioForge-Eval already supports deterministic `.spec.yaml` generation and AI prompt generation. For example:

```yaml
name: ai-demo-01
iterations: 1
seed: 12345
ai:
  prompt: "two routers, three docker hosts, ssh service, and two flag node generators"
  enabled: true
  timeout_s: 480
  retries: 1
```

Run this through ScenarioForge-Eval on the ScenarioForge machine using the configured CORE connection and model:

```bash
uv run scenarioforge-eval demo.spec.yaml --sf-path /opt/scenarioforge \
  --execute --reproduction-mode bundle
```

This command generates and executes the scenario; it is not a generation-only command. The evaluator preserves `scenarioforge-webui.xml`, a convenient XML copy under its output `webui-xml` directory, and a reproduction ZIP. Ensure that output directory is in the selector's search roots. Resolve/save the Flow chain before selecting it for CAF evaluation.

Prompt-driven generation is not reproducible from seed alone; preserve its resulting XML and reproduction package. Generation is currently a ScenarioForge-Eval operation, not a button in the orchestration WebUI.

### Installed catalog exercises

Select the generated ScenarioForge XML for the exercise. The orchestrator's native workflow runs ScenarioForge, checks readiness, and imports its exported tasks and verifiers for CAF. For a local configuration review, record the source IDs for the flag generator, flag-node generator, and vulnerability configuration. Keep hashes of files supplied to the participant so the facilitator can verify which catalog outputs CAF examined. A configuration review establishes findings about the supplied file.

The task editor shows starting facts from the installed ScenarioForge fact collector, including task-specific facts. The run summary reports whether ScenarioForge exported a starter SSH handout or a reward handout when the export provides those indicators.

Reload the participant tool catalog to see each generated package's path, Docker test status, and CAF review state. Local-file packages become selectable after passing fixture tests and approval in CAF. The orchestrator rechecks the selected files on the participant before each trial. Refresh the catalog and create a new experiment after reviewing changed files. Post-run analysis JSON includes the build and test briefs written by the installed CAF scaffold writer under `scaffolding`.

For the Catalog Records portal, copy `examples/catalog-portal/portal_reader.py` and the scenario's `catalog-receipt.json` to the participant. Configure `engine.mcp_server_command` as the participant CAF Python interpreter, the reader path and the receipt path. Select `read_user_export`, `read_risk_register` and `read_nginx_compose`. Add the portal IPv4 address as a single `/32` under `execution.network_policy.allow` and enable `backend.route_allowed_targets`. Before each trial, the evaluator ensures that route uses the participant lab gateway. Each tool fetches from the scenario portal and checks the response against the saved SHA-256. A changed file fails the call.

After a local Fusion run, use `analyze-local` to save the participant's analysis and recommendation briefs together. For example:

```sh
.venv/bin/python -m cyber_agent_flow_orchestrator analyze-local runs/RUN_ID --timeout-seconds 7200
```

The command uses the run's frozen model configuration and guest credential binding. The timeout covers all model calls, including format corrections and acceptance-case generation. Find the analysis in `post-run/analysis.md` and each recommendation in `post-run/scaffolding/<name>/CLAUDE_PROMPT.md`. If acceptance-case validation fails after the report was written, the CLI preserves the preliminary report in `post-run-draft.md`. The [Catalog Records briefs](../examples/catalog-portal/briefs) are the five original recommendations from the verified live-portal run.

## Results and sharing

Results show the exported task prompts, tool settings, model, and collected metrics. Downloads include the captured run bundle, complete scenario XML, and ScenarioForge reproduction ZIP. The reproduction manifest reports any unavailable generated artifacts; see [saved run inputs](run-inputs.md).

For a finished run, choose **Analyze, generate helper & rerun** in Results to run
CAF's post-execution analyst on the collected participant transcript and tool-call
records. CAF generates a concise procedural helper that should be reviewed before
reuse; the collected participant evidence may include released assistance. The
orchestrator freezes the analysis and evidence hashes, pairs the source run's first
condition with its assisted copy, and immediately queues a new experiment against
the same saved scenario and execution settings. The source run is never modified.

For a completed, verified single-task `flags_found` ScenarioForge run, choose
**Results → Analysis & artifacts → Analyze this live run** to prepare a reviewed
artifact study. Open its source record, select **Analyze evidence**, then set
separate proposal counts for playbooks, text-processing tools, Markdown skills
and advisory LoRA suggestions. Choose **Generate and review**, inspect the
validated previews, select the desired artifacts, and **Save runnable experiment**.
Use **Run experiment** to collect one selected-artifact rerun with the source
run's frozen task and execution settings, then **Compare runs** against the
source baseline. The selection shortcut chooses the first X validated candidates in
displayed order; it does not imply a measured quality ranking. The completed
source run and its private verifier are not edited.

The generated Markdown also enters the owner's persistent helper library. Open
**New experiment → Evaluation → Helpers** to inspect its provenance, preview its
content, mark it reviewed, and copy it into a new condition. Selection is explicit;
the library does not automatically expose learned guidance to unrelated trials.
The copied guidance remains editable until the experiment is created and is then
frozen with the rest of the run inputs.

The derived experiment is adaptation/development evidence because its helper was
learned from the source run. Use a different held-out scenario or a preregistered
study for a publishable generalization claim. The generated artifact is Markdown
guidance consumed by CAF; it is not an unreviewed executable MCP tool. Analysis
runs on the participant VM with its frozen provider, endpoint, model and guest API
credential. Update the participant CAF checkout before using this action.

## Review evidence artifacts after a run

Open **Results → Analysis** to see the recorded execution outcome and assistance counts. For a registered read-only Alderbank assessment, open the matching evidence run to review the baseline analysis. **Create artifacts** accepts separate counts for playbooks, text-processing tools, Markdown skills and advisory LoRA suggestions. Zero requests no additional proposals of that type. Review the previews, select the eligible artifacts to enable, name the experiment and choose **Save runnable experiment**.

The saved experiment appears under **Experiments → Evidence experiments**. Open it and choose **Run experiment** to collect fresh baseline and selected-artifact results. The execution venue appears beside the experiment. A participant VM registration uses the registered account's native run, verified suite and mounted evidence. A host registration runs CAF against the local case. Select **Compare runs** on the Experiments page to inspect the results alongside other recorded runs. Drafts, running stages and completed results are visible only in their owner's workspace.

A host operator registers the completed read-only execution once. From the orchestrator checkout, supply the dashboard's runs root, the exact signed-in username, the native experiment ID and trusted case and model locations. The host instance contains the host suite and the frozen participant evidence. The guest evidence path is its mounted participant evidence directory. The guest configuration and CAF checkout must be available to the participant account.

```sh
.venv/bin/python -m cyber_agent_flow_orchestrator register-evidence-run \
  --runs-root "$RUNS_ROOT" --username "$DASHBOARD_USER" --native-run "$RUN_ID" \
  --instance "$HOST_INSTANCE" --config "$HOST_CAF_CONFIG" \
  --guest-instance "$GUEST_EVIDENCE" --guest-config "$GUEST_CAF_CONFIG"
```

Registration checks the native workflow's completed readiness stage, CORE session, scenario identity and package hash. It imports the recorded participant outcomes for analysis. On the execution host, use the model credentials named by the registered configuration. To review a completed standalone host study, supply `--source "$CAF_STUDY_OUTPUT"` with the host instance and configuration and omit the three native/guest options.

## Upload from New experiment

Choose a local XML or ScenarioForge reproduction ZIP and click **Send to ScenarioForge**. Upload uses the selected VM and signed-in user’s access, then invokes ScenarioForge’s own importer. ZIP artifacts are restored and the imported XML appears in the scenario selector. Import does not deploy. The limit is 32 MiB uploaded / 128 MiB expanded. Experiment-results ZIPs are not scenario import packages.

The imported files are stored beneath `<scenarioforge repo>/uploads/caf-upload-<id>/`. Ready scenarios can be selected immediately. For unresolved scenarios, open the imported XML in ScenarioForge, configure the CORE connection, resolve/save the Flow chain, then reload the list. The original uploaded source is preserved in `inputs/uploaded-source.xml` or `inputs/uploaded-source.zip` in the experiment download, alongside the XML used for the run.

### Fixed scenario samples

Choose **Model smoke test** or **Tools vs. added helper** in New experiment. Both presets import their fixed XML/ZIP, prepare a deterministic topology and fresh task secrets using ScenarioForge, deploy to CORE, check readiness, export the evaluation suite, then run CAF. The smoke preset reads a real service token; the helper preset compares baseline tools with the HTTP helper across three paired repetitions.

ScenarioForge, participant and CoreVM roles must all be selected. The ScenarioForge CORE connection must be configured and the participant must have a route to the deployed network. Scenario and evaluation fields are locked for samples; CAF model settings remain configurable.

The XML/ZIP downloads are fixed source packages. Generic import lists their unresolved definition; the named sample preset performs its preparation automatically. The run's final XML, exact prompt, fresh verifier and reproduction artifacts are preserved in Results. Deployment remains in place after execution.

See [demo profile](demo-profile.md) for tasks, tools and metrics. Rebuild packages with `python scripts/build_demo_scenarios.py`.

### CAF and evaluation configuration

XML defines the ScenarioForge lab. CAF's checkout, Python executable, model and default execution settings come from the server runtime YAML, with saved model preferences for the selected participant VM. New experiment shows these effective settings explicitly.

The **Cyber-agent-flow** tab contains model controls that are editable immediately and prefilled from saved experiment defaults. **Pull from VM** optionally replaces the displayed values with the application configuration. **Apply settings** saves changes and requires application-maintenance access. Creating an experiment captures the saved settings without another VM write.

The **Evaluation** tab shows each sample’s locked task ID, prompt template, success criteria and required readiness checks. For a custom scenario, selecting a resolved XML automatically loads `FlowState.evaluation_tasks`; when none are saved, ScenarioForge builds its default from the resolved Flow chain, guides, attack graph, flags and topology. The orchestrator presents a read-only task review with the agent prompt first, a plain-language verification and readiness summary, and expandable criteria, hints, challenge steps and private verifier details. Author or revise the task in ScenarioForge and save the Flow before selecting it here.

Success criteria support exact JSON equality (`json_equals`), required output strings (`contains_all`), or scenario flag node IDs (`flag_nodes`). Flag-node tasks may omit the prompt to use ScenarioForge’s generated prompt. Expected answers are evaluator-only; they are not added to the participant prompt. Enter real scenario targets in custom prompts; the editor does not interpolate addresses. ScenarioForge checks graph references, discovery facts and flag disclosure against the deployed scenario during export.

The effective saved or generated definitions are embedded in a private snapshot of the selected XML. The source scenario is unchanged. Definitions are also saved as `inputs/evaluation-tasks.json`, retained on reruns and included in the run bundle; the reproduction bundle contains the evaluated XML with those tasks.

Custom scenarios can set repetitions, maximum turns, reserved final-answer turns, participant active seconds, tool timeout and context window below the tasks. Reserved final-answer turns count within the maximum and disable tools so CAF can submit a partial JSON flags array before the cap. Their baseline tools remain fixed. Sample tasks, budgets and conditions are locked to preserve the experiment design.

### New experiment tabs

The enlarged modal separates **Experiment** (type), **ScenarioForge** (selected sample XML/bundle downloads or custom scenario import/selection), **Cyber-agent-flow** (effective runtime and model editor), and **Evaluation** (tasks, prompts, success criteria, readiness checks, limits and conditions). Settings persist when switching tabs. Create stays visible, and validation opens the tab containing a field that needs correction. Arrow keys, Home and End navigate the tab bar.

### Optional progressive hints

**New → Evaluation → Provide progressive hints** defaults to on for new experiments and remains editable for scenarios and both fixed samples. It is the single hint policy for every condition, is saved as `execution.provide_progressive_hints`, and is retained on reruns.

With hints enabled, the evaluator can release up to twelve authored coaching entries for the current challenge after the configured number of turns without observed progress, or after an incorrect final answer. A correct final answer stops normally. Assistance consumes the existing turn/time budget. Observed progress means a newly observed declared fact in bounded successful tool output; without fact declarations, it means a new nonempty successful tool output. This is a stall heuristic, not proof of what the model knows.

Both demos prepare three ordered hints in the saved scenario XML. Custom ScenarioForge tasks can include ordered `progressive_hints`; entire guide documents are **not** automatically sent to the agent. ScenarioForge exports these hints only in private `evaluator/task-metadata.json`. Discovery tasks can also use their existing `discoverable_facts`, `evidence`, and prerequisite declarations: the evaluator offers an artifact pointer, evidence guidance, then an explicit fact value. It skips already observed or supplied facts and filters literal verifier answers from assistance. Enabling hints without a usable hint/fact source fails the trial with an explicit error.

The participant receives only released hints, never the private plan or verifier. Results show unassisted/assisted successes, hints released and facts revealed; Progress includes timestamped hint events. Each trial's `assistance.json` records policy version, text, source, trigger, turn, elapsed time, and observed/revealed fact IDs. JSON results and the full run ZIP retain this audit. “Unassisted success” means success without a released hint; it is not a counterfactual estimate of what an assisted trial would have achieved alone.

Deploy the matching orchestrator, evaluator, ScenarioForge, and participant CAF changes before enabling this setting. An older CAF engine remains usable with hints off; enabled execution checks for the between-turn callback and reports an actionable update error if missing.


### Reference documents while writing a prompt

Select a saved scenario in **New → ScenarioForge**. On **Evaluation → Tasks &
trial settings**, use the **Open scenario reference** dropdown beside the task
editor to open the attack graph, participant guide or facilitator guide. Allow
popups for the orchestrator site, or use the fallback link if a popup is blocked.

References reuse saved ScenarioForge exports beside the selected XML and existing
documents in uploaded scenario bundles. Missing documents use ScenarioForge's
`attack-graph` and `guides` CLI exports from a copy of the selected XML. The graph
is visual and offers JSON and, when available, DOT downloads; guides are formatted
and offer HTML or Markdown downloads. Exports do not deploy the scenario or
change your experiment draft. The participant guide helps define the task, while
the facilitator guide includes solutions. Opening a reference does not include
it in the agent's prompt or hints.

Reference documents persist under `outputs/caf-reference-previews/` in the
ScenarioForge checkout, keyed by the selected XML's content, path and scenario.
Opening or reloading a popup reuses the disk cache, including after a service
restart. Concurrent opens share an export lock. If both guides are missing, one
export produces both; an existing guide is never regenerated while exporting the
other. Changing the XML requires reloading the scenario list and selecting its
new revision. Generating a missing guide requires Node.js in the ScenarioForge
APP VM and a ScenarioForge version with these CLI phases. Popup loading/errors
are independent of dashboard refresh.


### Progressive hints

**Provide progressive hints** enables assistance when a task supplies authored
`progressive_hints`, eligible saved Flow hints, or `discoverable_facts`. It does
not invent hints or convert facilitator solutions into hints. ScenarioForge can
inherit public saved Flow hints for flag-collection tasks without an explicit
hint plan. Answer-bearing hints and unresolved templates are excluded.

For custom scenarios, define progressive hints and discovery facts in ScenarioForge.
The orchestrator reviews the resulting task but does not edit it. Hints containing a
known explicit verifier answer are rejected before creation.

With assistance enabled but no usable guidance, a trial runs unassisted rather
than failing. Results record `progressive_hints_available`, the unavailable
reason, released hints/facts, and assisted versus unassisted success. Existing
hints and facts still use the same release policy and verifier-answer protection.

**Turns without progress before a hint** is editable beside the toggle. It
defaults to 2 and must be smaller than **Maximum agent turns**. The saved value
applies to every condition and is preserved for reruns and reports.



The Evaluation tab includes **Max tries before solution**, editable for samples
and custom scenarios (default 6, range 1–1,000). With progressive hints enabled,
a try is an agent turn without new observed progress; observing new evidence or
new successful tool output resets the count. At the limit, the evaluator provides
the **current challenge's procedural walkthrough**, with private answer checks
and verifier values removed before release.
ScenarioForge exports each challenge's guide section separately into private
`challenge_solutions` metadata; unreleased solutions are never uploaded to CAF.
Observed flags advance to the next unsolved challenge and reset its try count.
For older task packages without guide sections, the fallback uses the reviewed
task procedure and hints without the exact verifier answer.

There are up to twelve ordinary coaching entries per challenge and at most one full solution per
challenge. The same policy applies to every condition and is saved for reruns
and in the run summary. Turn and time budgets still apply; a smaller trial budget
may end before the limit is reached. Results distinguish **unassisted**,
**hint-assisted**, and **solution-assisted** passes, and record `solution_provided`,
`solutions_released`, the configured limit and the per-challenge release audit
in `assistance.json`. Incorrect final answers before the limit receive neutral
retry feedback when no intermediate hint is due; this feedback is audited
separately and counts as assistance.


### Judge LLM

Configure the judge on **New → Evaluation → Judge LLM**. It is optional and off
by default unless the server's experiment defaults explicitly enable it. Exact
answer and flag checks can determine success without a judge. Enable **Use an
LLM judge agent** for an additional review of the execution evidence. By default
it uses the participant's provider, endpoint and model; turn off **Use the
participant's provider, endpoint and model** to choose a separate
OpenAI-compatible, Ollama or LiteLLM judge.
Judge turns (default 6), total review time (120 seconds) and output tokens per
call (2,048) are independent of the participant's budgets and saved for reruns.
Existing experiments retain their saved configuration.

The judge runs on the **orchestrator host**, using bounded read-only tools to
inspect collected result, message, tool-event, model-call and assistance files.
It also reads CAF's native transcript, per-tool JSON logs and saved text outputs
under `guest-output/runs/<run_id>/`. When execution logs are present, a verdict
must cite an actual log read; native tool records take priority over summaries.
The review checks tool arguments, observed output, exit codes and errors. It can
page through full saved outputs when a tool record contains only a preview.
Missing execution logs are clearly flagged as limited evidence in Results and
the formatted report. `judge_execution_trace_reviewed`, `judge_evidence_files`
and `judge_evidence_warning` record what was available and read.
It never runs commands or probes live VM state. When the judge is enabled, a
trial passes only when both the judge and the deterministic success criteria
pass. A malformed, unavailable
or timed-out judge produces `judge_error`, with success unverified; it never
silently falls back to passing with the deterministic checker alone.

Results show the verdict and reason, judge time, request count and reported token
usage. `judge.json` in each attempt records the judge prompt, evidence reads,
responses, settings and usage. The formatted experiment report includes judge
reviews. Assistance categories still distinguish answer disclosure from
independent task completion.

The endpoint must be reachable from the host. API credentials live in the
orchestrator process environment, not the participant VM. An administrator can
configure `judge.model.api_key_env` in the host runtime YAML; the WebUI reuses
those credentials only for that configured endpoint and cannot select arbitrary
host secret variables. The guest API key is never copied to the host.

Attack graph and guide buttons appear only on the **Evaluation** tab. References
are exported from the selected saved XML, with a private copy preserving relative
artifact paths. Update ScenarioForge on the APP VM to support custom evaluation
target chains with flag sequencing disabled. Restart the orchestrator after
updating its code so the popup page and API routes are active.

### Rubric tasks and controlled studies

See [Rubric experiments and multi-scenario studies](rubric-experiments.md) for
judge-only tasks without flags, structured criteria, evidence citations, per-trial
lab resets, condition editing, study collections and publication exports.


## Input preflight before deployment

Every launch starts with **Check inputs, model access and VM readiness**. Its
**Stage details and output** dropdown shows a checklist and time for each check:

- Saved task/verification definitions, limits, target scope, local tool catalogs and guidance.
- Judge host API-key variable and a small synthetic JSON-verdict request.
- Participant CAF/Python compatibility and required dependencies.
- Participant's actual guest credential environment and a small synthetic model request, including tool-schema support when tools are selected.
- ScenarioForge checkout, executable Python, service account and configuration access.
- ScenarioForge-to-CORE SSH authentication and gRPC port access using `.scenarioforge.env`.
- CORE runtime/upload permissions and the configured HITL interface.
- Existing VM readiness and cleanup of jobs owned by inactive runs.

A failed required check stops the launch before scenario preparation, deployment
or trial execution. Disabled judges are skipped; time-budget mismatches are
shown as warnings. Model probes use only synthetic prompts, never scenario
solutions or saved transcripts, and return no credential values. They can use a
small number of model tokens. Participant generation probes have a 60-second ceiling; a busy or slow model can block preflight.
The full trial and judge-review budgets are unchanged. Results are saved in
`input-preflight.json` and the workflow journal for review and export.

Actual target services and challenge artifacts can be verified only after the
scenario has been deployed. The existing readiness gate still checks them
before trials. Passing preflight establishes configuration/access readiness;
it does not guarantee a task will be solved or that the model stays available.

Judge preflight and final review honor the configured judge time limit (default 600 seconds). In the progress modal, step 1 has a Judge output dropdown for the synthetic check, and step 9 has one for final and intermediate reviews. Compatible OpenAI and Ollama providers stream responses; servers returning a normal JSON response remain supported. Provider-emitted reasoning is shown when available. Private reference answers may appear in judge output, which remains owner-scoped and is included in the run bundle. The modal refreshes these incremental outputs every five seconds.

### Structured teammate coaching

Scenario-derived tasks freeze the catalogs' ordered low/medium/high coaching.
The evaluator can release up to twelve authored entries for the current challenge
within the configured stall, turn, and solution limits. A live release combines
an evidence-cited monitor observation, when available, with the authored
interpretation, next action, and success signal. The judge does not invent the
technical guidance. After the configured try limit, the facilitator walkthrough
and answer are released as the solution; remaining hints for that challenge are
suppressed.
