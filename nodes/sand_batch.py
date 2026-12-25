"""Sand AI offline batches (0.3 元/秒) as three ComfyUI nodes.

Why three nodes and not one: a batch runs on **idle capacity** with a 1h–168h
completion window and no SLA. A single node that waits for it would block
ComfyUI's only prompt queue for hours, lose everything on restart, and have no
resume point. So the work is split the way the service actually works:

    SandBatchSubmit   build JSONL → POST /v2/batches → return batch_id  (seconds)
    SandBatchFetch    query progress + pull settled rows → download     (seconds)
    SandBatchStatus   read-only progress, including a credit pause

A batch is billed **per row** at 0.3 元/秒: rows that never got dispatched are
not charged, and failed/expired rows are refunded — so submitting a big batch is
a low-risk way to queue an episode overnight.

The body here is Sand's **native v2** shape (`parts` / `aspectRatio` /
`generateAudio` / `enhancePrompt`), not the Ark-compatible one used by
`SandVideo`: batches accept the v2 schema, and v2 takes images/audio inline as
`data:` URIs (video would need a public URL or `asset://`).
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..ark.config import SAND
from ..ark.errors import ArkError
from .common import (
    COMMON_OPTIONS,
    PROFILE_INPUTS,
    client_for,
    collect_ref_images,
    merge_extra,
    model_id,
    AUTO_MODEL,
    output_dir,
    profile_input,
    safe_stem,
    tensor_to_data_url,
)
from .sand_video import MAX_REF_IMAGES, MAX_TEXT_CHARS, RATIOS, SAND_MODELS, SAND_RESOLUTION, TRISTATE, duration_for

#: Batch rows accept text plus reference media; the service caps images at 10.
BATCH_MODES = ["文生视频 / text", "参考素材 / reference"]

#: `completionWindow`: how long the platform may keep trying (1h–168h).
COMPLETION_WINDOWS = ["24h", "48h", "72h", "168h"]

#: Rows are settled in completion order, so a fetch is a partial list by design.
MAX_FETCH_ROWS = 50


def build_batch_body(
    *,
    model: str,
    prompt: str,
    mode: str,
    ratio: str,
    seconds: int,
    generate_audio: bool = True,
    enhance_prompt: str = TRISTATE[0],
    seed: int = -1,
    custom_model: str = "",
    refs: list[Any] | None = None,
) -> dict[str, Any]:
    """One row's `body`, in Sand's native v2 shape.

    Differs from `SandVideo`'s payload on purpose: v2 uses `parts` (not
    `content`), `aspectRatio` (not `ratio`) and camelCase booleans.
    """
    images = collect_ref_images(refs)
    if len(images) > MAX_REF_IMAGES:
        raise ArkError(f"参考图 {len(images)} 张，超过单任务上限 {MAX_REF_IMAGES} 张。")

    parts: list[dict[str, Any]] = []
    text = (prompt or "").strip()
    if len(text) > MAX_TEXT_CHARS:
        raise ArkError(f"提示词过长：{len(text)} 个字符，超过 Sand 单条 15,000 字符上限。")
    if text:
        parts.append({"type": "text", "text": text})
    if mode.startswith("参考"):
        if not images:
            raise ArkError("参考素材模式至少要接一张 ref_imageN（批量不支持首帧 / 尾帧）。")
        for image in images:
            parts.append({"type": "reference_image", "image": {"url": tensor_to_data_url(image)}})
    if not parts:
        raise ArkError("这一行是空的：要么写提示词，要么接参考图。")

    body: dict[str, Any] = {
        "model": model_id(model, custom_model, sand_models_default()),
        "parts": parts,
        "duration": int(seconds),
        "aspectRatio": ratio,
        "resolution": SAND_RESOLUTION,
        "generateAudio": bool(generate_audio),
    }
    # 注意：README 里说 body 支持可选 `watermark`，但实测（2026-12-08，magi-2）
    # 服务端逐行校验直接拒绝：`Invalid parameter 'watermark': is not supported.`
    # 所以这里**不下发**该字段，节点上也不提供开关——留一个永远 400 的输入没有意义。
    if enhance_prompt == TRISTATE[1]:
        body["enhancePrompt"] = True
    elif enhance_prompt == TRISTATE[2]:
        body["enhancePrompt"] = False
    if int(seed) >= 0:
        body["seed"] = int(seed)
    return body


def check_custom_id(value: str) -> str:
    """`custom_id` rules: non-blank, ≤64 code points, no control characters."""
    text = (value or "").strip()
    if not text:
        raise ArkError("custom_id 不能为空（它是把结果对回镜头的唯一依据）。")
    if len(text) > 64:
        raise ArkError(f"custom_id 最长 64 个字符，收到 {len(text)} 个：{text[:20]}…")
    if any(ord(ch) < 0x20 for ch in text):
        raise ArkError(f"custom_id 不能含控制字符：{text!r}")
    return text


def make_jsonl(rows: list[tuple[str, dict[str, Any]]]) -> bytes:
    """Build the UTF-8 JSONL the batch endpoint expects.

    Each line is exactly `{custom_id, body}`; ids must be unique inside the file
    (the service rejects the whole upload and points at the duplicated line).
    """
    if not rows:
        raise ArkError("没有可提交的行。")
    seen: set[str] = set()
    lines: list[str] = []
    for custom_id, body in rows:
        cid = check_custom_id(custom_id)
        if cid in seen:
            raise ArkError(f"custom_id 重复：{cid}（同一批次内必须唯一）")
        seen.add(cid)
        lines.append(json.dumps({"custom_id": cid, "body": body}, ensure_ascii=False, separators=(",", ":")))
    return ("\n".join(lines) + "\n").encode("utf-8")


def parse_results(text: str) -> list[dict[str, Any]]:
    """Rows of the result manifest; blank lines and trailing partials are skipped.

    The manifest is readable while the batch runs, so a transmission can end
    mid-line — that line is simply picked up by the next fetch.
    """
    rows: list[dict[str, Any]] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("custom_id"):
            rows.append(value)
    return rows


def summarize(progress: dict[str, Any], pause: Any = None) -> str:
    """One-line status for the node output (no secrets, no giant JSON)."""
    total = progress.get("total")
    done = progress.get("completed")
    ok = progress.get("succeeded")
    bad = progress.get("failed")
    running = progress.get("running")
    bits = []
    if total is not None:
        bits.append(f"{done if done is not None else '?'}/{total}")
    if ok is not None:
        bits.append(f"成功 {ok}")
    if bad:
        bits.append(f"失败 {bad}")
    if running:
        bits.append(f"执行中 {running}")
    if isinstance(pause, dict) and pause.get("reason"):
        bits.append(f"暂停：{pause['reason']}")
    return " · ".join(bits) or "无进度信息"


class SandBatchSubmit:
    """Open one offline batch (billed per row at 0.3 元/秒, idle capacity)."""

    CATEGORY = "ArkFlex/批量"
    DESCRIPTION = "离线批量提交：组 JSONL → POST /v2/batches → batch_id（0.3 元/秒，闲时算力）"
    FUNCTION = "submit"
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("batch_id", "info")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        start = sand_models_default()
        options = [AUTO_MODEL, *(SAND_MODELS if start in SAND_MODELS else [start, *SAND_MODELS])]
        return {
            "required": {
                "profile": profile_input("video", SAND, "sand"),
                "prompt": ("STRING", {"default": "", "multiline": True}),
                "model": (options, {"default": start, "tooltip": "具体模型版本在 ArkFlex 设置 → Sand AI 的「默认视频模型」里选；Studio 清单统一传「跟随插件设置 / auto」。"}),
                "mode": (BATCH_MODES, {"default": BATCH_MODES[0]}),
                "ratio": (RATIOS, {"default": "16:9", "tooltip": "输出画幅比例（必传）；adaptive = 让模型自动选比例。"}),
                "duration": ("INT", {"default": 5, "min": -1, "max": 30, "tooltip": "秒：4–30；-1 = 智能时长（由模型在支持范围内自选）。"}),
                "generate_audio": ("BOOLEAN", {"default": True}),
                "enhance_prompt": (TRISTATE, {"default": TRISTATE[0]}),
                "completion_window": (COMPLETION_WINDOWS, {"default": "72h",
                                                            "tooltip": "平台最长多久内继续派发；到期未派发的行不扣费。"}),
                "custom_id": ("STRING", {"default": "",
                                         "tooltip": "结果对齐用的业务标识（≤64 字符、批内唯一）。留空自动生成。"}),
                "idempotency_key": ("STRING", {"default": "",
                                               "tooltip": "重试安全：同一个 key 重发会返回原批次而不是新建（避免重复扣费）。留空自动生成。"}),
                "base_url_override": PROFILE_INPUTS["base_url_override"],
                "api_key_override": PROFILE_INPUTS["api_key_override"],
                "seed": COMMON_OPTIONS["seed"],
                "extra_json": COMMON_OPTIONS["extra_json"],
            },
            "optional": {
                "custom_model": ("STRING", {"default": "", "tooltip": "填了就用它（覆盖上面的模型）。"}),
                "ref_image1": ("IMAGE", {"tooltip": "可接批次：每帧成为一张 reference_image（服务端上限 10 张）。"}),
                "ref_image2": ("IMAGE",),
                "ref_image3": ("IMAGE",),
            },
        }

    def submit(
        self,
        profile: str,
        prompt: str,
        model: str,
        mode: str,
        ratio: str,
        duration: int,
        generate_audio: bool,
        enhance_prompt: str,
        completion_window: str,
        custom_id: str,
        idempotency_key: str,
        base_url_override: str,
        api_key_override: str,
        seed: int,
        extra_json: str,
        custom_model: str = "",
        ref_image1: Any = None,
        ref_image2: Any = None,
        ref_image3: Any = None,
    ):
        client, chosen = client_for(
            SAND,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        seconds = duration_for(0, duration, 24)
        body = build_batch_body(
            model=model,
            prompt=prompt,
            mode=mode,
            ratio=ratio,
            seconds=seconds,
            generate_audio=generate_audio,
            enhance_prompt=enhance_prompt,
            seed=seed,
            custom_model=custom_model,
            refs=[ref_image1, ref_image2, ref_image3],
        )
        body = merge_extra(body, extra_json)
        cid = check_custom_id(custom_id or f"arkflex-{uuid4().hex[:12]}")
        jsonl = make_jsonl([(cid, body)])
        key = (idempotency_key or "").strip() or f"arkflex-{uuid4().hex}"
        created = client.create_batch(
            jsonl,
            completion_window=completion_window,
            idempotency_key=key,
        )
        batch_id = str(created.get("id") or "").strip()
        if not batch_id:
            raise ArkError(f"创建批次后没有拿到 id：{json.dumps(created, ensure_ascii=False)[:300]}")
        info = json.dumps(
            {
                "batch_id": batch_id,
                "status": created.get("status"),
                "total": created.get("totalCount"),
                "completion_window": created.get("completionWindow"),
                "expires_at": created.get("expiresAt"),
                "custom_id": cid,
                "idempotency_key": key,
                "model": body["model"],
                "duration": seconds,
                "ratio": ratio,
                "profile": chosen.name,
                "jsonl_bytes": len(jsonl),
            },
            ensure_ascii=False,
        )
        return (batch_id, info)


class SandBatchFetch:
    """Pull settled rows and download them — never waits for the whole batch."""

    CATEGORY = "ArkFlex/批量"
    DESCRIPTION = "查进度并增量下载已结算的行；wait_seconds=0 只查一次，已下载的行不重复下载"
    FUNCTION = "fetch"
    RETURN_TYPES = ("STRING", "STRING", "STRING")
    RETURN_NAMES = ("paths", "status", "info")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "profile": profile_input("video", SAND, "sand"),
                "batch_id": ("STRING", {"default": "", "tooltip": "SandBatchSubmit 输出的 batch_id。"}),
                "wait_seconds": ("INT", {"default": 0, "min": 0, "max": 600,
                                         "tooltip": "0 = 只查一次就返回（推荐）；>0 则在预算内每 poll_seconds 再查一次，绝不无限等。"}),
                "poll_seconds": ("INT", {"default": 20, "min": 1, "max": 300}),
                "limit": ("INT", {"default": 4, "min": 1, "max": MAX_FETCH_ROWS,
                                  "tooltip": "这次最多下载几条已成功的行（结果清单是增量的，可以分次取）。"}),
                "download": ("BOOLEAN", {"default": True, "tooltip": "关闭则只统计，不下载（链接生产环境 30 天有效，建议尽早取）。"}),
                "output_format": (["mp4", "mov"], {"default": "mp4"}),
                "prefix": ("STRING", {"default": "sand-batch"}),
                "base_url_override": PROFILE_INPUTS["base_url_override"],
                "api_key_override": PROFILE_INPUTS["api_key_override"],
            }
        }

    def fetch(
        self,
        profile: str,
        batch_id: str,
        wait_seconds: int,
        poll_seconds: int,
        limit: int,
        download: bool,
        output_format: str,
        prefix: str,
        base_url_override: str,
        api_key_override: str,
    ):
        client, _ = client_for(
            SAND,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        bid = (batch_id or "").strip()
        if not bid:
            raise ArkError("batch_id 是空的：把 SandBatchSubmit 的 batch_id 接过来。")

        deadline = time.monotonic() + max(0, int(wait_seconds))
        state = client.get_batch(bid)
        while str(state.get("status") or "").lower() != "finished" and time.monotonic() < deadline:
            time.sleep(max(1, int(poll_seconds)))
            state = client.get_batch(bid)

        progress = state.get("progress") or {}
        rows = parse_results(client.batch_result(bid))
        target = Path(output_dir("video")) / safe_stem(prefix, "sand-batch") / safe_stem(bid, "batch")
        want_ext = "." + (output_format or "mp4").lower()

        paths: list[str] = []
        failed: list[str] = []
        pending = 0
        for row in rows:
            cid = str(row.get("custom_id") or "")
            if row.get("status") != "succeeded":
                if row.get("status") == "failed":
                    error = row.get("error") or {}
                    failed.append(f"{cid}:{error.get('code') or 'failed'}")
                else:
                    pending += 1
                continue
            if not download:
                continue
            output = row.get("output") or {}
            url = output.get("videoUrl") if isinstance(output, dict) else None
            if not isinstance(url, str) or not url:
                failed.append(f"{cid}:no-url")
                continue
            if len(paths) >= int(limit):
                continue
            filename = safe_stem(cid, "row") + want_ext
            existing = target / filename
            if existing.exists():
                paths.append(str(existing))
                continue
            paths.append(str(client.download(url, target, filename=filename)))

        status = f"{state.get('status') or 'unknown'} · {summarize(progress, state.get('pause'))}"
        info = json.dumps(
            {
                "batch_id": bid,
                "status": state.get("status"),
                "finish_reason": state.get("finishReason"),
                "progress": progress,
                "pause": state.get("pause"),
                "rows_in_manifest": len(rows),
                "downloaded": len(paths),
                "failed": failed[:10],
                "pending_rows": pending,
                "output_dir": str(target),
            },
            ensure_ascii=False,
        )
        return ("\n".join(paths), status, info)


class SandBatchStatus:
    """Read-only progress of one batch (also surfaces a credit pause)."""

    CATEGORY = "ArkFlex/批量"
    DESCRIPTION = "只读批次进度，含余额不足导致的 insufficient_credits 暂停"
    FUNCTION = "status"
    RETURN_TYPES = ("STRING", "STRING")
    RETURN_NAMES = ("status", "info")

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        return {
            "required": {
                "profile": profile_input("video", SAND, "sand"),
                "batch_id": ("STRING", {"default": ""}),
                "base_url_override": PROFILE_INPUTS["base_url_override"],
                "api_key_override": PROFILE_INPUTS["api_key_override"],
            }
        }

    def status(self, profile: str, batch_id: str, base_url_override: str, api_key_override: str):
        client, _ = client_for(
            SAND,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        bid = (batch_id or "").strip()
        if not bid:
            raise ArkError("batch_id 是空的。")
        state = client.get_batch(bid)
        progress = state.get("progress") or {}
        return (f"{state.get('status') or 'unknown'} · {summarize(progress, state.get('pause'))}",
                json.dumps(state, ensure_ascii=False)[:4000])


def sand_models_default() -> str:
    from ..ark.config import sand_models

    return sand_models()["video"]


__all__ = [
    "SandBatchSubmit",
    "SandBatchFetch",
    "SandBatchStatus",
    "BATCH_MODES",
    "COMPLETION_WINDOWS",
    "build_batch_body",
    "make_jsonl",
    "parse_results",
    "summarize",
]
