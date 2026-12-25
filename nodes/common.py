"""Pieces every Ark node shares: profile widgets, tensors, save paths."""
from __future__ import annotations

import base64
import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..ark.config import ARK, CUSTOM, OPENAI, SAND, defaults, profile_names, resolve
from ..ark.errors import ArkError

MAX_SEED = 2**31 - 1
#: Studio 清单/节点里表示「用插件设置里的默认模型」，不在工作流里写死模型版本。
AUTO_MODEL = "跟随插件设置 / auto"

PROFILE_TOOLTIPS = {
    ARK: "方舟接入面：standard (/api/v3) 或 agent-plan (/api/plan/v3)；两者 Key 与可访问模型都不通用。",
    SAND: "Sand AI（Magi）的组织级连接；Key 在「插件设置 → Sand AI」里填，地址默认走它的方舟兼容端点。",
}


def profile_input(kind: str = "image", provider: str = ARK, start: str | None = None):
    """A `profile` combo whose default follows `defaults.<kind>` in config.json.

    A key can lack access to a model on one surface (Ark answers 404), so the
    starting value should be whatever the user configured as their default rather
    than a hard-coded `standard`.
    """
    if start is None:
        try:
            start = defaults().get(kind, "standard")
        except Exception:
            start = "standard"
    options = profile_names(provider)
    if start not in options:
        start = options[0]
    return (options, {"default": start, "tooltip": PROFILE_TOOLTIPS.get(provider, "")})


PROFILE_INPUTS = {
    "profile": profile_input("image"),
    "base_url_override": ("STRING", {"default": "", "tooltip": "留空则用 profile 的地址；填了则覆盖（例如自己代理的兼容地址）。"}),
    "api_key_override": ("STRING", {"default": "", "tooltip": "留空则用 config.json / ARK_API_KEY；填了则只对本节点生效。"}),
}

COMMON_OPTIONS = {
    "seed": ("INT", {"default": -1, "min": -1, "max": MAX_SEED, "tooltip": "-1 表示不传，由服务端随机。"}),
    "watermark": ("BOOLEAN", {"default": False}),
    "extra_json": ("STRING", {"default": "", "multiline": True, "tooltip": "可选的 JSON，浅合并进请求体，用于试验新参数而不用改代码。"}),
    "timeout": ("INT", {"default": 900, "min": 30, "max": 7200, "tooltip": "视频任务最长等待秒数。"}),
    "poll_seconds": ("INT", {"default": 2, "min": 1, "max": 30}),
}


def client_for(provider: str, *, kind: str = "image", profile: str | None = None,
               base_url_override: str = "", api_key_override: str = ""):
    """Build a client for one node call, explaining what is missing."""
    from ..ark.client import ArkClient

    endpoint = resolve(
        provider,
        profile=profile,
        base_url_override=base_url_override,
        api_key_override=api_key_override,
        kind=kind,
    )
    if not endpoint.base_url:
        raise ArkError("没有 base_url：请在节点上填接口地址，或在插件设置里配置一个连接。")
    if not endpoint.api_key:
        hint = {
            ARK: "插件设置 → 方舟 Ark → 密钥",
            SAND: "插件设置 → Sand AI → API Key（或设环境变量 SAND_API_KEY）",
        }.get(provider, "插件设置 → OpenAI 兼容 → 连接")
        raise ArkError(f"没有 API Key：请在{hint}里填一次（会保存进插件目录的 config.json）。")
    return ArkClient(endpoint.base_url, endpoint.api_key), endpoint


def model_id(model: str, custom_model: str = "", default_model: str = "") -> str:
    """Resolve the model id: custom_model > concrete model > AUTO_MODEL/blank → plugin default."""
    chosen = (custom_model or "").strip()
    if not chosen:
        picked = (model or "").strip()
        if not picked or picked == AUTO_MODEL:
            picked = (default_model or "").strip()
        chosen = picked
    if not chosen:
        raise ArkError("没有模型：请选择 model，或在 custom_model 里直接填模型 / 端点 id。")
    return chosen


def merge_extra(payload: dict, extra_json: str) -> dict:
    """Shallow-merge a user's JSON over the built payload."""
    text = (extra_json or "").strip()
    if not text:
        return payload
    try:
        extra = json.loads(text)
    except ValueError as error:
        raise ArkError(f"extra_json 不是合法 JSON：{error}") from None
    if not isinstance(extra, dict):
        raise ArkError("extra_json 必须是一个 JSON 对象，例如 {\"some_flag\": true}。")
    payload.update(extra)
    return payload


