# Ark Flex · ComfyUI nodes (Ark Seedream / Seedance + Sand AI Magi + OpenAI-compatible images)

Seven nodes under a single menu root:

```
ArkFlex
├─ 图片   Ark Seedream · OpenAI-compatible
├─ 视频   Seedance (Ark) · Magi (Sand)
└─ 批量   Magi submit · Magi fetch · Magi status
```

| Node | Does | Connection from |
| --- | --- | --- |
| `ArkImage` | Volcengine Ark **Seedream** images (text-to-image / image-to-image) | Settings → **方舟 Ark** |
| `OpenAIImage` | **any OpenAI-compatible image API** (third-party relays, `/v1`) | Settings → **OpenAI 兼容** |
| `ArkVideo` | Volcengine Ark **Seedance** video (text / first frame / first+last / reference; local reference clips can go through OpenList) | Settings → **方舟 Ark** + **OpenList（网盘中转）** |
| `SandVideo` | **Sand AI Magi** video (same four modes; local reference video uses OpenList content-addressed reuse → signed URL; reference audio uses Sand asset upload) | Settings → **Sand AI** + **OpenList（网盘中转）** |
| `SandBatchSubmit` / `SandBatchFetch` / `SandBatchStatus` | **Sand AI offline batches** (¥0.3/s, three stages) | Settings → **Sand AI** |
| `HappyWanVideo` | **Aliyun Model Studio HappyWan** video (text / frames / references / edit / extend) | Settings → **阿里云百炼** |

The providers are kept apart end to end: separate nodes, separate settings pages, separate config sections. No dropdown mixes an Ark surface with a relay.

## Why

Volcengine Ark has two API surfaces with identical request bodies, but keys that are **not interchangeable**:

| Surface | Base URL | Notes |
| --- | --- | --- |
| Standard | `https://ark.cn-beijing.volces.com/api/v3` | `/images/generations`, `/contents/generations/tasks` |
| Agent Plan | `https://ark.cn-beijing.volces.com/api/plan/v3` | Same bodies, **Agent Plan console key** |

A standard key against the plan URL returns **403**, and vice versa. Most packs hard-code the standard URL, which makes an Agent Plan key unusable.

**Surface and model are not freely interchangeable** (measured):

| Model | Works on | The other surface answers |
| --- | --- | --- |
| `doubao-seedream-5-0-pro` (images) | **Agent Plan** | 404 `InvalidEndpointOrModel.NotFound` on standard |
| `doubao-seedance-2-5-flash-261115` (video) | **Standard** | 404 `UnsupportedModel: does not support the agent plan feature` on plan |

`ArkVideo` now defaults to `doubao-seedance-2-6-flash-261215` (Doubao-Seedance-2.6-flash: 720p / 1080p, 4–30 s at 24 fps, up to 10 reference images, 5 reference videos and 5 reference audios). The 2.5 and 2.0 models stay in the node's dropdown.

So the usual setup is *images on the plan surface, video on standard* (`defaults.image = agent-plan`, `defaults.video = standard`); the node's `profile` starts from those fields.

Also: **first-frame / first+last modes must not send `ratio`** — Ark returns `400 InvalidParameter.TaskTypeConstraint` because the ratio follows the conditioning image. The node now omits it in those modes.

Here a *surface* is a **profile** — a named `(base_url, api_key)` pair — chosen per node, so images and video can use different surfaces. OpenAI-compatible relays live in their own `openai` section and never appear in the Ark dropdown.

## Features

