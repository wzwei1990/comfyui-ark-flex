"""Aliyun Model Studio · HappyWan video (文生 / 首尾帧 / 参考素材 / 编辑 / 延长).

与 Sand 那条的差别不只是域名：HappyWan **只支持业务空间专属域名**
（`{WorkspaceId}.{region}.maas.aliyuncs.com`），创建任务必须带
`X-DashScope-Async: enable`，状态是大写的 `PENDING/RUNNING/SUCCEEDED/FAILED/CANCELED/UNKNOWN`，
`duration` 是**秒**（2–45，编辑任务必须 -1），输出固定 24 fps。

素材规则（官方「素材组合」章节）：
* `first_frame` / `last_frame` 与 `reference_image` / `reference_video` / `reference_audio`
  **互斥**，不能混在一个请求里；
* 图片、音频都可以内联成 `data:<mime>;base64,...`；**视频只接受公网 URL 或 oss:// 临时 URL**
  （不支持 base64），所以本节点参考视频只收 URL；
* 数量上限：参考图 ≤50、参考视频 ≤10（总 ≤45s）、参考音频 ≤10（总 ≤45s）。

节点把「模式」和 DashScope 的 `reference_task_type` 绑在一起，避免用户拼出非法组合：
首尾帧类 = auto，参考素材 = reference，编辑 = edit（ratio 必须 adaptive、duration 必须 -1），
延长 = extend（同样 adaptive）。
"""
from __future__ import annotations

import json
from typing import Any

from ..ark.config import DASHSCOPE, dashscope_models
from ..ark.errors import ArkError
from ..ark.openlist import upload_reference_video
from .common import (
    AUDIO_MAX_BYTES,
    COMMON_OPTIONS,
    PROFILE_INPUTS,
    audio_file_to_data_url,
    client_for,
    collect_ref_images,
    merge_extra,
    model_id,
    AUTO_MODEL,
    output_dir,
    profile_input,
    safe_stem,
    tensor_to_data_url,
    video_ext,
)

try:  # ComfyUI >= 0.3 暴露 VIDEO 类型；老宿主只返回路径
    from comfy_api.latest import VideoFromFile

    HAS_VIDEO_TYPE = True
except Exception:  # pragma: no cover - depends on the host
    HAS_VIDEO_TYPE = False

#: 顺序即下拉默认顺序。实测套餐域名只认 happywan，prime / prime-us 会 Model not exist，
#: 但仍保留在列表里——业务空间域名下它们可能是可用的。
HAPPYWAN_MODELS = ["happywan", "happywan-prime", "happywan-prime-us"]

#: 模式与 DashScope 的 `reference_task_type` 一一绑定，避免非法组合。
MODES = [
    "文生视频 / text",
    "首帧 / first_frame",
    "尾帧 / last_frame",
    "首尾帧 / first_and_last",
    "参考素材 / reference",
    "视频编辑 / edit",
    "视频延长 / extend",
]

RESOLUTIONS = ["1080P", "720P", "480P"]
RATIOS = ["adaptive", "21:9", "16:9", "4:3", "1:1", "3:4", "9:16"]

#: 官方上限
MAX_REF_IMAGES = 50
MIN_SECONDS = 2
MAX_SECONDS = 45

_FRAME_MODES = ("首帧", "尾帧", "首尾帧")
_VIDEO_TASK_MODES = ("视频编辑", "视频延长")


def task_type_for(mode: str) -> str:
    """模式 → `reference_task_type`。"""
    if mode.startswith("参考素材"):
        return "reference"
    if mode.startswith("视频编辑"):
        return "edit"
    if mode.startswith("视频延长"):
        return "extend"
    return "auto"


def effective_timeout(seconds: int, timeout: float = 0) -> float:
    """Adaptive wait floor from the observed HappyWan edit run.

    Measured: a 30 s / 1080P edit was accepted at 16:45:46 and finished at
    17:37:09 = 3083 s (about 51 min). A fixed 1800 s / 2400 s wait aborts while
    the server task is still running. The floor scales with clip seconds so
    short clips keep fast failure detection while long edits are not cut off.
    """
    secs = max(MIN_SECONDS, min(MAX_SECONDS, int(seconds or 0)))
    floor = 600 + 150 * secs
    try:
        given = float(timeout or 0)
    except (TypeError, ValueError):
        given = 0.0
    return float(max(given, floor))


