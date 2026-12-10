"""ComfyUI custom nodes for Volcengine Ark and OpenAI-compatible image APIs.

Four nodes, one responsibility each:

- `ArkImage`   — Seedream on Volcengine Ark (standard / Agent Plan surfaces)
- `OpenAIImage` — any OpenAI-compatible image endpoint (third-party relays, /v1)
- `ArkVideo`   — Seedance on Volcengine Ark (video is Ark-only)
- `SandVideo`  — Magi on Sand AI, through its Ark-compatible surface

Connections live in this folder's `config.json`, split into `ark` / `sand` /
`openai` sections, and are entered through ComfyUI's own Settings dialog.
"""
from __future__ import annotations

from .ark.routes import register_routes
from .nodes.image import ArkImage, OpenAIImage
from .nodes.happywan_video import HappyWanVideo
from .nodes.sand_batch import SandBatchFetch, SandBatchStatus, SandBatchSubmit
from .nodes.sand_video import SandVideo
from .nodes.video import ArkVideo

NODE_CLASS_MAPPINGS = {
    "ArkImage": ArkImage,
    "OpenAIImage": OpenAIImage,
    "ArkVideo": ArkVideo,
    "SandVideo": SandVideo,
    "SandBatchSubmit": SandBatchSubmit,
    "SandBatchFetch": SandBatchFetch,
    "SandBatchStatus": SandBatchStatus,
    "HappyWanVideo": HappyWanVideo,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    # 菜单结构：ArkFlex ▸ 图片 / 视频 / 批量（一个根，三个子菜单，叶子名不带前缀）
    "ArkImage": "方舟 Seedream",
    "OpenAIImage": "OpenAI 兼容",
    "ArkVideo": "Seedance（方舟）",
    "SandVideo": "Magi（Sand）",
    "SandBatchSubmit": "Magi 提交",
    "SandBatchFetch": "Magi 取结果",
    "SandBatchStatus": "Magi 进度",
    "HappyWanVideo": "HappyWan（百炼）",
}

#: Serves web/arkflex_settings.js — the settings entries in ComfyUI's dialog.
WEB_DIRECTORY = "./web"

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS", "WEB_DIRECTORY"]

print("[ArkFlex] 已加载 8 个节点：ArkFlex ▸ 图片(2) / 视频(3) / 批量(3)；设置里分「方舟 Ark」「Sand AI」「阿里云百炼」「OpenAI 兼容」四页")

# The Settings dialog posts values here so they land in this folder, not in
# ComfyUI's global settings file. Outside ComfyUI (unit tests) this is a no-op.
try:
    register_routes()
except Exception as error:  # pragma: no cover - depends on the host
    print(f"[ArkFlex] 设置接口未注册（不影响节点）：{error}")
