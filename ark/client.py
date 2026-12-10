"""The HTTP side: JSON calls, async video tasks, and file downloads.

Standard library only, so the package installs with no requirements and its
tests run on a bare interpreter.
"""
from __future__ import annotations

import json
import mimetypes
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlsplit
from uuid import uuid4

from .errors import ArkError, explain, task_failure

def _dashscope_failure(task: dict) -> str:
    """DashScope 的失败信息在 output.code/message 里，也在顶层 code/message 里。"""
    output = task.get("output") if isinstance(task, dict) else None
    code = (output or {}).get("code") or (task or {}).get("code") or ""
    message = (output or {}).get("message") or (task or {}).get("message") or ""
    if code or message:
        return f"任务失败{f'（{code}）' if code else ''}：{message or '无描述'}"
    snippet = json.dumps(task, ensure_ascii=False)[:300] if isinstance(task, dict) else str(task)
    return f"任务失败且没有错误详情：{snippet}"


#: Generation tasks can legitimately take minutes; this bounds the poll loop.
DEFAULT_TASK_TIMEOUT = 1_800.0
DEFAULT_POLL_SECONDS = 2.0


def build_multipart(
    fields: dict[str, str],
    images: list[tuple[str, bytes, str]],
    boundary: str,
    field: str = "image[]",
) -> bytes:
    """A `multipart/form-data` body: text fields first, then the file parts.

    Split out so the wire format can be tested without a server. `field` is the
    part name: `/images/edits` wants `image[]`, Sand AI's asset upload wants
    `file`.
    """
    body = bytearray()
    for name, value in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
    for filename, blob, mime in images:
        body += (
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
        body += blob + b"\r\n"
    body += f"--{boundary}--\r\n".encode("utf-8")
    return bytes(body)


class ArkClient:
    """One profile's worth of access to Ark."""

    def __init__(self, base_url: str, api_key: str, *, timeout: float = 120.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    # ── transport ────────────────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request(self, method: str, path: str, payload: dict | None, *, timeout: float | None = None) -> dict:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, headers=self._headers(), method=method)
        return self._send(request, url, timeout)

    def _send(self, request: urllib.request.Request, url: str, timeout: float | None) -> dict:
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                text = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            raise ArkError(explain(error.code, body, self.base_url)) from None
        except urllib.error.URLError as error:
            raise ArkError(f"无法连接 {self.base_url}：{error.reason}") from None
        if not text.strip():
            return {}
        try:
            value = json.loads(text)
        except ValueError:
            raise ArkError(f"接口返回的不是 JSON（{url}）：{text[:200]}") from None
        if isinstance(value, dict) and isinstance(value.get("error"), dict):
            # A 200 with an embedded error still means the call failed.
            raise ArkError(f"接口返回错误：{json.dumps(value['error'], ensure_ascii=False)[:300]}")
        return value if isinstance(value, dict) else {"data": value}

    def images_edits(
        self,
        fields: dict[str, str],
        images: list[tuple[str, bytes, str]],
        *,
        timeout: float = 300.0,
    ) -> dict:
        """`multipart/form-data` upload to `/images/edits` (strict OpenAI shape).

        Relays that accept data URLs in a JSON body should use `refs_mode: json`
        instead; this path exists for the real OpenAI edits endpoint.
        """
        boundary = f"----arkflex{os.urandom(8).hex()}"
        body = build_multipart(fields, images, boundary)

        headers = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        url = f"{self.base_url}/images/edits"
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        return self._send(request, url, timeout)

    def post(self, path: str, payload: dict, *, timeout: float | None = None) -> dict:
        return self._request("POST", path, payload, timeout=timeout)

    def get(self, path: str, *, timeout: float | None = None) -> dict:
        return self._request("GET", path, None, timeout=timeout)

    # ── media generation ─────────────────────────────────────────────────

    def images(self, payload: dict) -> dict:
        """Synchronous image generation."""
        return self.post("/images/generations", payload, timeout=300.0)

    def submit_video(self, payload: dict) -> str:
        """Create one async video task; returns its id."""
        result = self.post("/contents/generations/tasks", payload)
        task_id = result.get("id") or result.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise ArkError(f"创建视频任务后没有拿到任务 id：{json.dumps(result, ensure_ascii=False)[:300]}")
        return task_id

    def wait_video(
        self,
        task_id: str,
        *,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        timeout: float = DEFAULT_TASK_TIMEOUT,
        on_tick: Callable[[dict], None] | None = None,
    ) -> dict:
        """Poll a task until it succeeds, fails, or the wait runs out."""
        deadline = time.monotonic() + max(1.0, timeout)
        last: dict = {}
        while time.monotonic() < deadline:
            last = self.get(f"/contents/generations/tasks/{task_id}")
            status = str(last.get("status") or "").lower()
            if on_tick is not None:
                on_tick(last)
            if status in ("succeeded", "success", "completed", "done"):
                return last
            # `expired` is Sand AI's terminal state for a task that ran out of
            # time; Ark spells the same thing `failed`, so both stop the loop.
            if status in ("failed", "error", "cancelled", "canceled", "expired", "timeout"):
                raise ArkError(task_failure(last))
            time.sleep(max(0.2, poll_seconds))
        raise ArkError(
            f"视频任务等待超时（{int(timeout)} 秒，任务 {task_id}，最后状态 {last.get('status') or '未知'}）。"
            "任务可能仍在方舟侧运行，可稍后用任务 id 重新查询。"
        )

    # ── files ────────────────────────────────────────────────────────────

    def asset_origin(self) -> str:
        """`/v1/assets` lives at the service origin — not under the compat prefix.

        Sand's Ark-compatible surface is `/compatible/ark/api/v3`, while its
        asset upload is `/v1/assets` on the same host. A base_url_override that
        proxies only the compat prefix therefore has to expose `/v1/assets` too.
        """
        parts = urlsplit(self.base_url)
        return f"{parts.scheme}://{parts.netloc}"

    def upload_asset(self, file_path: str | Path, *, timeout: float = 600.0) -> str:
        """Upload one local file to Sand AI's asset store; returns its id.

        Needed for media the generation API will not take inline: reference
        **video** has no base64 form, so it must be uploaded first and referenced
        as `asset://<id>`.
        """
        path = Path(str(file_path)).expanduser()
        if not path.is_file():
            raise ArkError(f"找不到要上传的素材文件：{path}")
        blob = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        boundary = "----arkflex" + uuid4().hex
        body = build_multipart({}, [(path.name, blob, mime)], boundary, field="file")
        url = f"{self.asset_origin()}/v1/assets"
        result = self._send(
            urllib.request.Request(
                url,
                data=body,
                headers={
                    **({"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}),
                    "Content-Type": f"multipart/form-data; boundary={boundary}",
                    "Accept": "application/json",
                },
                method="POST",
            ),
            url,
            timeout,
        )
        asset_id = result.get("id")
        if asset_id is None or str(asset_id).strip() == "":
            raise ArkError(f"素材上传后没有拿到 id：{json.dumps(result, ensure_ascii=False)[:300]}")
        return str(asset_id)

    # ── Aliyun Model Studio (DashScope async tasks) ──────────────────────
    # HappyWan 在业务空间专属域名上，采用「创建任务 → 轮询」；创建请求必须带
    # `X-DashScope-Async: enable`，否则报 "does not support synchronous calls"。

    DASHSCOPE_TASK_PATH = "/api/v1/services/aigc/video-generation/video-synthesis"

    def submit_dashscope_task(self, payload: dict, *, timeout: float = 120.0) -> str:
        """Create one async DashScope video task; returns its `task_id`."""
        headers = self._auth_headers(
            {"Content-Type": "application/json", "Accept": "application/json", "X-DashScope-Async": "enable"}
        )
        url = f"{self.base_url}{self.DASHSCOPE_TASK_PATH}"
        result = self._send(
            urllib.request.Request(
                url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers, method="POST"
            ),
            url,
            timeout,
        )
        output = result.get("output") if isinstance(result.get("output"), dict) else {}
        task_id = output.get("task_id") or result.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            raise ArkError(f"创建 DashScope 任务后没有拿到 task_id：{json.dumps(result, ensure_ascii=False)[:300]}")
        return task_id

    def get_dashscope_task(self, task_id: str, *, timeout: float = 60.0) -> dict:
        """One poll: the raw task document (`output.task_status` 是大写状态）。"""
        url = f"{self.base_url}/api/v1/tasks/{quote(str(task_id), safe='')}"
        return self._send(
            urllib.request.Request(url, headers=self._auth_headers({"Accept": "application/json"}), method="GET"),
            url,
            timeout,
        )

    def wait_dashscope_task(
        self,
        task_id: str,
        *,
        poll_seconds: float = 15.0,
        timeout: float = 1_800.0,
        on_tick: Callable[[dict], None] | None = None,
    ) -> dict:
        """Poll until SUCCEEDED / FAILED / CANCELED / UNKNOWN (or the wait runs out)."""
        deadline = time.monotonic() + max(1.0, timeout)
        last: dict = {}
        while time.monotonic() < deadline:
            last = self.get_dashscope_task(task_id)
            output = last.get("output") if isinstance(last.get("output"), dict) else {}
            status = str(output.get("task_status") or last.get("task_status") or "").upper()
            if on_tick is not None:
                on_tick(last)
            if status in ("SUCCEEDED", "SUCCESS", "COMPLETED"):
                return last
            if status in ("FAILED", "CANCELED", "CANCELLED", "UNKNOWN"):
                raise ArkError(_dashscope_failure(last))
            time.sleep(max(1.0, poll_seconds))
        output = last.get("output") if isinstance(last.get("output"), dict) else {}
        raise ArkError(
            f"任务等待超时（{int(timeout)} 秒，task {task_id}，最后状态 {output.get('task_status') or '未知'}）。"
            "任务可能仍在跑，task_id 24 小时内可用重新查询。"
        )

    # ── offline batches (Sand AI) ────────────────────────────────────────
    # Batch submits a JSONL of tasks and lets the platform run them on idle
    # capacity (1h–168h window, no SLA). It lives at the **service origin**
    # (`/v2/batches`), next to `/v1/assets`, not under the Ark-compatible prefix.

    def _auth_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _batch_url(self, suffix: str = "") -> str:
        return f"{self.asset_origin()}/v2/batches{suffix}"

    def create_batch(
        self,
        jsonl: bytes,
        *,
        filename: str = "input.jsonl",
        completion_window: str = "72h",
        idempotency_key: str | None = None,
        timeout: float = 600.0,
    ) -> dict:
        """Upload one JSONL and open a batch; returns its id/status/progress stub.

        `Idempotency-Key` matters here: a lost response would otherwise make a
        caller open (and get billed for) a second identical batch.
        """
        boundary = "----arkflex" + uuid4().hex
        body = build_multipart(
            {"completionWindow": completion_window},
            [(filename, jsonl, "application/x-ndjson")],
            boundary,
            field="file",
        )
        url = self._batch_url()
        headers = self._auth_headers(
            {
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Accept": "application/json",
            }
        )
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return self._send(urllib.request.Request(url, data=body, headers=headers, method="POST"), url, timeout)

    def get_batch(self, batch_id: str, *, timeout: float = 60.0) -> dict:
        """Status + progress of one batch (also reports a credit pause)."""
        url = self._batch_url("/" + quote(str(batch_id), safe=""))
        return self._send(
            urllib.request.Request(url, headers=self._auth_headers({"Accept": "application/json"}), method="GET"),
            url,
            timeout,
        )

    def batch_result(self, batch_id: str, *, timeout: float = 300.0) -> str:
        """The result manifest as raw NDJSON.

        Readable **while the batch is still running**: it returns the rows that
        have settled so far, so a caller can download results incrementally
        instead of waiting for the whole batch.
        """
        url = self._batch_url("/" + quote(str(batch_id), safe="") + "/result")
        request = urllib.request.Request(
            url, headers=self._auth_headers({"Accept": "application/x-ndjson"}), method="GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8", "replace")
            raise ArkError(explain(error.code, body, self.base_url)) from None
        except urllib.error.URLError as error:
            raise ArkError(f"无法连接 {url}：{error.reason}") from None

    def download(self, url: str, dest_dir: Path, *, filename: str | None = None, timeout: float = 600.0) -> Path:
        """Stream one produced file into `dest_dir` and return its path."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        name = filename or os.path.basename(url.split("?")[0]) or "ark-output.bin"
        path = dest_dir / name
        stem, suffix = path.stem, path.suffix
        index = 1
        while path.exists():
            path = dest_dir / f"{stem}-{index}{suffix}"
            index += 1
        request = urllib.request.Request(url, headers={"Accept": "*/*"}, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response, path.open("wb") as handle:
                while True:
                    chunk = response.read(1 << 20)
                    if not chunk:
                        break
                    handle.write(chunk)
        except urllib.error.HTTPError as error:
            raise ArkError(f"下载生成结果失败（HTTP {error.code}）：{url}") from None
        except urllib.error.URLError as error:
            raise ArkError(f"下载生成结果失败：{error.reason}（{url}）") from None
        return path
