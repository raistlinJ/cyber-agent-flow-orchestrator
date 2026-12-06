# Scaffold Prompt for trial_annotation_schema

**Type**: structured JSON
**Problem addressed**: Zero annotations captured; no feedback loop.
**Expected Gain**: Enables automated grading; saves manual annotation effort.

**Build Recommendation**: Define JSONL schema with `run_id`, `seq`, `tool`, `expected`, `actual`, `pass`, `notes`.
**Test Recommendation**: Validate the schema against a sample annotation record.

## AI Scaffolding Details

Define a JSONL annotation schema with fields: `run_id` (string), `seq` (integer), `tool` (string), `expected` (string), `actual` (string), `pass` (boolean), `notes` (string). Provide a JSON Schema draft and one example record. This enables automated grading of future trials and replaces the current zero-annotation state.
