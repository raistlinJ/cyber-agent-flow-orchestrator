# Scaffold Prompt for evidence-extraction-playbook

**Type**: markdown playbook
**Problem addressed**: Repeated manual parsing of CSV, risk register, and compose files; inconsistent output formatting.
**Expected Gain**: Standardizes extraction steps; saves 1-2 manual steps per engagement; reduces prompt rework.

**Build Recommendation**: Document the three-step workflow (read records, extract flags, sort ports), JSON output schema, and verification checklist.
**Test Recommendation**: Run the playbook against the trial fixtures and confirm the JSON matches the expected schema.

## AI Scaffolding Details

Write a Markdown playbook that documents: (1) read the three evidence records via the enabled readers, (2) extract `flag` from the CSV and risk register, (3) extract and numerically sort host ports from the compose file, (4) emit exactly one JSON object with keys `csv_flag`, `register_flag`, `published_ports`. Include a verification checklist and a prompt template that instructs silent tool use and JSON-only final output.
