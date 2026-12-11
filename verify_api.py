#!/usr/bin/env python3
"""MinerU HTTP 接口验证，只依赖 Python 3 标准库，不需要安装任何包。

用法（在任意能访问服务的机器上执行）：
    python3 verify_api.py file-parse report.pdf     # 单文件同步接口，默认地址 http://127.0.0.1:8003
    python3 verify_api.py tasks report.pdf          # 异步任务接口，默认地址 http://127.0.0.1:8000

通用选项：
    --url 地址          服务地址，默认值见上
    -o 文件             结果保存路径，默认 <输入文件名>-<接口名>.zip；文件已存在时报错
    --tier 档位         flash / basic / standard / advanced，不填则由服务选择
    --api-key KEY       异步任务接口的 Bearer Key，也可用环境变量 MINERU_API_KEY
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

TIMEOUT = 600  # 单次 HTTP 请求的最长等待秒数

# 固定直连，不读取 http_proxy 等环境变量，避免本机验证请求被转发到代理。
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(method, url, body=None, headers=None):
    """发送请求，返回 (状态码, 响应头, 响应正文)。HTTP 错误不抛异常，由调用方处理。"""
    request = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with OPENER.open(request, timeout=TIMEOUT) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()
    except urllib.error.URLError as error:
        sys.exit(f"无法连接服务：{url}\n{error.reason}")


def absolute(base, url):
    """接口可能返回相对地址，这里补全为绝对地址。"""
    return urllib.parse.urljoin(base + "/", url)


def fail(status, body):
    """以接口返回的状态码和正文退出。"""
    sys.exit(f"请求失败：HTTP {status}\n{body.decode('utf-8', 'replace')}")


def multipart(fields, path):
    """构造 multipart/form-data 请求体，返回 (请求体, Content-Type)。"""
    boundary = "----MinerUVerify" + uuid.uuid4().hex
    body = bytearray()
    for name, value in fields:
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
             f'filename="{os.path.basename(path)}"\r\n').encode()
    body += b"Content-Type: application/octet-stream\r\n\r\n"
    with open(path, "rb") as source:
        body += source.read()
    body += f"\r\n--{boundary}--\r\n".encode()
    return bytes(body), f"multipart/form-data; boundary={boundary}"


def save_zip(data, output):
    """保存 ZIP，并列出内容和 markdown.md 的开头，供人工核对。"""
    with open(output, "wb") as target:
        target.write(data)
    try:
        with zipfile.ZipFile(output) as archive:
            names = archive.namelist()
            print("ZIP 内容：", ", ".join(names))
            if "markdown.md" in names:
                print("markdown.md 开头：")
                for line in archive.read("markdown.md").decode("utf-8", "replace").splitlines()[:5]:
                    print("  " + line)
    except zipfile.BadZipFile:
        sys.exit(f"下载到的文件不是 ZIP，请检查 {output} 的内容")
    print("结果已保存：", output)


def verify_file_parse(args):
    """单文件同步接口：上传一个文件，等待解析完成后直接返回附件。"""
    url = args.url.rstrip("/") + "/v1/file_parse"
    fields = [("output_formats", "default")]
    if args.tier:
        fields.append(("tier", args.tier))
    body, content_type = multipart(fields, args.file)
    print("上传并等待解析（首次请求需要加载模型，耗时较长）...")
    status, headers, data = http("POST", url, body, {"Content-Type": content_type})

    if status == 200:
        print(f"HTTP 200，Content-Type: {headers.get('Content-Type')}，X-Task-ID: {headers.get('X-Task-ID')}")
    elif status == 202:
        # 等待超时：任务仍在执行，按状态地址轮询，完成后从 result_url 下载。
        record = json.loads(data)
        while record["status"] not in ("completed", "failed", "canceled", "submission_unknown"):
            time.sleep(2)
            status, _, data = http("GET", record["status_url"])
            if status != 200:
                fail(status, data)
            record = json.loads(data)
        if record["status"] != "completed":
            sys.exit(f"解析失败：{record['status']}\n{json.dumps(record['error'], ensure_ascii=False)}")
        status, headers, data = http("GET", record["result_url"])
        if status != 200:
            fail(status, data)
    else:
        fail(status, data)

    save_zip(data, args.output)


def verify_tasks(args):
    """异步任务接口：创建任务、上传、轮询、下载。"""
    base = args.url.rstrip("/")
    auth = {}
    if args.api_key:
        auth["Authorization"] = f"Bearer {args.api_key}"

    # 1. 创建任务：提交文件名和真实字节数
    payload = {
        "files": [{"file_name": os.path.basename(args.file), "bytes": os.path.getsize(args.file)}],
        "output_formats": ["default"],
    }
    if args.tier:
        payload["tier"] = args.tier
    status, _, data = http(
        "POST", base + "/v1/tasks", json.dumps(payload).encode(),
        {"Content-Type": "application/json", **auth},
    )
    if status != 200:
        fail(status, data)
    created = json.loads(data)
    task_id = created["task_id"]
    print("1. 任务已创建：", task_id)

    # 2. 上传：仅当响应给出 upload.url 时执行，并原样带上返回的请求头
    upload = created["files"][0].get("upload") or {}
    if upload.get("url"):
        with open(args.file, "rb") as source:
            status, _, data = http("PUT", absolute(base, upload["url"]), source.read(), {**auth, **upload.get("headers", {})})
        if status >= 300:
            fail(status, data)
    print("2. 文件已上传")

    # 3. 轮询，直到文件状态为 completed
    print("3. 查询任务状态（每 2 秒一次）...")
    while True:
        status, _, data = http("GET", f"{base}/v1/tasks/{task_id}", headers=auth)
        if status != 200:
            fail(status, data)
        task = json.loads(data)
        state = task["files"][0]["status"]
        if state == "completed":
            break
        if state in ("failed", "canceled"):
            sys.exit(f"解析失败：{state}\n{json.dumps(task['files'][0].get('error'), ensure_ascii=False)}")
        time.sleep(2)

    # 4. 下载结果
    status, _, data = http("GET", absolute(base, task["files"][0]["result_url"]), headers=auth)
    if status != 200:
        fail(status, data)
    print("4. 结果已下载")
    save_zip(data, args.output)


def main():
    parser = argparse.ArgumentParser(description="MinerU HTTP 接口验证")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, url in (("file-parse", "http://127.0.0.1:8003"), ("tasks", "http://127.0.0.1:8000")):
        sub = commands.add_parser(name)
        sub.add_argument("file", help="要解析的文件")
        sub.add_argument("--url", default=url, help=f"服务地址，默认 {url}")
        sub.add_argument("-o", "--output", help="结果保存路径，默认 <输入文件名>-<接口名>.zip")
        sub.add_argument("--tier", choices=["flash", "basic", "standard", "advanced"])
        sub.add_argument("--api-key", default=os.environ.get("MINERU_API_KEY", ""))
    args = parser.parse_args()

    if not os.path.isfile(args.file):
        parser.error(f"文件不存在：{args.file}")
    args.output = args.output or f"{os.path.splitext(args.file)[0]}-{args.command}.zip"
    if os.path.exists(args.output):
        parser.error(f"输出文件已存在：{args.output}，请用 -o 指定其他路径")

    if args.command == "file-parse":
        verify_file_parse(args)
    else:
        verify_tasks(args)


if __name__ == "__main__":
    main()
