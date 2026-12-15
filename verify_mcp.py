#!/usr/bin/env python3
"""MinerU MCP 服务验证，只依赖 Python 3 标准库。

依次完成：初始化连接、列出工具、查询档位、解析文档。解析未在单次调用内完成时，
每 5 秒用 get_task 查询一次，直到完成或失败。

用法（在任意能访问 MCP 服务的机器上执行）：
    python3 verify_mcp.py report.pdf                       # Base64 方式传入文件
    python3 verify_mcp.py --file-url https://.../report.pdf # 让 MCP 服务从地址下载文件

选项：
    --url 地址        MCP 服务地址，默认 http://127.0.0.1:8004
    --tier 档位       flash / basic / standard / advanced，不填则由服务选择
    --file-url 地址   文件的 http/https 下载地址；内网地址需服务端设置 MCP_ALLOW_PRIVATE_URL=1
    --api-key KEY     服务的 Bearer Key，也可用环境变量 MCP_API_KEY
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

POLL_SECONDS = 5
FINISHED = ("completed", "failed", "canceled", "error")
TOOLS = ("list_tiers", "parse_document", "get_task")

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Client:
    def __init__(self, url, api_key=""):
        self.url = url.rstrip("/") + "/mcp"
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if api_key:
            self.headers["Authorization"] = "Bearer " + api_key
        self.request_id = 0

    def rpc(self, method, params):
        self.request_id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self.request_id, "method": method, "params": params}).encode()
        try:
            with OPENER.open(urllib.request.Request(self.url, body, self.headers, method="POST"), timeout=600) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            sys.exit(f"请求失败：HTTP {error.code}\n{error.read().decode('utf-8', 'replace')}")
        except urllib.error.URLError as error:
            sys.exit(f"无法连接 MCP 服务：{self.url}\n{error.reason}")

    def call(self, name, arguments):
        reply = self.rpc("tools/call", {"name": name, "arguments": arguments})
        result = reply.get("result") or reply.get("error")
        if result.get("isError"):
            sys.exit(f"工具 {name} 执行失败：{result['content'][0]['text']}")
        return json.loads(result["content"][0]["text"])


def main():
    parser = argparse.ArgumentParser(description="MinerU MCP 服务验证")
    parser.add_argument("file", nargs="?", help="要解析的文件；使用 --file-url 时不需要")
    parser.add_argument("--url", default="http://127.0.0.1:8004")
    parser.add_argument("--tier", choices=["flash", "basic", "standard", "advanced"])
    parser.add_argument("--file-url")
    parser.add_argument("--api-key", default=os.environ.get("MCP_API_KEY", ""))
    args = parser.parse_args()
    if not args.file_url and not args.file:
        parser.error("请提供要解析的文件，或使用 --file-url")

    client = Client(args.url, args.api_key)
    info = client.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                     "clientInfo": {"name": "verify_mcp", "version": "1"}})
    print("1. 服务已连接：", info["result"]["serverInfo"]["name"])

    names = [tool["name"] for tool in client.rpc("tools/list", {})["result"]["tools"]]
    print("2. 工具列表：", ", ".join(names))
    missing = [name for name in TOOLS if name not in names]
    if missing:
        sys.exit(f"缺少工具：{', '.join(missing)}")

    print("3. 可用档位：", ", ".join(client.call("list_tiers", {})["tiers"]))

    arguments = {"wait_seconds": 600}
    if args.tier:
        arguments["tier"] = args.tier
    if args.file_url:
        arguments["file_url"] = args.file_url
    else:
        with open(args.file, "rb") as source:
            arguments["file_base64"] = base64.b64encode(source.read()).decode()
        arguments["file_name"] = os.path.basename(args.file)
    print("4. 解析文档（首次请求需要加载模型，耗时较长）...")
    result = client.call("parse_document", arguments)
    while result["status"] not in FINISHED:
        print("   状态：", result["status"], "任务：", result["task_id"])
        time.sleep(POLL_SECONDS)
        result = client.call("get_task", {"task_id": result["task_id"], "wait_seconds": 60})

    if result["status"] != "completed":
        sys.exit(f"解析失败：{result['status']}\n{json.dumps(result['error'], ensure_ascii=False)}")

    print(f"5. 解析完成，任务：{result['task_id']}，结果文件：{result['output_zip']}")
    print("ZIP 内容：", ", ".join(result["files"]))
    print("markdown.md 开头：")
    for line in result["markdown"].splitlines()[:5]:
        print("  " + line)


if __name__ == "__main__":
    main()
