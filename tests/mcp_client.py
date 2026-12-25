"""A few lines of MCP, to talk to the server the way an AI app does."""

import json
import os
import subprocess
import sys


class Client:
    def __init__(self):
        self.p = subprocess.Popen([sys.executable, "-m", "bambu_mcp.server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=dict(os.environ), encoding="utf-8")
        self.n = 0
        self.hello = self.ask("initialize", protocolVersion="2025-06-18", capabilities={}, clientInfo={"name": "t", "version": "1"})
        self.send({"method": "notifications/initialized"})

    def send(self, m):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **m}) + "\n")
        self.p.stdin.flush()

    def ask(self, method, **params):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params})
        while True:
            m = json.loads(self.p.stdout.readline())
            if m.get("id") == self.n:
                assert "result" in m, m
                return m["result"]

    def tool(self, name, **args):
        r = self.ask("tools/call", name=name, arguments=args)
        return r, "".join(c.get("text", "") for c in r["content"])

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


def everything(c):
    """All text an AI is given up front, plus the guide."""
    tools = c.ask("tools/list")["tools"]
    return tools, c.hello["instructions"] + json.dumps(tools) + c.ask("resources/read", uri="bambu://guide")["contents"][0]["text"]
