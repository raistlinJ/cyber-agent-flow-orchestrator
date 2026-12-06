# Flag recovery and playbook transfer

For exercises generated from installed flag generators, flag-node generators, and vulnerability entries, use the [native scenario workflow](scenario-experiments.md#installed-catalog-exercises).

## Sealed case-file test fixture

The `case-artifact-study` example uses Alderbank, a synthetic case-file handoff fixture. Its participant reader opens the case notes with the exact first flag from the ticket. CAF scores submitted flags, analyzes evidence from baseline sessions, generates configured artifacts and reruns the same instance to measure their effect.

From the orchestrator checkout, preview the study and then run it in a new directory. The preview validates the study without making model calls.

```sh
instance=../scenarioforge/outputs/scenarios-alderbank-case-handoff
config=../cyber-agent-flow/configs/evidence-study.json
.venv/bin/python -m cyber_agent_flow_orchestrator case-artifact-study "$instance" --config "$config" --plan
.venv/bin/python -m cyber_agent_flow_orchestrator case-artifact-study "$instance" --config "$config" --output runs/sealed-artifacts
```

Set `candidates` to the number of proposals of each type. Supported keys are `playbook`, `skill`, `tool` and `lora_suggestion`. Playbooks and skills provide Markdown guidance. Tools perform tested operations on case evidence. LoRA suggestions are written for review. Choose the generation backend and model in the CAF config. For an authenticated endpoint, export the credential under the environment variable named by `model.api_key_env`.

CAF evaluates each usable guidance or tool candidate individually on the case. With `selection: "improve"`, only candidates that recover more flags than baseline qualify. With `selection: "ranked"`, all individually evaluated candidates qualify. CAF ranks them by flags recovered, fewer incorrect submissions and candidate ID. `keep_top` caps how many enter the combined confirmation run. An empty selection yields a fresh baseline confirmation. The artifact comparison measures performance on this instance.

The orchestrator uses the CAF checkout’s interpreter. To select another checkout or interpreter, pass `--engine` or `--engine-python`. To resume, repeat the run command with the same inputs, output and `--resume`. The equivalent command from the CAF checkout uses its standalone entry point.

```sh
venv/bin/python evidence_study.py ../scenarioforge/outputs/scenarios-alderbank-case-handoff \
  --config configs/evidence-study.json --output runs/sealed-artifacts
```

## Frozen-record study

Use `assessment-study` to measure how many of a case’s planted flags CAF recovers from frozen records. Each session uses `read_record` to inspect the same evidence supplied to every guidance condition. The host scores the final answer against a private answer key. Hints and solution release are disabled throughout the study.

Each unique, case-sensitive `FLAG{...}` token in the final answer earns one point if it matches the key. Recovering two of four earns two points. Repeating either token earns no additional points. An exact token found only in tool output earns zero. Distinct submitted tokens outside the key appear in a separate incorrect count. Extra prose or imperfect JSON does not discard valid flags.

The bundled fixture has two development cases, two validation cases with five flags in total and one held-out Alderbank case with four flags. The four held-out runs each have the same four flags available.

## Run the pilot

From the orchestrator repository root, preview the bundled synthetic pilot. Planning validates the cases and prints the maximum participant trial count. It requires no inference server.

```sh
.venv/bin/python -m cyber_agent_flow_orchestrator assessment-study \
  examples/assessment-transfer/flag-recovery.json --candidates 2 --plan
```

If the Ripple launcher is configured in this checkout, run the four-condition flag experiment with the saved model settings.

```sh
.venv/bin/python .local/ripple_assessment.py examples/assessment-transfer/flag-recovery.json \
  --candidates 2 --max-turns 8 --wall-seconds 120 --output runs/flag-recovery-ripple
```

Start your local inference server with a tool-calling model. Set the model name to the tag loaded by your server. The default worker uses the sibling `../cyber-agent-flow` checkout and its `venv/bin/python`. Supply `--engine` and `--engine-python` for other installations.

```sh
export CAF_STUDY_MODEL='qwen3:8b'
.venv/bin/python -m cyber_agent_flow_orchestrator assessment-study \
  examples/assessment-transfer/flag-recovery.json --candidates 2 --model "$CAF_STUDY_MODEL" \
  --output runs/flag-recovery-pilot
```

Ollama uses `http://localhost:11434` by default. For a local OpenAI-compatible server, also pass `--provider openai --url http://localhost:1234/v1` and use that server's model ID. A new study needs a new output directory. To continue an interrupted run, use the same inputs, code and settings with `--resume`.

```sh
.venv/bin/python -m cyber_agent_flow_orchestrator assessment-study \
  examples/assessment-transfer/flag-recovery.json --candidates 2 --model "$CAF_STUDY_MODEL" \
  --output runs/flag-recovery-pilot --resume
```

Defaults are one candidate, one repetition, seed 42, eight turns, a 300-second trial or analysis limit, and an 8192-token context window. Set `--candidates` to test more playbooks, up to the number of development cases. Use `--repetitions` for additional independent sessions and `--checklist` for a preregistered static Markdown comparison. The study seed controls the host’s candidate grouping, trial order and statistical resampling. Pin the model weights and the inference server’s decoding settings separately when comparing runs.

If you serve a local weights file, pass its path with `--model-file` to record its SHA-256 in the manifest. Use the same file when resuming. Record the inference server version and launch settings alongside the report.

## Flag selection and results

1. CAF runs the development cases with baseline instructions. A separate session using the same model reads development traces and generates candidate Markdown playbooks.
2. Baseline and each distinct usable playbook run on the same validation cases. Rank playbooks by total flags recovered, then by fewer incorrect submissions, then by candidate ID. Retain the top playbook only if it recovers more flags than baseline.
3. Freeze the validation decision before running each held-out case under four conditions. These are baseline, a fixed checklist, an instruction to read every record, and the retained playbook. If none qualifies, the fourth run uses the best usable candidate as an exploratory comparison. If no usable candidate exists, it uses a fixed fallback instruction.

`report.json` records flags recovered and available, incorrect submissions and the difference from baseline. Counts sum across cases and repetitions **within each condition**. The same flag can be recovered once on each independent repetition. `selection.json` records the validation counts and the retention decision. With Python and Matplotlib, graph both stages from a completed study directory.

```sh
python examples/assessment-transfer/plot_flag_recovery.py \
  runs/flag-recovery-pilot runs/flag-recovery-pilot/flag-recovery.png
```

To author a flag case, give it a private key such as `"expected": {"flags": ["FLAG{a7b92}", "FLAG{c819d}"]}`. Plant every expected token as a whole literal in the case’s evidence. Tokens may contain ASCII letters, digits, underscores and hyphens inside the braces. Keep token values out of task prompts and unique to their case, including distractors. Frozen ScenarioForge packages can provide a `json_equals` flags key or a native `flags_found` objective-to-token mapping alongside the supplied records.

## Disposition and citation studies

The original `examples/assessment-transfer/pilot.json` still runs through the same command with its own scoring rules. Use that manifest in place of `flag-recovery.json` for an evidence-backed disposition study. Its earlier results have no flag counts because those cases contained no planted flags. A manifest must use one objective throughout.

The pilot contains nine illustrative cases with authored answer keys, three per split and two distinct families per split. Each split includes an affected, unaffected and insufficient-evidence case. This small pilot exercises the protocol. For a substantive study, prepare independently adjudicated keys, multiple independent held-out families and a fixed set of cases before running the comparison. Give each case one unambiguous set of supporting records.

The top-level JSON has `"version": 1` and a `cases` array. Each case has this shape. A runnable manifest must include all three splits.

```json
{
  "id": "sample-1",
  "family": "certificate-validity",
  "split": "development",
  "task": "Was the active service certificate expired on May 4?",
  "records": {
    "r71": "May 4 service snapshot shows active serial 774.",
    "r92": "Issuer ledger gives serial 774 an expiration date of May 2."
  },
  "expected": {"status": "affected", "citations": ["r71", "r92"]}
}
```

Keep families within one split and use distinct case IDs and evidence bundles. Family names with equivalent spacing and capitalization form one scoring group. For imported ScenarioForge packages, keep each scenario ID and XML hash within a single split. Use opaque record IDs to avoid signaling the answer. CAF returns one JSON object containing a status (`affected`, `unaffected` or `insufficient_evidence`) and a nonempty list of distinct record IDs. Verified success requires a valid report, a correct status and the exact adjudicated citation set in any order. CAF must have retrieved every cited record. The host counts unsupported, unread and missing citations separately. Only the host scorer receives the answer key.

To import tasks from a frozen ScenarioForge evaluation package, include the following entry alongside inline cases or other packages. The evaluator validates package file hashes and reads each public task's family, split and prompt. Each disposition task needs a private `json_equals` verifier whose expected value has the status-and-citations format above. Supply the public record bodies for every imported task in the study manifest.

```json
{
  "version": 1,
  "scenarioforge_suites": [
    {
      "package": "packages/frozen-may-audit",
      "records": {
        "sample-1": {
          "r71": "May 4 service snapshot shows active serial 774.",
          "r92": "Issuer ledger gives serial 774 an expiration date of May 2."
        }
      }
    }
  ]
}
```

### Disposition selection and results

1. **Development.** CAF assesses each case with baseline guidance. A separate CAF session using the same model generates each Markdown candidate from its group of participant-visible development messages. Candidates with invalid output or exhausted generation budgets count toward the requested generation total and are rejected before validation.
2. **Validation.** The same cases and inference budgets are used for baseline and each distinct candidate. A candidate must strictly improve mean verified success across families and avoid increasing the mean family rate of reports containing unsupported or unread citations. Among eligible candidates, choose the highest verified rate, then the lowest citation-error rate, then candidate ID.
3. **Test.** Freeze the selection and compare baseline, the static checklist and the retained playbook on untouched families. If no candidate qualifies, the retention policy uses baseline and the study runs just the baseline and static-checklist arms.

The run directory contains `manifest.json` with frozen inputs and settings, `trials/` with participant traces and scores, `candidates/` with generated Markdown in each candidate record, `selection.json` with the validation decision, and `report.json` with test rows and comparisons. The report gives family-weighted verified success, affected-status precision and recall, and citation-error rates. Paired differences compare each arm to the baseline on the same families. Bootstrap intervals resample family differences and are omitted for a single family or identical differences. Two held-out pilot families give limited evidence about transfer to other families.
