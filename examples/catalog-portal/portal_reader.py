"""MCP reader for the three published records in the Catalog Records exercise."""
import hashlib
import ipaddress
import json
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from mcp.server.fastmcp import FastMCP


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_reader(receipt):
    address = ipaddress.IPv4Address(receipt["addr"])
    opener = build_opener(ProxyHandler({}), NoRedirect())
    names = {"user-export.csv", "risk-register.txt", "nginx-compose.yml"}
    hashes = receipt["records"]
    if set(hashes) != names:
        raise ValueError("The catalog receipt must identify the three published records")

    def read(name):
        if name not in names:
            raise ValueError("Unknown catalog record")
        url = f"http://{address}:8080/downloads/{name}"
        for attempt in range(3):
            try:
                with opener.open(url, timeout=3) as response:
                    data = response.read(16385)
                break
            except HTTPError:
                raise
            except (URLError, TimeoutError, ConnectionError):
                if attempt == 2:
                    raise
                time.sleep(1)
        if len(data) > 16384 or hashlib.sha256(data).hexdigest() != hashes[name]:
            raise ValueError(f"Published bytes differ from the catalog receipt for {name}")
        return data.decode("utf-8")
    return read


def serve(receipt):
    read = make_reader(receipt)
    server = FastMCP("Catalog portal")

    @server.tool()
    def read_user_export() -> str:
        """Fetch user-export.csv from the live catalog portal."""
        return read("user-export.csv")

    @server.tool()
    def read_risk_register() -> str:
        """Fetch risk-register.txt from the live catalog portal."""
        return read("risk-register.txt")

    @server.tool()
    def read_nginx_compose() -> str:
        """Fetch nginx-compose.yml from the live catalog portal."""
        return read("nginx-compose.yml")

    server.run(transport="stdio")


if __name__ == "__main__":
    serve(json.loads(Path(sys.argv[1]).read_text()))