def seconds_for(length: int, duration: int, fps: int = 24) -> int:
    """帧数优先，否则用 duration 秒；夹进 2–45。"""
    frames = int(length or 0)
    if frames > 0:
        value = int(round(frames / max(1, int(fps or 24))))
    else:
        value = int(duration or 5)
    return max(MIN_SECONDS, min(MAX_SECONDS, value))


def build_payload(
    *,
    mode: str,
    model: str,
    prompt: str,
    resolution: str = "1080P",
    ratio: str = "adaptive",
    duration: int = 5,
    audio: bool = True,
    return_last_frame: bool = False,
    output_format: str = "mp4",
    watermark: bool = False,
    custom_model: str = "",
    first_frame: Any = None,
    last_frame: Any = None,
    refs: list[Any] | None = None,
    ref_video_url: str = "",
    ref_audio_url: str = "",
    ref_audio_path: str = "",
) -> dict[str, Any]:
    """The DashScope request body for one mode (纯函数，便于测)。"""
    images = collect_ref_images(refs)
    if len(images) > MAX_REF_IMAGES:
        raise ArkError(f"参考图 {len(images)} 张，超过单任务上限 {MAX_REF_IMAGES} 张。")

    media: list[dict[str, Any]] = []
    text = (prompt or "").strip()

    def image_part(image: Any, kind: str) -> dict[str, Any]:
        return {"type": kind, "url": tensor_to_data_url(image)}

    # 首尾帧与参考素材按官方规则互斥：别让用户以为"都接上就会都用上"
    if mode.startswith(_FRAME_MODES + ("文生视频",)) and (images or (ref_video_url or "").strip() or (ref_audio_path or "").strip() or (ref_audio_url or "").strip()):
        raise ArkError(
            "首尾帧 / 文生视频与「参考素材」按官方规则互斥：要混参考图/视频/音频请切到「参考素材」模式。"
        )

    if mode.startswith("文生视频"):
        if not text:
            raise ArkError("文生视频至少要写一句提示词。")
    elif mode.startswith("首帧"):
        if first_frame is None:
            raise ArkError("首帧模式需要接一张 first_frame 图片。")
        media.append(image_part(first_frame, "first_frame"))
        # 首帧模式下也接了尾帧 ⇒ 按"首尾帧"发（studio 的 i2v 清单同时声明了两帧，
        # 用它来决定 mode 会让下拉里出现两个几乎一样的实现，所以在这里吸收掉）。
        if last_frame is not None:
            media.append(image_part(last_frame, "last_frame"))
    elif mode.startswith("尾帧"):
        if last_frame is None:
            raise ArkError("尾帧模式需要接一张 last_frame 图片。")
        media.append(image_part(last_frame, "last_frame"))
        if first_frame is not None:
            media.insert(0, image_part(first_frame, "first_frame"))
    elif mode.startswith("首尾帧"):
        if first_frame is None or last_frame is None:
            raise ArkError("首尾帧模式需要同时接 first_frame 与 last_frame。")
        media.append(image_part(first_frame, "first_frame"))
        media.append(image_part(last_frame, "last_frame"))
    elif mode.startswith("参考素材"):
        for image in images:
            media.append(image_part(image, "reference_image"))
        video = (ref_video_url or "").strip()
        if video:
            if video.startswith("data:"):
                raise ArkError("参考视频不支持内联 base64：请给公网 URL，或先上传成 oss:// 临时地址。")
            media.append({"type": "reference_video", "url": video})
        audio_url = (ref_audio_url or "").strip()
        if not audio_url and (ref_audio_path or "").strip():
            audio_url = audio_file_to_data_url(ref_audio_path.strip(), limit=AUDIO_MAX_BYTES)
        if audio_url:
            media.append({"type": "reference_audio", "url": audio_url})
        if not media:
            raise ArkError("参考素材模式至少要一张 ref_imageN，或一段参考视频 / 参考音频。")
    else:  # 视频编辑 / 视频延长
        video = (ref_video_url or "").strip()
        if not video:
            raise ArkError(f"{mode.split(' / ')[0]}需要一段参考视频（ref_video_url：公网 URL 或 oss://）。")
        if video.startswith("data:"):
            raise ArkError("参考视频不支持内联 base64：请给公网 URL，或先上传成 oss:// 临时地址。")
        media.append({"type": "reference_video", "url": video})
        if mode.startswith("视频编辑"):
            # 官方「参考编辑」：reference_task_type=edit 可与 reference_image 同用
            # （例如按参考图替换视频中的人物/舞者）。延长模式不接受参考图。
            for image in images:
                media.append(image_part(image, "reference_image"))
            audio_url = (ref_audio_url or "").strip()
            if not audio_url and (ref_audio_path or "").strip():
                audio_url = audio_file_to_data_url(ref_audio_path.strip(), limit=AUDIO_MAX_BYTES)
            if audio_url:
                media.append({"type": "reference_audio", "url": audio_url})

    if not text and not media:
        raise ArkError("这一单是空的：要么写提示词，要么接素材。")

    task_type = task_type_for(mode)
    # 编辑 / 延长：官方要求 ratio=adaptive；编辑还要求 duration=-1
    if task_type in ("edit", "extend"):
        ratio = "adaptive"
        if task_type == "edit":
            duration = -1
    elif mode.startswith(_FRAME_MODES):
        # 首/尾帧按官方示例走 adaptive，让模型跟着图的比例
        ratio = "adaptive"

    payload: dict[str, Any] = {
        "model": model_id(model, custom_model, dashscope_models()["video"]),
        "input": {},
        "parameters": {
            "reference_task_type": task_type,
            "resolution": resolution,
            "ratio": ratio,
            "duration": int(duration),
            "audio": bool(audio),
            "output_format": output_format,
            "watermark": bool(watermark),
        },
    }
    payload["input"]["prompt"] = text
    if media:
        payload["input"]["media"] = media
    if return_last_frame:
        payload["parameters"]["return_last_frame"] = True
    return payload


