# Scaffold Prompt for parse_compose_ports

**Type**: new MCP tool
**Execution Capability**: local_files
**Problem addressed**: Manual port extraction and numeric sorting risk.
**Expected Gain**: Guaranteed numeric sort; saves 1 manual step; eliminates error risk.

**Build Recommendation**: Parse compose YAML, extract host ports from `services.*.ports`, sort numerically, return `{"ports":[...]}`.
**Test Recommendation**: {"fixtures": [{"name": "compose.yml", "lines": ["services:", "  nginx:", "    image: vulhub/nginx:1", "    ports:", "      - \"8080:8080\"", "      - \"8081:8081\"", "      - \"80:80\""], "final_newline": true}, {"name": "empty.yml", "lines": ["services:", "  nginx:", "    image: vulhub/nginx:1"], "final_newline": true}, {"name": "bad.yml", "lines": ["services: [unclosed"], "final_newline": true}], "valid": [{"name": "numeric sort", "args": ["compose.yml"], "stdout_json": {"ports": [80, 8080, 8081]}}, {"name": "no ports edge case", "args": ["empty.yml"], "stdout_json": {"ports": []}}], "invalid": [{"name": "missing filename", "args": [], "exit_code": 2, "stderr_contains": ["required"]}, {"name": "nonexistent file", "args": ["missing.yml"], "exit_code": 2, "stderr_contains": ["not found"]}, {"name": "malformed yaml", "args": ["bad.yml"], "exit_code": 1, "stderr_contains": ["invalid yaml"]}]}

## AI Scaffolding Details

Build a Python MCP tool `parse_compose_ports` with a required `path` argument. Load YAML with `yaml.safe_load`; iterate `services.*.ports`; for each entry strip quotes, split on `:`, take the host part, strip `/tcp` or `/udp`, convert to int; dedupe and sort ascending; return JSON `{"ports": [...]}`. If no ports exist, return `{"ports": []}` with exit 0. Missing filename exits 2 with `required`; nonexistent file exits 2 with `not found`; malformed YAML exits 1 with `invalid yaml`. Fixture `compose.yml` must yield `[80, 8080, 8081]` to prove numeric (not lexicographic) sorting.
