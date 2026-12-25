"""Video generation on Sand AI (Magi), through its Ark-compatible surface.

Sand AI publishes a **Volcengine-Ark-compatible** dialect (CN endpoint
`api.sandai.cn/compatible/ark/api/v3`; the newest global docs at
platform.sand.ai use `api.sand.ai` and additionally describe a native
`/v2/generations` API). The keys are region/platform bound — keep the base_url
configured for the account. This node uses the Ark-compatible surface, which
the latest docs still document, so the client, polling loop and content[]
shape are shared with the Ark video node. What differs is written down here
instead of guessed:

* one model family (`magi-2`), no Seedance ids;
* `resolution` only accepts `1080p` (there is no 480p/720p tier);
* `ratio` is **required on every task**, including first-frame / first+last
  (Ark forbids it there and derives the ratio from the image);
* `ratio` also accepts `adaptive`, and `duration` accepts 4–30 or -1 (model chooses);
* `enhance_prompt` exists (optional boolean), leaving it out means "use the model's default";
* prompt ≤15,000 code points; references: ≤10 images, ≤5 videos (2–30 s each, ≤30 s total), ≤5 audios (≤30 s total);
* images may be sent inline as `data:<mime>;base64,...`, so a local IMAGE tensor
  needs no upload step;
* reference *video* and *audio* have no inline form. A local **video** reuses
  the shared OpenList content-addressed upload (same helper as ArkVideo /
  HappyWanVideo): existing file -> fresh signed URL, missing -> upload once;
  the signed HTTPS URL is passed as `reference_video`. Local **audio** is still
  posted to Sand `/v1/assets` and referenced as `asset://<id>`;
* a reference socket may carry a batch, and every frame becomes its own
  reference image (ComfyUI has no dynamic socket count; chaining `ImageBatch`
  is how the count becomes arbitrary, up to the service's 10).
"""
from __future__ import annotations

import json
from typing import Any

from ..ark.config import SAND, sand_models
from ..ark.errors import ArkError
from ..ark.openlist import upload_reference_video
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
    video_ext,
)

try:  # ComfyUI >= 0.3 exposes the VIDEO type; older hosts get a path only.
    from comfy_api.latest import VideoFromFile

    HAS_VIDEO_TYPE = True
except Exception:  # pragma: no cover - depends on the host
    HAS_VIDEO_TYPE = False

#: Starting model ids for the combo; the node also takes a free-text override.
SAND_MODELS = ["magi-2"]

MODES = ["文生视频 / text", "首帧 / first_frame", "首尾帧 / first_and_last", "参考素材 / reference"]

#: Service limits from the latest Sand docs (native v2 and Ark compatibility agree).
MAX_REF_IMAGES = 10
MAX_REF_VIDEOS = 5
MAX_REF_AUDIOS = 5
MAX_TEXT_CHARS = 15000

#: Sand's ratio vocabulary (latest docs: fixed ratios plus `adaptive`).
RATIOS = ["16:9", "9:16", "4:3", "1:1", "3:4", "21:9", "adaptive"]

#: The only resolution Sand accepts today.
SAND_RESOLUTION = "1080p"

#: Tri-state for optional booleans the server has its own default for.
TRISTATE = ["默认 / default", "开启 / on", "关闭 / off"]

_ASPECTS = [
    ("16:9", 16 / 9),
    ("9:16", 9 / 16),
    ("1:1", 1.0),
    ("4:3", 4 / 3),
    ("3:4", 3 / 4),
    ("21:9", 21 / 9),
]


def ratio_for(width: int, height: int, fallback: str = "16:9") -> str:
    """The Sand ratio closest to the requested pixel frame (by log distance).

    An explicit ``adaptive`` choice wins even when pixel dimensions are supplied:
    Studio always injects width/height, so otherwise the node could never ask
    Sand to select the aspect ratio automatically.
    """
    if fallback == "adaptive":
        return "adaptive"
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return fallback if fallback in RATIOS else "16:9"
    want = w / h
    best = min(_ASPECTS, key=lambda item: abs(item[1] - want))
    return best[0]