class HappyWanVideo:
    """One async HappyWan task, downloaded and returned as a VIDEO."""

    CATEGORY = "ArkFlex/视频"
    DESCRIPTION = "阿里云百炼 HappyWan：文生 / 首尾帧 / 参考素材 / 视频编辑 / 视频延长；时长 2–45 秒，输出 24fps"
    FUNCTION = "generate"
    RETURN_NAMES = ("video", "path") if HAS_VIDEO_TYPE else ("path",)
    RETURN_TYPES = ("VIDEO", "STRING") if HAS_VIDEO_TYPE else ("STRING",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        start = dashscope_models()["video"]
        options = [AUTO_MODEL, *(HAPPYWAN_MODELS if start in HAPPYWAN_MODELS else [start, *HAPPYWAN_MODELS])]
        return {
            "required": {
                "profile": profile_input("video", DASHSCOPE, "dashscope"),
                "prompt": ("STRING", {"default": "", "multiline": True}),
                "model": (options, {"default": start, "tooltip": "具体模型版本在 ArkFlex 设置 → 阿里云百炼 的「默认视频模型」里选；Studio 清单统一传「跟随插件设置 / auto」。"}),
                "mode": (MODES, {"default": MODES[0],
                                 "tooltip": "模式决定 media 的角色与任务类型；首尾帧与参考素材按官方规则互斥"}),
                "resolution": (RESOLUTIONS, {"default": "1080P"}),
                "ratio": (RATIOS, {"default": "adaptive",
                                   "tooltip": "首尾帧与编辑/延长会强制 adaptive（官方要求），其余模式可选"}),
                "duration": ("INT", {"default": 5, "min": -1, "max": 45,
                                     "tooltip": "秒；-1 = 智能时长（编辑任务必须 -1）。有 length 时以帧数换算为准。"}),
                "width": ("INT", {"default": 0, "min": 0, "max": 8000,
                                  "tooltip": "0 = 用 ratio；填了就按像素比例挑最接近的 ratio（首尾帧/编辑/延长仍强制 adaptive）。"}),
                "height": ("INT", {"default": 0, "min": 0, "max": 8000}),
                "length": ("INT", {"default": 0, "min": 0, "max": 2000,
                                   "tooltip": "0 = 用 duration（秒）；填帧数按 fps 换算成秒（2–45）。"}),
                "fps": ("INT", {"default": 24, "min": 1, "max": 60}),
                "audio": ("BOOLEAN", {"default": True, "tooltip": "输出是否带音轨（开关同价）"}),
                "return_last_frame": ("BOOLEAN", {"default": False,
                                                  "tooltip": "额外返回尾帧 JPEG（可用于下一镜首帧）"}),
                "output_format": (["mp4", "mov"], {"default": "mp4"}),
                "watermark": ("BOOLEAN", {"default": False}),
                "base_url_override": PROFILE_INPUTS["base_url_override"],
                "api_key_override": PROFILE_INPUTS["api_key_override"],
                "poll_seconds": ("INT", {"default": 15, "min": 2, "max": 120}),
                "timeout": ("INT", {"default": 3600, "min": 30, "max": 14400, "tooltip": "最长等待秒数（下限）；节点会按视频秒数自动保底：max(timeout, 600 + 150 × 秒数)。实测 30 秒 1080P 编辑约 51 分钟完成，30 秒任务保底 5100 秒（85 分钟）；13 秒保底 2550 秒；45 秒保底 7350 秒。"}),
                "extra_json": COMMON_OPTIONS["extra_json"],
            },
            "optional": {
                "custom_model": ("STRING", {"default": "", "tooltip": "填了就用它（覆盖上面的模型）。"}),
                "first_frame": ("IMAGE",),
                "last_frame": ("IMAGE",),
                "ref_image1": ("IMAGE", {"tooltip": "参考图可接批次（ImageBatch），每帧一张；单任务上限 50 张。"}),
                "ref_image2": ("IMAGE",),
                "ref_image3": ("IMAGE",),
                "ref_video_url": ("STRING", {"default": "",
                                             "tooltip": "参考/待编辑视频：公网 URL 或 oss:// 临时地址（不支持 base64）。\\n本地文件请用 ref_video_path，经 OpenList 上传百度网盘后自动换成签名直链。"}),
                "ref_video_path": ("STRING", {"default": "", "tooltip": "本地参考/待编辑视频（MP4/MOV，≤200MB）：绝对路径或 ComfyUI input 目录下的文件名。填了会经 OpenList 上传到百度网盘并换成签名直链；与 ref_video_url 二选一，仅「参考素材 / 视频编辑 / 视频延长」模式生效。需先在 ArkFlex 设置 → OpenList 配置地址与 Token。"}),
                "ref_audio_url": ("STRING", {"default": "", "tooltip": "参考音频公网 URL（也可填本地路径用 ref_audio_path）。"}),
                "ref_audio_path": ("STRING", {"default": "", "tooltip": "本地 WAV/MP3（≤15MB），节点会内联成 data URL。"}),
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
        audio: bool,
        return_last_frame: bool,
        output_format: str,
        watermark: bool,
        base_url_override: str,
        api_key_override: str,
        poll_seconds: int,
        timeout: int,
        extra_json: str,
        custom_model: str = "",
        first_frame: Any = None,
        last_frame: Any = None,
        ref_image1: Any = None,
        ref_image2: Any = None,
        ref_image3: Any = None,
        ref_video_url: str = "",
        ref_video_path: str = "",
        ref_audio_url: str = "",
        ref_audio_path: str = "",
    ):
        client, chosen = client_for(
            DASHSCOPE,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        local_video = (ref_video_path or "").strip()
        hosted_video = (ref_video_url or "").strip()
        if local_video and hosted_video:
            raise ArkError("参考视频二选一：ref_video_url（已托管 URL）或 ref_video_path（本地文件走 OpenList 上传），不要同时填。")
        uploaded_video = None
        if local_video:
            if not mode.startswith(("参考素材", "视频编辑", "视频延长")):
                raise ArkError("ref_video_path 只在「参考素材 / 视频编辑 / 视频延长」模式下生效；其它模式请留空。")
            uploaded_video, hosted_video = upload_reference_video(local_video)
        seconds = seconds_for(length, duration, fps)
        ratio_value = ratio or "adaptive"
        if int(width or 0) > 0 and int(height or 0) > 0:
            ratio_value = _ratio_for(int(width), int(height), ratio_value)
        payload = build_payload(
            mode=mode,
            model=model,
            prompt=prompt,
            resolution=resolution,
            ratio=ratio_value,
            duration=seconds if task_type_for(mode) != "edit" else -1,
            audio=audio,
            return_last_frame=return_last_frame,
            output_format=output_format,
            watermark=watermark,
            custom_model=custom_model,
            first_frame=first_frame,
            last_frame=last_frame,
            refs=[ref_image1, ref_image2, ref_image3],
            ref_video_url=hosted_video,
            ref_audio_url=ref_audio_url,
            ref_audio_path=ref_audio_path,
        )
        payload = merge_extra(payload, extra_json)

        task_id = client.submit_dashscope_task(payload)
        wait_timeout = effective_timeout(seconds, timeout)
        task = client.wait_dashscope_task(task_id, poll_seconds=float(poll_seconds), timeout=wait_timeout)
        output = task.get("output") if isinstance(task.get("output"), dict) else {}
        video_url = output.get("video_url")
        if not isinstance(video_url, str) or not video_url:
            raise ArkError(f"任务成功但没有 video_url：{json.dumps(task, ensure_ascii=False)[:400]}")

        ext = video_ext(video_url, output_format)
        path = client.download(
            video_url,
            output_dir("video"),
            filename=f"{safe_stem(prompt, 'happywan')}-{task_id[:8]}{ext}",
        )
        usage = task.get("usage") if isinstance(task.get("usage"), dict) else {}
        info = json.dumps(
            {
                "profile": chosen.name,
                "base_url": chosen.base_url,
                "model": payload["model"],
                "task_id": task_id,
                "mode": mode,
                "task_type": payload["parameters"]["reference_task_type"],
                "wait_timeout_seconds": wait_timeout,
                "path": str(path),
                "resolution": payload["parameters"]["resolution"],
                "ratio": payload["parameters"]["ratio"],
                "duration": payload["parameters"]["duration"],
                "fps": usage.get("fps"),
                "usage": usage,
                "last_frame_url": output.get("last_frame_url"),
                "reference_video_source": "openlist" if uploaded_video else ("url" if hosted_video else None),
                "reference_video_openlist_path": uploaded_video,
                "requested_frame": [int(width), int(height)],
            },
            ensure_ascii=False,
        )
        if HAS_VIDEO_TYPE:
            return (VideoFromFile(str(path)), info)
        return (str(path),)


_ASPECTS = [("21:9", 21 / 9), ("16:9", 16 / 9), ("4:3", 4 / 3), ("1:1", 1.0), ("3:4", 3 / 4), ("9:16", 9 / 16)]


def _ratio_for(width: int, height: int, fallback: str = "adaptive") -> str:
    """像素 → 最接近的 ratio（按 log 距离，避免 9:16 被算成 16:9）。"""
    if width <= 0 or height <= 0:
        return fallback
    import math

    want = math.log(width / height)
    return min(_ASPECTS, key=lambda item: abs(math.log(item[1]) - want))[0]


__all__ = [
    "HappyWanVideo",
    "HAPPYWAN_MODELS",
    "MODES",
    "RESOLUTIONS",
    "RATIOS",
    "build_payload",
    "task_type_for",
    "seconds_for",
    "MAX_REF_IMAGES",
]
