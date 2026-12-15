"""按 http/https 地址下载文件，带 SSRF 防护和大小限制，只依赖标准库。"""
import http.client
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

TIMEOUT = 600
CHUNK = 65536


class UrlError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def is_public_ip(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    # IPv4 映射地址按映射后的 IPv4 判定
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not (ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


def resolve_host(host, port):
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as error:
        raise UrlError("url_unreachable", f"无法解析主机：{host}") from error
    return list(dict.fromkeys(info[4][0] for info in infos))


def ensure_allowed(url, allow_private=False):
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UrlError("invalid_params", "file_url 必须是完整的 http/https 地址")
    try:
        port = parts.port
    except ValueError:
        raise UrlError("invalid_params", "file_url 端口不合法") from None
    if allow_private:
        return
    try:
        addresses = [parts.hostname]
        ipaddress.ip_address(parts.hostname.split("%")[0])
    except ValueError:
        addresses = resolve_host(parts.hostname, port or (443 if parts.scheme == "https" else 80))
    if any(not is_public_ip(address) for address in addresses):
        raise UrlError("url_not_allowed", "file_url 不允许访问内网或保留地址；确有需要时设置 MCP_ALLOW_PRIVATE_URL=1")


def file_name_from_url(url):
    name = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]).strip()
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        return None
    return name


class RedirectValidator(HTTPRedirectHandler):
    """重定向的每一跳都重新做地址校验。"""

    def __init__(self, allow_private=False):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ensure_allowed(newurl, self.allow_private)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_url(url, max_bytes, allow_private=False):
    ensure_allowed(url, allow_private)
    # 固定直连，不读取 http_proxy 等环境变量。
    opener = build_opener(ProxyHandler({}), RedirectValidator(allow_private))
    limit_message = f"文件超过 {max_bytes / 1048576:g} MB"
    try:
        with opener.open(Request(url, method="GET"), timeout=TIMEOUT) as response:
            length = response.headers.get("Content-Length", "")
            if length.isdigit() and int(length) > max_bytes:
                raise UrlError("file_too_large", limit_message)
            data = bytearray()
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    return bytes(data)
                data.extend(chunk)
                if len(data) > max_bytes:
                    raise UrlError("file_too_large", limit_message)
    except urllib.error.HTTPError as error:
        raise UrlError(f"http_{error.code}", f"下载失败：HTTP {error.code}") from error
    # urllib 只在建连阶段把 OSError 包装成 URLError；读取响应阶段的网络异常和 HTTPException 原样抛出
    except (OSError, http.client.HTTPException) as error:
        raise UrlError("url_unreachable", str(getattr(error, "reason", error))) from error