- **Three providers stay separate**: Ark, Sand AI and any OpenAI-compatible relay each get their own node, settings page and config section.
- **Per-node surface**: `standard`, `agent-plan`, or your own Ark profile; `base_url_override` / `api_key_override` for a single call.
- **Keys live in the pack folder** (`custom_nodes/ComfyUI-ArkFlex/config.json`, git-ignored): uninstalling — deleting the folder — removes them, and no plaintext copy stays in `comfy.settings.json`.
- **Two ways to send references**: `json` (data URLs — Ark and most relays) or `multipart` (a real `/images/edits` upload), overridable per node.
- **`custom_model` / free-text model**: anything missing from a dropdown, including new endpoint ids.
- **`extra_json`**: shallow-merged into the request body, so new parameters need no code change.
- **Errors that explain themselves**: a 403 names the surface you hit and where the key probably belongs; bad sizes say what is required.
- **Standard library only**: image decoding uses ComfyUI's own torch / numpy / Pillow.

## Install

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/wzwei1990/comfyui-ark-flex.git ComfyUI-ArkFlex
```

Restart ComfyUI; the nodes appear under **Ark / 火山方舟** (three) and **Sand AI / Magi** (`SandVideo`).

## Configure (three settings pages, eleven entries)

**Settings → 方舟 Ark**

| Group | Setting | Written to `config.json` |
| --- | --- | --- |
| 密钥 | Standard API key (/api/v3) | `ark.standard.api_key` |
| 密钥 | Agent Plan key (/api/plan/v3) | `ark.agent-plan.api_key` |
| 图片 | Default image surface | `defaults.image` |
| 视频 | Default video surface | `defaults.video` |

**Settings → Sand AI**

| Group | Setting | Written to `config.json` |
| --- | --- | --- |
| 连接 | base_url (blank = the official compatible endpoint) | `sand.base_url` |
| 连接 | API key (organisation-level Bearer) | `sand.api_key` |
| 视频 | Default model (`magi-2` out of the box) | `sand.video_model` |

**Settings → OpenAI 兼容**

| Group | Setting | Written to `config.json` |
| --- | --- | --- |
| 连接 | base_url (up to the version segment) | `openai.apiyi.base_url` |
| 连接 | API key | `openai.apiyi.api_key` |
| 连接 | Reference mode (json / multipart / none) | `openai.apiyi.refs_mode` |
| 图片 | Default model | `openai.apiyi.model` |

- Pasting a key writes it into the pack's `config.json` immediately; the field becomes a `✅ saved` marker (not blank, so a save never looks like a no-op).
- You can also edit `config.json` by hand (see `config.example.json`) or set `ARK_API_KEY` / `SAND_API_KEY`.
- Resolution order: `node override → config section → ARK_API_KEY / SAND_API_KEY → built-in default`.

```jsonc
{
  "ark": {
    "standard":   { "base_url": "https://ark.cn-beijing.volces.com/api/v3",      "api_key": "…" },
    "agent-plan": { "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3", "api_key": "…" }
  },
  "openai": {
    "apiyi": { "base_url": "https://your-relay/v1", "api_key": "…", "refs_mode": "json", "model": "your model name" }
  },
  "defaults": { "image": "standard", "video": "standard" }
}
```

An older `profiles` (+ `kind`) file is migrated on read — no key needs re-entering.

## Reference mode (refs_mode)

| Value | Behaviour | Fits |
| --- | --- | --- |
| `json` | Reference images as data URLs in the body's `image` field | Ark and most relays |
| `multipart` | A real `POST /images/edits` upload | OpenAI proper, or services that require it |
| `none` | No references allowed | Text-to-image only |

Start with `json`; if an image-to-image call returns 400 / 415 / "unsupported", switch to `multipart`. The node's own `refs_mode` overrides the setting for one call.

## Sizes

- `ArkImage`: the `size` preset, or `width` + `height` (both above zero; **Ark requires multiples of 16**).
- `OpenAIImage`: a `size` string such as `1024x1024`, or `width` + `height` (no 16-multiple rule).
- `ArkVideo`: `width`/`height` map onto Ark's `ratio` + resolution tier; `length` (frames) becomes 4–30 seconds via `fps`. Seedance-2.6 models have no 480p tier, so a mapped 480p is raised to 720p (2.6-flash supports 720p / 1080p only).
- `SandVideo`: same pixel→`ratio` and frames→seconds mapping, plus `ratio=adaptive` and `duration=-1` (model picks). **Resolution is pinned to `1080p`** and `ratio` is **always sent** — Magi does not derive it from the first frame, unlike Seedance.

## Reference media: count is not fixed; video must be uploaded first

ComfyUI has no dynamic input-socket count, so both video nodes reach an **unbounded** number of reference images like this:

1. **Pass a batch.** Each of `ref_image1..3` accepts an `ImageBatch` chain (or anything emitting a batch IMAGE). The node expands the batch frame by frame — 5 frames in one socket means 5 reference images, and all sockets accumulate. The service allows 10 per task; more is refused before submission, so nothing is billed.
2. **Reference video / audio** (`SandVideo`). A local **video** (`ref_video_path`) uses the same shared OpenList content-addressed upload as ArkVideo / HappyWanVideo: an existing copy is reused with a fresh signed URL, and only a missing file is uploaded; the signed HTTPS URL is passed as `reference_video` (mutually exclusive with `ref_video_url`, reference mode only). A local **audio** file (`ref_audio_path`) is still posted to `/v1/assets` and referenced as `asset://<id>`. Public HTTPS URLs (signed query allowed, but must download without cookies/extra headers) or existing `asset://` ids work for both. Latest limits: ≤10 images; ≤5 videos, each 2–30s and ≤30s combined, MP4/MOV ≤200MB; ≤5 audio clips, ≤30s combined, WAV/MP3 ≤15MB; prompt ≤15,000 characters.
3. **Mixing rules.** `参考素材 / reference` accepts images + video + audio together; `首帧` / `首尾帧` refuse any reference media — checked locally as well as by the service.

