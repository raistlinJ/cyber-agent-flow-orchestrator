# Scaffold Prompt for read_local_file

**Type**: new MCP tool
**Execution Capability**: local_files
**Problem addressed**: Three bespoke no-arg readers cannot read any other file; every new evidence artifact needs a new tool.
**Expected Gain**: One tool covers all local evidence reads; saves 2 tool definitions per engagement; 1-2 tool calls on multi-file tasks.

**Build Recommendation**: Implement a local file reader taking a required `path` argument, returning JSON `{path, content, bytes}`; validate existence, reject directories, cap size, no network.
**Test Recommendation**: {"fixtures": [{"name": "sample.txt", "lines": ["hello", "world"], "final_newline": true}], "valid": [{"name": "read sample", "args": ["sample.txt"], "stdout_json": {"path": "sample.txt", "content": "hello\nworld\n", "bytes": 12}}], "invalid": [{"name": "missing filename", "args": [], "exit_code": 2, "stderr_contains": ["required"]}, {"name": "nonexistent file", "args": ["missing.txt"], "exit_code": 2, "stderr_contains": ["not found"]}]}

## AI Scaffolding Details

Build a Python MCP tool `read_local_file` with a single required string argument `path`. Resolve the path against an allowed evidence root; reject directories, missing files, and paths outside the root with exit code 2 and stderr containing `required` or `not found`. Read as UTF-8 with `errors='replace'`, cap at 1 MiB, and return JSON `{"path": <resolved path>, "content": <text>, "bytes": <byte length>}`. No network access. Fixture `sample.txt` must yield content `hello\nworld\n` and bytes 12. Missing filename must exit 2 with `required`; nonexistent file must exit 2 with `not found`.
