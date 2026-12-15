"""MinerU MCP 服务：把解析服务的接口包装成三个工具，通过 Streamable HTTP 提供给 MCP 客户端。"""
import argparse
import base64
import binascii
import hmac
import os
import re
import time
import zipfile

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.responses import JSONResponse

from mcp_server.file_source import UrlError, download_url, file_name_from_url
from mcp_server.mineru_client import MineruClient, MineruError

FINISHED = ("completed", "failed", "canceled")
POLL_SECONDS = 2
TIERS = ("flash", "basic", "standard", "advanced")


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def build_mcp(mineru, output_dir, max_file_mb, markdown_chars=20000, allow_private_url=False):
    # 监听 0.0.0.0 时不校验 Host 头，远程客户端才能用主机名或 IP 访问。
    mcp = FastMCP("mineru", host="0.0.0.0", port=8004, json_response=True, stateless_http=True,
                  streamable_http_path="/mcp")

    def load_source(file_base64, file_name, file_url):
        if bool(file_base64) == bool(file_url):
            raise Failure("invalid_params", "file_base64 和 file_url 必须且只能提供一个")
        if file_url:
            # 先推断文件名再下载，避免下载完才发现缺参数
            name = file_name or file_name_from_url(file_url)
            if not name:
                raise Failure("invalid_params", "无法从 file_url 推断文件名，请提供 file_name")
            return name, download_url(file_url, max_file_mb * 1024 * 1024, allow_private_url)
        if not file_name:
            raise Failure("invalid_params", "使用 file_base64 时必须提供 file_name")
        try:
            data = base64.b64decode(file_base64, validate=True)
        except (binascii.Error, ValueError):
            raise Failure("invalid_params", "file_base64 不是合法的 Base64") from None
        limit = max_file_mb * 1024 * 1024
        if len(data) > limit:
            raise Failure("file_too_large", f"文件超过 {max_file_mb:g} MB，请调高 MCP_MAX_FILE_MB")
        return file_name, data

    def wait_for(task_id, wait_seconds):
        deadline = time.monotonic() + wait_seconds
        while True:
            task = mineru.get_task(task_id)
            if task["files"][0]["status"] in FINISHED or time.monotonic() >= deadline:
                return task
            time.sleep(min(POLL_SECONDS, max(deadline - time.monotonic(), 0)))

    def report(task_id, task):
        file = task["files"][0]
        result = {"task_id": task_id, "status": file["status"], "markdown": None,
                  "markdown_truncated": False, "output_zip": None, "files": [], "error": file.get("error")}
        if file["status"] != "completed":
            return result
        data = mineru.download(file.get("result_url") or "")
        os.makedirs(output_dir, exist_ok=True)
        result["output_zip"] = os.path.join(output_dir, re.sub(r"[^A-Za-z0-9_.-]", "_", task_id) + ".zip")
        with open(result["output_zip"], "wb") as target:
            target.write(data)
        markdown = ""
        with zipfile.ZipFile(result["output_zip"]) as archive:
            result["files"] = archive.namelist()
            if "markdown.md" in result["files"]:
                markdown = archive.read("markdown.md").decode("utf-8", "replace")
        result["markdown"] = markdown[:markdown_chars]
        result["markdown_truncated"] = len(markdown) > markdown_chars
        return result

    def run(function, *args):
        try:
            return function(*args)
        except (Failure, UrlError) as failure:
            return {"status": "error", "error": {"code": failure.code, "message": failure.message}}
        except MineruError as error:
            return {"status": "error", "error": {"code": error.code, "message": error.message}}

    def parse(file_base64, file_name, file_url, tier, page_range, output_formats, wait_seconds):
        file_name, data = load_source(file_base64, file_name, file_url)
        created = mineru.create_task(file_name, data, tier, page_range, output_formats or ["default"])
        return report(created["task_id"], wait_for(created["task_id"], wait_seconds))

    def fetch(task_id, wait_seconds):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
            raise Failure("invalid_params", "task_id 只能包含字母、数字、下划线和连字符")
        return report(task_id, wait_for(task_id, wait_seconds))

    @mcp.tool()
    def list_tiers() -> dict:
        """列出解析服务当前开放的档位，解析文档前先调用它确认可用的 tier。"""
        return run(lambda: {"tiers": mineru.tiers()})

    @mcp.tool()
    def parse_document(file_base64: str | None = None, file_name: str | None = None, file_url: str | None = None,
                       tier: str | None = None, page_range: str | None = None,
                       output_formats: list[str] | None = None, wait_seconds: int = 600) -> dict:
        """解析一个文档并返回 Markdown。文件通过 file_base64（小文件）或 file_url（大文件）提供，二选一。

        Args:
            file_base64: 文件内容的 Base64 编码
            file_name: 文件名，含扩展名；使用 file_base64 时必填，使用 file_url 时可省略
            file_url: 文件的 http/https 下载地址，例如对象存储的预签名链接；默认只允许公网地址
            tier: 解析档位，可用值见 list_tiers；不填由服务选择
            page_range: PDF 页范围，例如 1-5；不填为整本
            output_formats: 输出格式，default / docx / html / latex；默认 default
            wait_seconds: 最长等待解析完成的秒数；超时后返回 task_id，可用 get_task 继续获取
        """
        return run(parse, file_base64, file_name, file_url, tier, page_range, output_formats, wait_seconds)

    @mcp.tool()
    def get_task(task_id: str, wait_seconds: int = 0) -> dict:
        """按任务编号查询解析状态；解析完成时返回 Markdown 并保存结果。

        Args:
            task_id: parse_document 返回的任务编号
            wait_seconds: 继续等待解析完成的秒数，默认只查询当前状态
        """
        return run(fetch, task_id, wait_seconds)

    return mcp


class BearerAuthMiddleware:
    def __init__(self, app, api_key):
        self.app = app
        self.expected = ("Bearer " + api_key).encode() if api_key else b""

    async def __call__(self, scope, receive, send):
        if self.expected and scope["type"] == "http":
            given = b"".join(value for name, value in scope["headers"] if name == b"authorization")
            if not hmac.compare_digest(given, self.expected):
                await JSONResponse({"error": {"code": "unauthorized", "message": "需要正确的 Authorization 请求头"}},
                                   status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(mineru, output_dir, max_file_mb, api_key="", markdown_chars=20000, allow_private_url=False):
    mcp = build_mcp(mineru, output_dir, max_file_mb, markdown_chars, allow_private_url)
    return BearerAuthMiddleware(mcp.streamable_http_app(), api_key)


def main():
    parser = argparse.ArgumentParser(description="MinerU MCP 服务")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8004)
    args = parser.parse_args()
    app = build_app(
        MineruClient(os.environ.get("MINERU_API_URL", "http://api:8000"), os.environ.get("MINERU_API_KEY", "")),
        os.environ.get("MCP_OUTPUT_DIR", "/data/mcp/out"),
        float(os.environ.get("MCP_MAX_FILE_MB", "20")),
        os.environ.get("MCP_API_KEY", ""),
        int(os.environ.get("MCP_MARKDOWN_CHARS", "20000")),
        os.environ.get("MCP_ALLOW_PRIVATE_URL", "0") == "1",
    )
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
