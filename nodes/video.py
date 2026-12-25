"""Video generation on Volcengine Ark (Seedance family)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..ark.config import ARK, ark_models, loaded_config
from ..ark.errors import ArkError
from ..ark.openlist import upload_reference_video
from .common import (
    COMMON_OPTIONS,
    PROFILE_INPUTS,
    audio_file_to_data_url,
    client_for,
    collect_ref_images,
    profile_input,
    merge_extra,
    model_id,
    AUTO_MODEL,
    output_dir,
    safe_stem,
    tensor_to_data_url,
    video_ext,
)

try:  # ComfyUI >= 0.3 exposes the VIDEO type; older hosts get a path only.
    from comfy_api.latest import VideoFromFile

    HAS_VIDEO_TYPE = True
except Exception:  # pragma: no cover - depends on the host
    HAS_VIDEO_TYPE = False

VIDEO_MODELS = [
    "doubao-seedance-2-6-flash-261215",
    "doubao-seedance-2-6-261215",
    "doubao-seedance-2-5-flash-261115",
    "doubao-seedance-2-5-260628",
    "doubao-seedance-2-0-260128",
    "doubao-seedance-2-0-fast-260128",
    "doubao-seedance-2-0-mini",
    "doubao-seedance-1-5-pro-251215",
    "doubao-seedance-1-0-pro-250528",
]

MODES = ["文生视频 / text", "首帧 / first_frame", "首尾帧 / first_and_last", "参考素材 / reference", "视频编辑 / edit"]
RESOLUTIONS = ["480p", "720p", "1080p"]
RATIOS = ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9", "adaptive"]

#: Ark takes a ratio and a resolution tier, while a caller like
#: `dsh-short-video-studio` computes a pixel frame per aspect ratio. These two
#: helpers are the bridge, and they are pure so the mapping is testable.
_ASPECTS = [
    ("16:9", 16 / 9),
    ("9:16", 9 / 16),
    ("1:1", 1.0),
    ("4:3", 4 / 3),
    ("3:4", 3 / 4),
    ("21:9", 21 / 9),
]


def ratio_for(width: int, height: int, fallback: str = "16:9") -> str:
    """The Ark ratio closest to the requested pixel frame."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return fallback
    target = w / h
    return min(_ASPECTS, key=lambda pair: abs(pair[1] - target))[0]


