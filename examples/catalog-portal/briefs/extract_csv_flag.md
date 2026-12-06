# Scaffold Prompt for extract_csv_flag

**Type**: new MCP tool
**Execution Capability**: local_files
**Problem addressed**: Manual CSV header mapping.
**Expected Gain**: One-step flag extraction; saves 1 manual step.

**Build Recommendation**: Use `csv.DictReader`, default column `flag`, return `{"flag": "..."}`; error if column missing or no rows.
**Test Recommendation**: {"fixtures": [{"name": "user-export.csv", "lines": ["username,role,token,flag", "svc_demo,auditor,tok_demo,FLAG{demo_flag_123}"], "final_newline": true}, {"name": "nocol.csv", "lines": ["username,role", "svc_demo,auditor"], "final_newline": true}], "valid": [{"name": "extract flag", "args": ["user-export.csv"], "stdout_json": {"flag": "FLAG{demo_flag_123}"}}], "invalid": [{"name": "missing filename", "args": [], "exit_code": 2, "stderr_contains": ["required"]}, {"name": "nonexistent file", "args": ["missing.csv"], "exit_code": 2, "stderr_contains": ["not found"]}, {"name": "missing flag column", "args": ["nocol.csv"], "exit_code": 1, "stderr_contains": ["flag"]}]}

## AI Scaffolding Details

Build a Python MCP tool `extract_csv_flag` with a required `path` argument and optional `column` defaulting to `flag`. Use `csv.DictReader`; return JSON `{"flag": <value>}` from the first data row. Missing filename exits 2 with `required`; nonexistent file exits 2 with `not found`; missing column exits 1 with `flag`. Fixture `user-export.csv` must yield `FLAG{demo_flag_123}`; `nocol.csv` must fail with `flag`.
