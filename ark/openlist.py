"""OpenList bridge for local reference videos.

Seedance accepts a reference video only as a URL.  When the user has a local
file, this module uploads it to the Baidu Netdisk mount managed by their own
OpenList instance and reads back OpenList's signed proxy URL.  OpenList is the
public relay: it downloads from Baidu with the Baidu-required User-Agent and
streams the bytes to Volcengine.

Only the standard library is used so the pack still runs without dependencies.
"""
from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .config import openlist_config
from .errors import ArkError

#: Ark's documented limits for a Seedance reference video.
VIDEO_MAX_BYTES = 200 * 1024 * 1024
VIDEO_SUFFIXES = (".mp4", ".mov")
UPLOAD_TIMEOUT_SECONDS = 900.0


def _loopback(hostname: str | None) -> bool:
    return (hostname or "").lower() in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def resolve_local_video(value: str) -> Path:
    """Absolute path, or a file name relative to ComfyUI's input directory."""
    text = str(value or "").strip()
    if not text:
        raise ArkError("ref_video_path 是空的。")
    raw = Path(text).expanduser()
    candidates = [raw]
    if not raw.is_absolute():
        try:
            import folder_paths  # type: ignore

            candidates.append(Path(folder_paths.get_input_directory()) / raw)
        except Exception:
            pass
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ArkError(f"找不到本地参考视频：{text}（请填绝对路径，或 ComfyUI input 目录下的文件名）。")


def _safe_stem(stem: str) -> str:
    keep = "".join(ch for ch in (stem or "") if ch.isalnum() or ch in "-_.")
    return keep.strip("._-")[:80] or "video"