def duration_for(length: int, duration: int, fps: int = 24) -> int:
    """Seconds from frames or the duration widget; -1 = let Sand choose (4–30 s)."""
    frames = int(length or 0)
    if frames > 0:
        seconds = round(frames / max(1, int(fps or 24)))
        return max(4, min(30, seconds))
    value = int(duration if duration is not None else 5)
    if value == -1:
        return -1
    if value == 0:
        value = 5
    return max(4, min(30, value))


def build_content(
    prompt: str,
    mode: str,
    first_frame: Any = None,
    last_frame: Any = None,
    refs: list[Any] | None = None,
    ref_video: str = "",
    ref_audio: str = "",
) -> list[dict[str, Any]]:
    """The `content` array Sand expects for the chosen conditioning mode.

    Reference sockets carry batches (see `collect_ref_images`), so the number of
    reference images is whatever the user chained together — up to the service
    limit of 10 per task. `ref_video` / `ref_audio` are already-resolved URLs:
    a public HTTPS link, or `asset://<id>` after an upload.
    """
    content: list[dict[str, Any]] = []
    text = (prompt or "").strip()
    if len(text) > MAX_TEXT_CHARS:
        raise ArkError(f"提示词过长：{len(text)} 个字符，超过 Sand 单条 15,000 字符上限。")
    if text:
        content.append({"type": "text", "text": text})

    def image_part(image: Any, role: str) -> dict[str, Any]:
        return {"type": "image_url", "image_url": {"url": tensor_to_data_url(image)}, "role": role}

    images = collect_ref_images(refs)
    has_extra = bool(images) or bool(ref_video) or bool(ref_audio)

    if mode.startswith("首帧") or mode.startswith("首尾帧"):
        if has_extra:
            # Sand: "首尾帧模式可附提示词，不可混入普通参考图、视频或音频。"
            raise ArkError("首帧 / 首尾帧模式不能混入参考图、参考视频或参考音频；要混参考素材请切到「参考素材」模式。")
        if mode.startswith("首帧"):
            if first_frame is None:
                raise ArkError("首帧模式需要接一张 first_frame 图片。")
            content.append(image_part(first_frame, "first_frame"))
        else:
            if first_frame is None or last_frame is None:
                raise ArkError("首尾帧模式需要同时接 first_frame 与 last_frame。")
            content.append(image_part(first_frame, "first_frame"))
            content.append(image_part(last_frame, "last_frame"))
    elif mode.startswith("参考"):
        if not has_extra:
            raise ArkError("参考素材模式至少需要一张 ref_imageN，或一段参考视频 / 参考音频。")
        if len(images) > MAX_REF_IMAGES:
            raise ArkError(
                f"参考图 {len(images)} 张，超过单任务上限 {MAX_REF_IMAGES} 张（接的批次展开后数量见输出提示）。"
            )
        for image in images:
            content.append(image_part(image, "reference_image"))
        if ref_video:
            content.append({"type": "video_url", "role": "reference_video", "video_url": {"url": ref_video}})
        if ref_audio:
            content.append({"type": "audio_url", "role": "reference_audio", "audio_url": {"url": ref_audio}})
    if not content:
        raise ArkError("提示词是空的：文生视频至少要写一句描述。")
    return content


def build_payload(
    *,
    model: str,
    prompt: str,
    mode: str,
    ratio: str,
    seconds: int,
    generate_audio: bool = True,
    enhance_prompt: str = TRISTATE[0],
    seed: int = -1,
    watermark: bool = False,
    custom_model: str = "",
    first_frame: Any = None,
    last_frame: Any = None,
    refs: list[Any] | None = None,
    ref_video: str = "",
    ref_audio: str = "",
) -> dict[str, Any]:
    """The request body, split out so its Sand-specific rules are testable.

    Rules that are *not* Ark's, and the reason this function exists:
    `ratio` is unconditional (Sand never derives it from the first frame; latest
    docs add `adaptive`), `duration` may be -1 (model chooses), `resolution` is
    pinned to the one value the service accepts, and `enhance_prompt` is only
    sent when the user overrode the model default.
    """
    payload: dict[str, Any] = {
        "model": model_id(model, custom_model, sand_models()["video"]),
        "content": build_content(
            prompt=prompt,
            mode=mode,
            first_frame=first_frame,
            last_frame=last_frame,
            refs=refs,
            ref_video=ref_video,
            ref_audio=ref_audio,
        ),
        "duration": int(seconds),
        "ratio": ratio,
        "resolution": SAND_RESOLUTION,
        "generate_audio": bool(generate_audio),
        "watermark": bool(watermark),
    }
    if enhance_prompt == TRISTATE[1]:
        payload["enhance_prompt"] = True
    elif enhance_prompt == TRISTATE[2]:
        payload["enhance_prompt"] = False
    if int(seed) >= 0:
        payload["seed"] = int(seed)
    return payload