## Ark (Seedance) reference video: supported, but it needs a URL first

Ark's omni-reference task takes the same two part shapes as images:

```json
{"type": "video_url", "role": "reference_video", "video_url": {"url": "https://…/ref.mp4"}}
{"type": "audio_url", "role": "reference_audio", "audio_url": {"url": "data:audio/wav;base64,…"}}
```

| Item | Rule |
| --- | --- |
| Video URL | **public HTTPS** or **`asset://<asset id>`**; **base64 is not accepted** |
| Audio URL | public HTTPS / `asset://` / **`data:audio/wav|mp3;base64,…`** (≤15 MB, inlineable) |
| Counts (Seedance-2.6 / 2.5 · 2.6-flash / 2.5-flash · 2.0) | images 30 / 10 / 9; videos 10 / 5 / 3; audios 10 / 5 / 3 |
| Video spec | mp4/mov, ≤200 MB each, 2–30 s (2.0: 2–15 s), total ≤30 s (2.0: ≤15 s), 24–60 fps, 300–6000 px |
| Audio spec | wav/mp3, ≤15 MB each, 2–30 s (2.0: 2–15 s) |
| Task types | first-frame / first+last / omni-reference are **mutually exclusive** |
| Real faces | reference images/videos containing **real human faces are rejected** (the platform offers preset avatars and licensed assets instead; 3D character faces are unaffected) |

**Local video:** still not supported with Seedance-2.6 / 2.6-flash — the task API takes a reference video only as a public URL or an `asset://` id, never Base64 or local bytes. Ark has no "upload media with the Bearer key" endpoint — getting into `asset://` means the **asset-library OpenAPI** (`CreateAssetGroup` + `CreateAsset`, AK/SK signed, asynchronous ingest, and it takes a public URL rather than bytes). So `ArkVideo`'s `ref_video_url` accepts a public URL or an existing `asset://`; a local file must be hosted as an HTTPS link first. Reference **audio** is not affected — `ref_audio_path` is inlined.

### Local reference video through OpenList (optional)

