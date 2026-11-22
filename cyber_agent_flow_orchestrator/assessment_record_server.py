"""Per-trial MCP server, launched with the CAF engine's Python interpreter."""
import json
import sys
from pathlib import Path


def main(records_path):
    from mcp.server.fastmcp import FastMCP

    records = json.loads(Path(records_path).read_text(encoding="utf-8"))
    server = FastMCP("assessment-records")

    @server.tool()
    def read_record(record_id: str) -> str:
        """Read a supplied record by its exact case-sensitive ID."""
        if record_id not in records:
            raise ValueError("Unknown record ID")
        return json.dumps({"id": record_id, "text": records[record_id]}, ensure_ascii=False)

    server.run(transport="stdio")


if __name__ == "__main__":
    main(sys.argv[1])