class SandVideo:
    """One async Magi task, downloaded and returned as a VIDEO."""

    CATEGORY = "ArkFlex/视频"
    DESCRIPTION = "Sand AI Magi：四种模式；1080p 固定、ratio 必传；本地参考视频经 OpenList 内容寻址复用→签名直链；参考音频上传成 asset://"
    FUNCTION = "generate"
    RETURN_NAMES = ("video", "path") if HAS_VIDEO_TYPE else ("path",)
    RETURN_TYPES = ("VIDEO", "STRING") if HAS_VIDEO_TYPE else ("STRING",)

    @classmethod
    def INPUT_TYPES(cls) -> dict[str, Any]:
        start = sand_models()["video"]
        options = [AUTO_MODEL, *(SAND_MODELS if start in SAND_MODELS else [start, *SAND_MODELS])]
        return {
            "required": {
                "profile": profile_input("video", SAND, "sand"),
                "prompt": ("STRING", {"default": "", "multiline": True}),
                "model": (options, {"default": start, "tooltip": "具体模型版本在 ArkFlex 设置 → Sand AI 的「默认视频模型」里选；Studio 清单统一传「跟随插件设置 / auto」。"}),
                "mode": (MODES, {"default": MODES[0]}),
                "ratio": (RATIOS, {"default": "16:9", "tooltip": "输出画幅比例（必传）；adaptive = 让模型自动选比例。"}),
                "duration": ("INT", {"default": 5, "min": -1, "max": 30, "tooltip": "秒：4–30；-1 = 智能时长（由模型在支持范围内自选）。有 length 帧数时以帧数换算为准。"}),
                "width": ("INT", {"default": 0, "min": 0, "max": 4096,
                                  "tooltip": "0 = 用 ratio；由流程按画布比例推导时填这里（两者都要 >0），会自动映射到最接近的 ratio。"}),
                "height": ("INT", {"default": 0, "min": 0, "max": 4096}),
                "length": ("INT", {"default": 0, "min": 0, "max": 1200,
                                   "tooltip": "0 = 用 duration（秒）；填帧数时按 fps 换算成秒（4–30 秒），优先于 duration。"}),
                "fps": ("INT", {"default": 24, "min": 1, "max": 60}),
                "generate_audio": ("BOOLEAN", {"default": True,
                                               "tooltip": "关闭后成片无音轨；仍可传参考音频（本节点暂未提供该输入）。"}),
                "enhance_prompt": (TRISTATE, {"default": TRISTATE[0],
                                              "tooltip": "服务端是否改写提示词；默认交给模型自己的配置。"}),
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
                "custom_model": ("STRING", {"default": "", "tooltip": "填了就用它（覆盖上面的模型）。"}),
                "first_frame": ("IMAGE",),
                "last_frame": ("IMAGE",),
                # 参考图：每个口可以接**批次**（ImageBatch 链），帧数不限——节点自动展开成多张
                "ref_image1": ("IMAGE", {"tooltip": "可接批次（ImageBatch）：批次里的每一帧都会成为一张参考图，服务端单任务上限 10 张。"}),
                "ref_image2": ("IMAGE",),
                "ref_image3": ("IMAGE",),
                "ref_video_path": ("STRING", {"default": "", "tooltip": "本地参考视频（MP4/MOV，2–30 秒，≤200MB；多段参考单次总时长 ≤30 秒，最多 5 段）：绝对路径或 ComfyUI input 目录下的文件名。相同内容复用已上传文件（内容寻址）；节点经 OpenList 上传百度网盘后拿签名直链作为 reference_video。与 ref_video_url 二选一，仅「参考素材 / reference」模式生效；需先在设置 → OpenList 配置地址与 Token。"}),
                "ref_video_url": ("STRING", {"default": "", "tooltip": "或填公网 HTTPS 直链（允许签名 query，不能要 Cookie/额外头）/ 已上传的 asset://<id>；填了就不上传本地文件；与 ref_video_path 二选一。"}),
                "ref_audio_path": ("STRING", {"default": "", "tooltip": "本地参考音频路径（WAV/MP3，≤30 秒，≤15MB；多段合计 ≤30 秒，最多 5 段），同样先上传再引用。"}),
                "ref_audio_url": ("STRING", {"default": "", "tooltip": "或填公网 HTTPS 直链 / asset://<id>。"}),
            },
        }

    def generate(
        self,
        profile: str,
        prompt: str,
        model: str,
        mode: str,
        ratio: str,
        duration: int,
        width: int,
        height: int,
        length: int,
        fps: int,
        generate_audio: bool,
        enhance_prompt: str,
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
        ref_video_path: str = "",
        ref_video_url: str = "",
        ref_audio_path: str = "",
        ref_audio_url: str = "",
    ):
        client, chosen = client_for(
            SAND,
            kind="video",
            profile=profile,
            base_url_override=base_url_override,
            api_key_override=api_key_override,
        )
        # 参考视频：本地文件复用 OpenList 内容寻址上传 → 签名直链（与 ArkVideo / HappyWanVideo 同一套）；
        # 也接受已托管 HTTPS / asset://。参考音频仍走 Sand 自己的 /v1/assets → asset://。
        video_ref = (ref_video_url or "").strip()
        local_video = (ref_video_path or "").strip()
        if local_video and video_ref:
            raise ArkError("参考视频二选一：ref_video_url（已托管 URL / asset://）或 ref_video_path（本地文件经 OpenList 上传），不要同时填。")
        if local_video:
            if not mode.startswith("参考"):
                raise ArkError("ref_video_path 只在「参考素材 / reference」模式下生效；其它模式请留空。")
            _, hosted_video = upload_reference_video(local_video)
            video_ref = hosted_video
        audio_ref = (ref_audio_url or "").strip()
        if not audio_ref and (ref_audio_path or "").strip():
            audio_ref = f"asset://{client.upload_asset(ref_audio_path.strip())}"
        ratio_value = ratio_for(width, height, ratio)
        seconds = duration_for(length, duration, fps)
        payload = build_payload(
            model=model,
            prompt=prompt,
            mode=mode,
            ratio=ratio_value,
            seconds=seconds,
            generate_audio=generate_audio,
            enhance_prompt=enhance_prompt,
            seed=seed,
            watermark=watermark,
            custom_model=custom_model,
            first_frame=first_frame,
            last_frame=last_frame,
            refs=[ref_image1, ref_image2, ref_image3],
            ref_video=video_ref,
            ref_audio=audio_ref,
        )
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
            filename=f"{safe_stem(prompt, 'magi')}-{task_id[:8]}{ext}",
        )
        info = json.dumps(
            {
                "profile": chosen.name,
                "base_url": chosen.base_url,
                "model": payload["model"],
                "task_id": task_id,
                "path": str(path),
                "resolution": SAND_RESOLUTION,
                "ratio": ratio_value,
                "duration": seconds,
                "requested_frame": [int(width), int(height)],
                "reference_images": sum(
                    1
                    for part in payload.get("content", [])
                    if part.get("type") == "image_url" and part.get("role") == "reference_image"
                ),
                "reference_video": bool(video_ref),
                "reference_audio": bool(audio_ref),
            },
            ensure_ascii=False,
        )
        if HAS_VIDEO_TYPE:
            return (VideoFromFile(str(path)), info)
        return (str(path),)


__all__ = [
    "SandVideo",
    "SAND_MODELS",
    "MODES",
    "RATIOS",
    "SAND_RESOLUTION",
    "TRISTATE",
    "build_content",
    "build_payload",
    "ratio_for",
    "duration_for",
]