def tensor_to_png(image: Any, fmt: str = "PNG") -> tuple[bytes, str]:
    """Encode one ComfyUI IMAGE tensor (1,H,W,C float 0..1) as (bytes, mime).

    Two consumers: the JSON path wraps these bytes in a data URL (Ark and most
    OpenAI-compatible relays accept that), and the multipart path uploads them to
    `/images/edits` as files.
    """
    try:
        import numpy as np
        from PIL import Image
        import torch  # noqa: F401  (ComfyUI always provides it)
    except Exception as error:  # pragma: no cover - depends on the host
        raise ArkError(f"编码图片失败（缺少 torch/numpy/Pillow）：{error}") from None
    array = image[0] if getattr(image, "ndim", 0) == 4 else image
    if getattr(array, "requires_grad", False):
        array = array.detach()
    if hasattr(array, "mul"):
        # torch's `to` wants device/dtype keywords; `.to("cpu", "uint8")` is invalid.
        pixels = array.mul(255).clamp(0, 255).to(device="cpu", dtype=torch.uint8).numpy()
    else:
        pixels = np.clip(array, 0, 1) * 255
    buffer = io.BytesIO()
    Image.fromarray(np.asarray(pixels, dtype=np.uint8)).save(buffer, format=fmt)
    return buffer.getvalue(), ("image/png" if fmt.upper() == "PNG" else "image/jpeg")


def tensor_to_data_url(image: Any, fmt: str = "PNG") -> str:
    """The same bytes as a `data:` URL, which Ark accepts for reference images."""
    blob, mime = tensor_to_png(image, fmt)
    return f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"


#: Audio formats the video APIs accept, and the MIME each maps to.
AUDIO_MIME = {".wav": "audio/wav", ".mp3": "audio/mpeg"}
AUDIO_MAX_BYTES = 15 * 1024 * 1024


def audio_file_to_data_url(path: str, *, limit: int = AUDIO_MAX_BYTES) -> str:
    """Inline a local WAV/MP3 as `data:audio/...;base64,...`.

    Audio is the one media type both Ark and Sand accept inline; video is not, so
    a local video has to be uploaded or hosted instead. The doc limit is 15 MB per
    file — checked here so an oversized file fails with a clear message instead of
    a 400 from the service.
    """
    file_path = Path(str(path)).expanduser()
    if not file_path.is_file():
        raise ArkError(f"找不到参考音频文件：{file_path}")
    mime = AUDIO_MIME.get(file_path.suffix.lower())
    if not mime:
        raise ArkError(f"参考音频只支持 WAV / MP3，收到 {file_path.suffix or '(无扩展名)'}。")
    blob = file_path.read_bytes()
    if len(blob) > limit:
        raise ArkError(f"参考音频 {len(blob) / 1048576:.1f} MB，超过单文件上限 {limit // 1048576} MB。")
    return f"data:{mime};base64,{base64.b64encode(blob).decode('ascii')}"


def split_image_batch(image: Any) -> list:
    """One ComfyUI `IMAGE` may be a batch: return its frames as separate images.

    ComfyUI has no "dynamic number of input sockets", but an IMAGE socket can
    carry a batch — which is how a user chains `ImageBatch` (or Load Image with a
    batch) to feed an arbitrary number of reference images into one slot. The
    encoder itself only reads frame 0, so callers that want *every* frame must
    split here first; otherwise extra reference images would be silently dropped.
    """
    if image is None:
        return []
    ndim = getattr(image, "ndim", 0)
    if ndim == 4:
        try:
            count = int(image.shape[0])
        except Exception:  # pragma: no cover - exotic tensor
            return [image]
        return [image[index] for index in range(count)]
    return [image]


def collect_ref_images(slots: Any) -> list:
    """Flatten reference sockets into a list, expanding batches and skipping empties."""
    out: list = []
    for slot in slots or []:
        out.extend(split_image_batch(slot))
    return out


def output_dir(kind: str) -> Path:
    """ComfyUI's output folder when running inside it, else a temp folder."""
    try:
        import folder_paths  # type: ignore

        root = Path(folder_paths.get_output_directory())
    except Exception:
        root = Path(tempfile.gettempdir()) / "comfyui-output"
    target = root / "ark" / kind
    target.mkdir(parents=True, exist_ok=True)
    return target


def safe_stem(value: str, fallback: str = "ark") -> str:
    keep = [ch for ch in (value or "") if ch.isalnum() or ch in "-_."]
    text = "".join(keep).strip("._-")
    return text[:60] or fallback


def video_ext(url: str, output_format: str) -> str:
    suffix = os.path.splitext(url.split("?")[0])[1].lower()
    if suffix in (".mp4", ".mov", ".webm"):
        return suffix
    return ".mov" if (output_format or "").lower() == "mov" else ".mp4"


__all__ = [
    "CUSTOM",
    "PROFILE_INPUTS",
    "COMMON_OPTIONS",
    "client_for",
    "model_id",
    "merge_extra",
    "tensor_to_png",
    "tensor_to_data_url",
    "output_dir",
    "safe_stem",
    "video_ext",
]
