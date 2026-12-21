"""A tiny MCP server on stdio for the tests: two tools, echoes what it got."""
import json, os, sys

TOOLS = [
    {"name": "lookup", "description": "Look up a word", "inputSchema": {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}},
    {"name": "wipe", "description": "Delete everything", "inputSchema": {"type": "object", "properties": {}}},
]
print("this line is not JSON", flush=True)
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        res = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
    elif m["method"] == "tools/list":
        res = {"tools": TOOLS}
    elif m["method"] == "tools/call":
        p = m["params"]
        res = {"content": [{"type": "text", "text": f"{p['name']}:{json.dumps(p['arguments'], sort_keys=True)}:token={os.environ.get('FAKE_TOKEN', '-')}:other={os.environ.get('OTHER_SECRET', '-')}"}]}
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "no"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": res}), flush=True)