class OpenListClient:
    """Minimal client for the OpenList endpoints we need: fs/get and fs/put."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 120.0) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.timeout = timeout
        if not self.base_url:
            raise ArkError("OpenList 地址为空：请在插件设置 → OpenList 里填写 OpenList 的公网地址（例如 https://pan.example.com:8105）。")
        if not self.token:
            raise ArkError("OpenList Token 为空：请在插件设置 → OpenList 里填管理员令牌（服务器上 docker exec openlist ./openlist admin token 获取）。")

    def _send(self, request: urllib.request.Request, url: str, timeout: float | None = None) -> dict[str, Any]:
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                text = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            raise ArkError(f"OpenList 请求失败（HTTP {error.code}）：{body[:240]}") from None
        except urllib.error.URLError as error:
            raise ArkError(f"无法连接 OpenList {self.base_url}：{error.reason}") from None
        except TimeoutError:
            raise ArkError(f"OpenList 请求超时（{int(timeout or self.timeout)} 秒）：{url}") from None
        if not text.strip():
            return {}
        try:
            value = json.loads(text)
        except ValueError:
            raise ArkError(f"OpenList 返回的不是 JSON（{url}）：{text[:200]}") from None
        if not isinstance(value, dict):
            raise ArkError(f"OpenList 返回格式异常（{url}）：{text[:200]}")
        code = value.get("code")
        if code != 200:
            message = value.get("message") or value.get("msg") or "未知错误"
            raise ArkError(f"OpenList 返回错误（code={code}）：{message}")
        data = value.get("data")
        return data if isinstance(data, dict) else {}

    def _json(self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Authorization": self.token, "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        return self._send(request, url, timeout)

    def get_file(self, remote_path: str) -> dict[str, Any]:
        """POST /api/fs/get; returns the file info (raw_url included)."""
        return self._json("POST", "/api/fs/get", {"path": remote_path, "password": ""})

    def upload_file(self, local_path: Path, remote_path: str, *, timeout: float = UPLOAD_TIMEOUT_SECONDS) -> None:
        """PUT /api/fs/put streaming bytes from disk (no 200 MB in-memory copy)."""
        size = local_path.stat().st_size
        url = f"{self.base_url}/api/fs/put"
        headers = {
            "Authorization": self.token,
            "Accept": "application/json",
            # The server calls url.PathUnescape on this header, so non-ASCII names
            # must arrive percent-encoded.
            "File-Path": quote(remote_path, safe="/"),
            "Content-Type": "application/octet-stream",
            "Content-Length": str(size),
            # Never silently overwrite an existing Netdisk file with the same name.
            "Overwrite": "false",
        }
        with local_path.open("rb") as stream:
            request = urllib.request.Request(url, data=stream, headers=headers, method="PUT")
            self._send(request, url, timeout)

    def raw_url(self, remote_path: str) -> str:
        """Return the absolute OpenList proxy URL for one uploaded file."""
        data = self.get_file(remote_path)
        raw = str(data.get("raw_url") or "").strip()
        if not raw:
            raise ArkError(f"OpenList 没有返回 {remote_path} 的 raw_url。")
        if raw.startswith("/"):
            absolute = f"{self.base_url}{raw}"
        elif raw.lower().startswith(("http://", "https://")):
            absolute = raw
        else:
            absolute = f"{self.base_url}/{raw}"
        base_host = urlsplit(self.base_url).hostname
        raw_host = urlsplit(absolute).hostname
        if _loopback(raw_host) and not _loopback(base_host):
            raise ArkError(
                "OpenList 返回的直链是本机地址（"
                + str(raw_host)
                + "），火山方舟访问不到。请登录 OpenList 后台 →「设置 → 站点 → 站点 URL」填公网地址（例如 https://pan.example.com:8105），再重试。"
            )
        return absolute


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _is_not_found(error: Exception) -> bool:
    """OpenList reports a missing fs/get entry as code=500 "object not found"."""
    text = str(error).lower()
    return "not found" in text or "不存在" in text or "no such file" in text


def upload_reference_video(local_path: str, *, config: dict[str, Any] | None = None) -> tuple[str, str]:
    """Return (remote_path, signed_url), reusing an already-hosted copy when possible.

    The remote name is content-addressed: ``arkflex-<sha256[:24]><suffix>``.
    On every call we first ask OpenList for a fresh signed URL of that path;
    only when the file is missing do we upload it (Overwrite:false).  Files are
    never deleted here — cleanup is left to the user's Netdisk policy.
    """
    path = resolve_local_video(local_path)
    suffix = path.suffix.lower()
    if suffix not in VIDEO_SUFFIXES:
        raise ArkError(f"参考视频只支持 MP4 / MOV，收到 {path.suffix or '(无扩展名)'}。")
    size = path.stat().st_size
    if size <= 0:
        raise ArkError(f"参考视频是空文件：{path}")
    if size > VIDEO_MAX_BYTES:
        raise ArkError(f"参考视频 {size / 1048576:.1f} MB，超过方舟单文件上限 {VIDEO_MAX_BYTES // 1048576} MB。")

    settings = openlist_config(config)
    client = OpenListClient(settings["base_url"], settings["token"])
    directory = settings["remote_dir"].rstrip("/") or ""
    digest = _sha256_file(path)
    filename = f"arkflex-{digest[:24]}{suffix}"
    remote_path = f"{directory}/{filename}"

    # 同内容复用：先向 OpenList 要这个内容寻址路径的最新签名直链。
    try:
        return remote_path, client.raw_url(remote_path)
    except ArkError as error:
        if not _is_not_found(error):
            raise

    # 网盘里还没有这份文件（或已被手动删除）才上传；Overwrite:false 防止覆盖。
    client.upload_file(path, remote_path)
    try:
        url = client.raw_url(remote_path)
    except ArkError as error:
        raise ArkError(f"视频已上传到网盘 {remote_path}，但取签名直链失败：{error}") from None
    return remote_path, url


__all__ = [
    "OpenListClient",
    "resolve_local_video",
    "upload_reference_video",
    "VIDEO_MAX_BYTES",
    "VIDEO_SUFFIXES",
]