def resolution_for(width: int, height: int, fallback: str = "720p") -> str:
    """The Ark resolution tier implied by the long side of the requested frame."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return fallback
    long_side = max(w, h)
    if long_side >= 1920:
        return "1080p"
    if long_side >= 1280:
        return "720p"
    return "480p"


def supported_resolution(model: str, resolution: str) -> str:
    """Lift a tier the chosen Seedance model does not offer to the nearest one it does.

    Seedance-2.6 and 2.6-flash start at 720p (no 480p); 2.6-flash tops out at
    1080p. A caller mapping a small pixel frame would otherwise ask for 480p
    and get a 400 from the service.
    """
    name = (model or "").lower()
    if name.startswith("doubao-seedance-2-6"):
        if resolution == "480p":
            return "720p"
        if resolution == "4k" and "flash" in name:
            return "1080p"
    return resolution


def duration_for(length: int, duration: int, fps: int = 24) -> int:
    """Seconds from either an explicit frame count or the duration widget.

    Ark accepts 4–30 s; a frame count is what flows through a shot table, so it
    wins when present.
    """
    frames = int(length or 0)
    if frames > 0:
        seconds = round(frames / max(1, fps))
    else:
        seconds = int(duration or 5)
    return max(4, min(30, seconds))


def build_content(
    *,
    prompt: str,
    mode: str,
    first_frame: Any = None,
    last_frame: Any = None,
    refs: list[Any] | None = None,
    ref_video: str = "",
    ref_audio: str = "",
) -> list[dict[str, Any]]:
    """The `content` array Ark expects, for the chosen conditioning mode.

    Ark documents three **mutually exclusive** task types: first-frame,
    first+last-frame, and omni-reference (images + video + audio). Mixing them is
    rejected locally rather than by the service. `ref_video` / `ref_audio` are
    already-resolved strings: a public HTTPS URL or `asset://<id>` for video, and
    for audio also a `data:audio/...;base64,` URL (audio may be inlined; video
    may not).
    """
    text = (prompt or "").strip()
    content: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []

    def image_part(image: Any, role: str) -> dict[str, Any]:
        return {
            "type": "image_url",
            "image_url": {"url": tensor_to_data_url(image)},
            "role": role,
        }

    images = collect_ref_images(refs)
    has_reference = bool(images) or bool(ref_video) or bool(ref_audio)

    if mode.startswith("首帧") or mode.startswith("首尾帧"):
        if has_reference:
            raise ArkError(
                "首帧 / 首尾帧与「全模态参考」在方舟是互斥场景：要混参考图/视频/音频请切到「参考素材」模式。"
            )
        if mode.startswith("首帧"):
            if first_frame is None:
                raise ArkError("首帧模式需要接一张 first_frame 图片。")
            content.append(image_part(first_frame, "first_frame"))
        else:
            if first_frame is None or last_frame is None:
                raise ArkError("首尾帧模式需要同时接 first_frame 与 last_frame。")
            content.append(image_part(first_frame, "first_frame"))
            content.append(image_part(last_frame, "last_frame"))
    elif mode.startswith("参考") or mode.startswith("视频编辑"):
        if mode.startswith("视频编辑") and not ref_video:
            raise ArkError("视频编辑模式需要一段待编辑视频（ref_video_path 或 ref_video_url）。")
        # A reference socket may carry a batch: expand it so every frame becomes
        # its own reference image (ComfyUI has no dynamic socket count).
        if not has_reference:
            raise ArkError("参考素材模式至少需要接一张 ref_imageN，或填一段参考视频 / 参考音频。")
        for image in images:
            content.append(image_part(image, "reference_image"))
        if ref_video:
            content.append({"type": "video_url", "role": "reference_video", "video_url": {"url": ref_video}})
        if ref_audio:
            content.append({"type": "audio_url", "role": "reference_audio", "audio_url": {"url": ref_audio}})
    if not content:
        raise ArkError("提示词是空的：文生视频至少要写一句描述。")
    return content


class ArkVideo:
    """One async Seedance task, downloaded and returned as a VIDEO."""

    CATEGORY = "ArkFlex/视频"
    DESCRIPTION = "方舟 Seedance：文生 / 首帧 / 首尾帧 / 参考素材 / 视频编辑（参考图可接批次，参考视频可走 OpenList）"
    FUNCTION = "generate"
    RETURN_NAMES = ("video", "path") if HAS_VIDEO_TYPE else ("path",)
    RETURN_TYPES = ("VIDEO", "STRING") if HAS_VIDEO_TYPE else ("STRING",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        from ..ark.config import ark_models, loaded_config

        default_model = ark_models(loaded_config())["video"]
        options = [AUTO_MODEL, *(VIDEO_MODELS if default_model in VIDEO_MODELS else [default_model, *VIDEO_MODELS])]
        return {
            "required": {
                "profile": profile_input("video"),
                "prompt": ("STRING", {"default": "", "multiline": True}),
                "model": (options, {"default": default_model, "tooltip": "具体模型版本在 ArkFlex 设置 → 方舟 Ark 的「默认视频模型」里选；Studio 清单统一传「跟随插件设置 / auto」。「自定义 / custom」或 custom_model 可覆盖。"}),
                "mode": (MODES, {"default": MODES[0]}),
                "resolution": (RESOLUTIONS, {"default": "720p", "tooltip": "Seedance-2.6 系列没有 480p：选 480p 会自动升到 720p；2.6-flash 只支持 720p / 1080p。"}),
                "ratio": (RATIOS, {"default": "16:9"}),
                "duration": ("INT", {"default": 5, "min": -1, "max": 30, "tooltip": "秒（4–30）；-1 = 智能时长（视频编辑 / edit 必须为 -1，输出跟随待编辑视频）。有 length 时先按帧数换算为秒，edit 模式仍强制 -1。"}),
                "width": ("INT", {"default": 0, "min": 0, "max": 4096,
                                  "tooltip": "0 = 用 ratio；由流程按画布比例推导时填这里（两者都要 >0），会自动映射到最接近的 ratio 与分辨率档。"}),
                "height": ("INT", {"default": 0, "min": 0, "max": 4096}),
                "length": ("INT", {"default": 0, "min": 0, "max": 1200,
                                   "tooltip": "0 = 用 duration（秒）。填帧数时按 fps 换算成秒（4–30 秒）。"}),
                "fps": ("INT", {"default": 24, "min": 1, "max": 60}),
                "generate_audio": ("BOOLEAN", {"default": True}),
                "output_format": (["mp4", "mov"], {"default": "mp4"}),
                "base_url_override": PROFILE_INPUTS["base_url_override"],
                "api_key_override": PROFILE_INPUTS["api_key_override"],
                "seed": COMMON_OPTIONS["seed"],
                "watermark": COMMON_OPTIONS["watermark"],
                "timeout": COMMON_OPTIONS["timeout"],
                "poll_seconds": COMMON_OPTIONS["poll_seconds"],
                "extra_json": COMMON_OPTIONS["extra_json"],
            },
            "optional": {
                "custom_model": ("STRING", {"default": "", "tooltip": "填了就用它（端点 id 或新模型名）。"}),
                "first_frame": ("IMAGE",),
                "last_frame": ("IMAGE",),
                "ref_image1": ("IMAGE", {"tooltip": "可接批次（ImageBatch）：批次里的每一帧都会成为一张参考图。Seedance-2.6 / 2.5 上限 30 张，2.6-flash / 2.5-flash 10 张，2.0 系列 9 张。"}),
                "ref_image2": ("IMAGE",),
                "ref_image3": ("IMAGE",),
                "ref_video_url": ("STRING", {"default": "", "tooltip": "参考视频：公网 HTTPS 直链或 asset://<素材ID>。方舟不接受内联视频、也不支持用 Bearer Key 直接上传本地文件（要进素材库得走 OpenAPI 签名）。\n本地文件请用 ref_video_path，经 OpenList 上传到百度网盘后自动换成签名直链。"}),
                "ref_video_path": ("STRING", {"default": "", "tooltip": "本地参考视频（MP4/MOV，2–30 秒，≤200MB）：绝对路径或 ComfyUI input 目录下的文件名。相同内容的视频复用已上传的文件（内容寻址）；填了会先经 OpenList 上传到百度网盘，再用返回的签名直链；与 ref_video_url 二选一，仅「参考素材」或「视频编辑 / edit」模式生效。需先在 插件设置 → OpenList 配置地址与 Token。"}),
                "ref_audio_url": ("STRING", {"default": "", "tooltip": "参考音频：公网 HTTPS / asset://<素材ID> / 已内联的 data:audio/...;base64。"}),
                "ref_audio_path": ("STRING", {"default": "", "tooltip": "或填本地 WAV/MP3 路径（≤15MB），节点会内联成 data URL —— 音频是方舟唯一允许内联的媒体。"}),
            },
        }

    def generate(
        self,
        profile: str,
        prompt: str,
        model: str,
        mode: str,
        resolution: str,
        ratio: str,
        duration: int,
        width: int,
        height: int,
        length: int,
        fps: int,
        generate_audio: bool,
        output_format: str,
        base_url_override: str,
        api_key_override: str,
        seed: int,
        watermark: bool,
        timeout: int,
        poll_seconds: int,
        extra_json: str,
        custom_model: str = "",
        first_frame: Any = None,
        last_frame: Any = None,
        ref_image1: Any = None,
        ref_image2: Any = None,
        ref_image3: Any = None,
        ref_video_url: str = "",
        ref_audio_url: str = "",
        ref_audio_path: str = "",
        ref_video_path: str = "",
    ):
        client, chosen = client_for(
            ARK,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        if not chosen.is_ark:
            raise ArkError(
                f"视频只支持火山方舟入口；「{chosen.name}」不是方舟连接（{chosen.base_url}）。"
                "请给视频节点选 standard 或 agent-plan。"
            )
        local_video = (ref_video_path or "").strip()
        hosted_video = (ref_video_url or "").strip()
        if local_video and hosted_video:
            raise ArkError("参考视频二选一：ref_video_url（已托管的公网直链）或 ref_video_path（本地文件走 OpenList 上传），不要同时填。")
        uploaded_video = None
        edit_mode = mode.startswith("视频编辑")
        if local_video:
            if not (mode.startswith("参考") or edit_mode):
                raise ArkError("ref_video_path 只在「参考素材 / reference」或「视频编辑 / edit」模式下生效；其它模式请留空。")
            uploaded_video, hosted_video = upload_reference_video(local_video)
        if edit_mode and not hosted_video:
            raise ArkError("视频编辑模式需要一段待编辑视频：请填 ref_video_path（本地文件走 OpenList 上传）或 ref_video_url。")
        ratio_value = ratio_for(width, height, ratio)
        model_name = model_id(model, custom_model, ark_models(loaded_config())["video"])
        resolution_value = supported_resolution(model_name, resolution_for(width, height, resolution))
        seconds = duration_for(length, duration, fps)
        if edit_mode:
            # Seedance 2.6 edit: ratio must be adaptive, duration must be -1 (output follows source)
            ratio_value = "adaptive"
            seconds = -1
        first_frame_mode = mode in (MODES[1], MODES[2])
        payload: dict[str, Any] = {
            "model": model_name,
            "content": build_content(
                prompt=prompt,
                mode=mode,
                first_frame=first_frame,
                last_frame=last_frame,
                refs=[ref_image1, ref_image2, ref_image3],
                # 本地视频先经 OpenList 上传换签名直链；也接受用户已托管的 URL / asset://。
                ref_video=hosted_video,
                ref_audio=(ref_audio_url or "").strip()
                or (audio_file_to_data_url(ref_audio_path.strip()) if (ref_audio_path or "").strip() else ""),
            ),
            "resolution": resolution_value,
            "duration": seconds,
            "generate_audio": bool(generate_audio),
            "watermark": bool(watermark),
        }
        if not first_frame_mode:
            # For first-frame / first+last, Ark derives the ratio from the image
            # and rejects an explicit one (400 InvalidParameter.TaskTypeConstraint).
            payload["ratio"] = ratio_value
        if edit_mode:
            payload["omni_reference_task_type"] = "edit"
        if int(seed) >= 0:
            payload["seed"] = int(seed)
        payload = merge_extra(payload, extra_json)

        task_id = client.submit_video(payload)
        task = client.wait_video(task_id, poll_seconds=float(poll_seconds), timeout=float(timeout))
        content = task.get("content") or {}
        video_url = content.get("video_url") if isinstance(content, dict) else None
        if not isinstance(video_url, str) or not video_url:
            raise ArkError(f"任务成功但没有 video_url：{json.dumps(task, ensure_ascii=False)[:400]}")

        ext = video_ext(video_url, output_format)
        path = client.download(
            video_url,
            output_dir("video"),
            filename=f"{safe_stem(prompt, 'ark')}-{task_id[:8]}{ext}",
        )
        info = json.dumps(
            {
                "profile": chosen.name,
                "base_url": chosen.base_url,
                "model": payload["model"],
                "task_id": task_id,
                "task_type": "edit" if edit_mode else "reference",
                "path": str(path),
                "resolution": resolution_value,
                "ratio": ratio_value,
                "duration": seconds,
                "requested_frame": [int(width), int(height)],
                "reference_images": sum(
                    1 for part in payload.get("content", []) if part.get("role") == "reference_image"
                ),
                "reference_video": any(part.get("role") == "reference_video" for part in payload.get("content", [])),
                "reference_video_source": "openlist" if uploaded_video else ("url" if hosted_video else None),
                "reference_video_openlist_path": uploaded_video,
                "reference_audio": any(part.get("role") == "reference_audio" for part in payload.get("content", [])),
            },
            ensure_ascii=False,
        )
        if HAS_VIDEO_TYPE:
            return (VideoFromFile(str(path)), info)
        return (str(path),)


__all__ = ["ArkVideo", "VIDEO_MODELS", "MODES", "build_content", "supported_resolution"]