`ArkVideo` accepts `ref_video_path` (absolute path, or a filename inside ComfyUI's `input` directory) as an alternative to `ref_video_url` in `参考素材 / reference` mode. Before submitting the task the node:

1. checks the local file (`.mp4` / `.mov`, 2–30 s and ≤200 MB are Ark's rules; the node checks suffix and size);
2. `PUT`s it to your OpenList instance (`/api/fs/put`) under the configured remote directory, under a content-addressed name `arkflex-<sha256[:24]>.mp4`: every call first asks OpenList for a fresh signed URL at that path and **reuses the existing file without re-uploading**; only when it is missing (or was deleted manually) does the node `PUT` the bytes (`Overwrite: false`, never overwrites). The plugin never deletes Netdisk files; cleanup stays manual;
3. calls `/api/fs/get` and uses the returned **signed proxy link** as `content[].video_url.url`.

Configure it once in **Settings → OpenList（网盘中转）**: OpenList URL (for example `https://pan.example.com:8105`, must be publicly reachable over HTTPS so Volcengine can pull from it), admin token (`docker exec openlist ./openlist admin token` on the OpenList host), and upload directory (default `/baidu`; that is the OpenList mount point. When the storage root is already the Netdisk folder `/ArkFlex` as in the bundled setup, files sit directly under `/baidu` — writing `/baidu/ArkFlex` would create an extra nested `ArkFlex` folder). The OpenList storage must have **网页代理/Web proxy enabled** so OpenList itself fetches from Baidu. Keep the OpenList site URL set to the public HTTPS origin with port, otherwise the returned link points at `localhost`. Files stay in the Netdisk folder; delete them there when no longer needed. `ref_video_path` and `ref_video_url` are mutually exclusive.

## Aliyun HappyWan: workspace-scoped host and uppercase task states

HappyWan is not reachable on the shared DashScope host; its endpoint is
`https://{WorkspaceId}.{region}.maas.aliyuncs.com` — paste that whole URL into the setting once;
the workspace and region are already in the host, so there are no separate fields. `WorkspaceId` is your own
environment detail and lives only in the local `config.json`, never in defaults or examples.

| Item | Rule |
| --- | --- |
| Create | `POST /api/v1/services/aigc/video-generation/video-synthesis` **with `X-DashScope-Async: enable`** (without it: “does not support synchronous calls”) |
| Poll | `GET /api/v1/tasks/{task_id}`; statuses are uppercase: `PENDING / RUNNING / SUCCEEDED / FAILED / CANCELED / UNKNOWN` (task ids live 24h) |
| Duration | `parameters.duration` is **seconds** (2–45); `-1` = auto, and **edit tasks require -1** |
| Frame rate | output is fixed at **24 fps** (matches H3, so no 25fps concat trap) |
| Media | first/last frame are **mutually exclusive** with reference image/video/audio; images and audio can be inlined as `data:`, **video only via public URL or `oss://`** |
| Limits | ≤50 reference images, ≤10 videos (≤45s total), ≤10 audios (≤45s total) |
| Settings | **阿里云百炼** → base URL (the host already carries workspace + region), API key, default model (`happywan`) |
| Model names | On the plan host (`token-plan.…`) only **`happywan`** exists; `happywan-prime` / `happywan-prime-us` return `Model not exist` (they may exist on a workspace host) |

The node binds each mode to its `reference_task_type` so invalid combinations cannot be built:
text/frames = `auto`, references = `reference`, edit = `edit` (forces `ratio=adaptive`, `duration=-1`), extend = `extend` (forces `adaptive`).

## Offline batches (¥0.3/s): three nodes, never a blocked queue

Sand's offline batch (`POST /v2/batches`) hands a JSONL to **idle capacity** — a 1h–168h completion window, no SLA, ¥0.3/s instead of ¥0.5/s online. It cannot be one blocking node: ComfyUI has a single synchronous queue, so hours inside a node stalls the whole instance, dies on restart, and has no resume point. The work is split the way the service works:

| Node | Does | Takes |
| --- | --- | --- |
| `SandBatchSubmit` | one JSONL row → `POST /v2/batches` (with `Idempotency-Key` so a retry can't double-bill) → `batch_id` | seconds |
| `SandBatchFetch` | progress + **incremental download** of settled rows (`wait_seconds=0` polls once; rows already taken are not re-downloaded) | seconds |
| `SandBatchStatus` | read-only progress, including an `insufficient_credits` pause | seconds |

Typical use: `Submit` at night → `Fetch` next morning (repeatable) → files under `output/sand/<prefix>/<batch_id>/<custom_id>.mp4`.

Worth knowing:

- **The body is the native v2 shape** (`parts[]` / `aspectRatio` / `generateAudio` / `enhancePrompt`), not `SandVideo`'s Ark-compatible body (`content[]` / `ratio`); the nodes assemble v2.
- **No first/last frame**: native v2 takes no `role`. Reference images (`reference_image`, 10 per task) work and may be inlined as Base64.
- **Billed per row**: rows that were never dispatched are free, and failed/expired (`batch_expired`) rows are refunded — batching is low-risk.
- **Result URLs expire** (30 days in production, 7 without CDN), so `Fetch` downloads immediately.
- **Preconditions**: the organisation must have batches enabled (`403 permission_denied` otherwise) and enough credits.

## What differs on Sand AI (Magi)

The newest docs at platform.sand.ai feature the **native `POST /v2/generations`** (`parts[]` / `aspectRatio` / `generateAudio` / `enhancePrompt`) and still fully document the **Ark-compatible** `POST /compatible/ark/api/v3/contents/generations/tasks` (`content[]` / `ratio` / `generate_audio` / `enhance_prompt`). `SandVideo` uses the Ark-compatible surface, so it reuses the Ark client and poll loop. Domain note: the docs use `https://api.sand.ai/compatible/ark/api/v3` (updated default); keys issued on the older `api.sandai.cn` must keep `sand.base_url = https://api.sandai.cn/compatible/ark/api/v3` (tested: the old key gets 401 invalid_api_key on the new domain). Everything that is *not* Ark is in the code, not in the docs:

| | Ark Seedance | Sand AI Magi |
| --- | --- | --- |
| Resolution | 480p / 720p / 1080p | **1080p only** |
| `ratio` | forbidden in first-frame modes (400) | **required on every task** (fixed ratio or `adaptive`) |
| `duration` | 4–30s | 4–30s or `-1` (model picks) |
| Extras | `generate_audio` | same, plus `enhance_prompt` |
| Terminal states | `failed` | also `expired` (handled as a failure) |
| Reference media | images as data URLs | images (≤10) as data URLs; local **video** (≤5 clips, each 2–30s, ≤30s combined) goes through the shared OpenList content-addressed reuse → signed HTTPS URL (public URL / existing asset:// also works); local **audio** (≤5 clips, ≤30s combined) still uploads to `POST /v1/assets` and references `asset://<id>`. Prompt ≤15,000 characters |
| Task types | includes independent `edit` | Ark-compatible `omni_reference_task_type` **only supports `auto`** (no dedicated edit type); use Seedance/HappyWan `video.edit` for source-preserving edits |

The docs also describe an **offline batch** API (`/v2/batches`: JSONL upload, idle-capacity scheduling, per-row billing, 1h–168h completion window). That one does not belong in a node graph — it is not a synchronous result. Use HTTP/scripts for batches; `SandVideo` uses the online Ark-compatible `/compatible/ark/api/v3/contents/generations/tasks` (the native online `POST /v2/generations` is not used yet). The latest docs also state: result `video_url` is valid for one hour and creation is not idempotent — resubmitting after a timeout may create a second billable task.

## Uninstall

Delete `custom_nodes/ComfyUI-ArkFlex` and restart. Nodes, settings entries and keys go with it.

## Tests

```bash
python3 -m unittest discover -s tests
```

Offline: endpoint resolution, migration, payloads, multipart framing, size validation, video mapping.

## License

MIT. Protocol details were cross-checked against `HinaAyanami/comfyui-ark-nodes` and `fkxianzhou/ComfyUI-Jimeng-API` (both MIT).
