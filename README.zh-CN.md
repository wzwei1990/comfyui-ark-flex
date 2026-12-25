# Ark Flex · ComfyUI 节点（方舟 Seedream / Seedance + Sand AI Magi + OpenAI 兼容图片）

七个节点，菜单里只有一个根：

```
ArkFlex
├─ 图片   方舟 Seedream · OpenAI 兼容
├─ 视频   Seedance（方舟） · Magi（Sand）
└─ 批量   Magi 提交 · Magi 取结果 · Magi 进度
```

| 节点 | 负责 | 连接来自 |
| --- | --- | --- |
| `ArkImage` | 火山方舟 **Seedream** 图片（文生图 / 图生图） | 设置 → **方舟 Ark** |
| `OpenAIImage` | **任何 OpenAI 兼容图片接口**（apiyi 等中转、官方 `/v1`） | 设置 → **OpenAI 兼容** |
| `ArkVideo` | 火山方舟 **Seedance** 视频（文生 / 首帧 / 首尾帧 / 参考素材；本地参考视频可经 OpenList 上传网盘） | 设置 → **方舟 Ark** + **OpenList（网盘中转）** |
| `SandVideo` | **Sand AI Magi** 视频（同四种模式；本地参考视频经 OpenList 内容寻址复用→签名直链，参考音频走 Sand asset 上传） | 设置 → **Sand AI** + **OpenList（网盘中转）** |
| `SandBatchSubmit` / `SandBatchFetch` / `SandBatchStatus` | **Sand AI 离线批量**（0.3 元/秒，三段式） | 设置 → **Sand AI** |
| `HappyWanVideo` | **阿里云百炼 HappyWan** 视频（文生 / 首尾帧 / 参考素材 / 编辑 / 延长） | 设置 → **阿里云百炼** |

三家的设置、下拉、节点都是分开的 —— 不会出现"一个 profile 下拉里混着方舟和第三方中转"。

## 为什么需要它

火山方舟有**两套 API 入口**，请求体一样，但 **Key 不通用**：

| 入口 | Base URL | 说明 |
| --- | --- | --- |
| 标准 API | `https://ark.cn-beijing.volces.com/api/v3` | `/images/generations`、`/contents/generations/tasks` |
| Agent Plan | `https://ark.cn-beijing.volces.com/api/plan/v3` | 请求体一致，**必须用 Agent Plan 控制台的 Key** |

用标准 Key 打 Agent Plan 地址会 **403**，反过来也一样。多数现成节点把标准地址写死，于是 Agent Plan 的 Key 直接不可用。

**入口与模型也不是任意组合**（实测 2026-11）：

| 模型 | 可用入口 | 另一入口的错误 |
| --- | --- | --- |
| `doubao-seedream-5-0-pro`（图片） | **Agent Plan** | 标准入口 404 `InvalidEndpointOrModel.NotFound` |
| `doubao-seedance-2-5-flash-261115`（视频） | **标准 API** | Agent Plan 404 `UnsupportedModel: does not support the agent plan feature` |

`ArkVideo` 的默认视频模型现在是 `doubao-seedance-2-6-flash-261215`（Doubao-Seedance-2.6-flash：720p / 1080p，4–30 秒、24fps，参考素材上限 10 张图 / 5 个视频 / 5 段音频）；2.5 与 2.0 系列仍保留在节点下拉里。

所以典型配置就是**图片走 plan、视频走 standard**（`defaults.image = agent-plan`、`defaults.video = standard`）。节点上的 `profile` 默认值取自这两个字段。

另外：**首帧 / 首尾帧模式不能传 `ratio`** —— 方舟会返回 `400 InvalidParameter.TaskTypeConstraint`，宽高比跟随首帧图；节点已自动省略。

本包把"入口"做成 **profile（接入面）**：一个有名字的 `(base_url, api_key)` 组合，按节点选择；图片和视频可以各走一套。第三方 OpenAI 兼容接口则单独归到 `openai` 那一节，和方舟互不影响。

## 特性

- **三家彻底分开**：方舟 / Sand AI / OpenAI 兼容各有节点与设置页，配置分段，不共用下拉。
- **按节点选接入面**：`standard`、`agent-plan`，或自己加的方舟 profile；单次调用可用 `base_url_override` / `api_key_override` 覆盖。
- **Key 存在插件目录**：`custom_nodes/ComfyUI-ArkFlex/config.json`（已 gitignore），**卸载 = 删目录 = Key 一起消失**，ComfyUI 全局设置里不留明文。
- **参考图两种送法**：`json`（data URL，方舟与多数中转）或 `multipart`（真正的 `/images/edits` 上传）；节点上可单独覆盖。
- **`custom_model` / 自定义模型**：下拉没有的模型、端点 id 直接填（新的 `doubao-*` 就靠它）。
- **`extra_json`**：浅合并进请求体，接口新增参数不用改代码。
- **报错能看懂**：403 会说明当前指向哪个入口、Key 很可能属于另一个；尺寸不合法会直接说要求。
- **零三方依赖**：只用标准库；图片解码用 ComfyUI 自带的 torch / numpy / Pillow。

## 安装

```bash
cd ComfyUI/custom_nodes
git clone https://github.com/wzwei1990/comfyui-ark-flex.git ComfyUI-ArkFlex
```

重启 ComfyUI，节点分别出现在 **Ark / 火山方舟**（三个）与 **Sand AI / Magi**（`SandVideo`）。

## 配置（三页设置，十一个项）

**ComfyUI 设置 → 方舟 Ark**

| 二级 | 设置项 | 写到 `config.json` |
| --- | --- | --- |
| 密钥 | 标准 API Key（/api/v3） | `ark.standard.api_key` |
| 密钥 | Agent Plan Key（/api/plan/v3） | `ark.agent-plan.api_key` |
| 图片 | 图片默认接入面（standard / agent-plan） | `defaults.image` |
| 视频 | 视频默认接入面 | `defaults.video` |

**ComfyUI 设置 → Sand AI**

| 二级 | 设置项 | 写到 `config.json` |
| --- | --- | --- |
| 连接 | 接口地址（base_url，留空即用官方兼容端点） | `sand.base_url` |
| 连接 | API Key（组织级 Bearer） | `sand.api_key` |
| 视频 | 默认模型（默认 `magi-2`） | `sand.video_model` |

**ComfyUI 设置 → OpenAI 兼容**

| 二级 | 设置项 | 写到 `config.json` |
| --- | --- | --- |
| 连接 | 接口地址（base_url，到版本号为止） | `openai.apiyi.base_url` |
| 连接 | API Key | `openai.apiyi.api_key` |
| 连接 | 参考图传输方式（json / multipart / none） | `openai.apiyi.refs_mode` |
| 图片 | 默认模型 | `openai.apiyi.model` |

- 粘贴 Key 后会**立即写入插件目录的 `config.json`**，字段变成 `✅ 已保存到 config.json（卸载插件即清除）` 的标记（不是空白，避免"以为没填上"）；再粘一次即覆盖。
- 也可以手写 `config.json`（照 `config.example.json`），或用环境变量 `ARK_API_KEY` / `SAND_API_KEY`。
- 优先级：`节点覆盖 → config.json 对应区间 → ARK_API_KEY / SAND_API_KEY → 内置默认`。

```jsonc
// config.json
{
  "ark": {
    "standard":   { "base_url": "https://ark.cn-beijing.volces.com/api/v3",      "api_key": "…" },
    "agent-plan": { "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3", "api_key": "…" }
  },
  "openai": {
    "apiyi": { "base_url": "https://你的中转/v1", "api_key": "…", "refs_mode": "json", "model": "你的模型名" }
  },
  "defaults": { "image": "standard", "video": "standard" }
}
```

旧版本（`profiles` + `kind`）的配置在读取时会**自动迁移**到上面两段，不用重填 Key。

## 参考图传输方式（refs_mode）

图生图 / 带参考图时，参考图怎么送到接口：

| 值 | 行为 | 适用 |
| --- | --- | --- |
| `json` | 参考图转成 data URL，放进 JSON body 的 `image` 字段 | 方舟、多数第三方中转（apiyi 等） |
| `multipart` | `POST /images/edits`，真正的多文件上传 | OpenAI 官方接口或要求标准 edits 形态的服务 |
| `none` | 不允许参考图 | 只做文生图，或该接口不支持 |

不知道就保持 `json`；如果图生图报 400 / 415 / "unsupported"，改成 `multipart`。节点上的 `refs_mode` 可对单个节点覆盖。

## 尺寸

- `ArkImage`：`size` 预设，或同时填 `width`/`height`（两者都 >0 才生效；**方舟要求 16 的倍数**）。
- `OpenAIImage`：`size` 字符串（如 `1024x1024`），或 `width`/`height` 覆盖（不限 16 的倍数）。
- `ArkVideo`：`width`/`height` 会映射到方舟的 `ratio` + 分辨率档，`length`（帧）按 `fps` 换算成 4–30 秒。Seedance-2.6 系列没有 480p 档：由尺寸推出来的 480p 会自动升到 720p（2.6-flash 只支持 720p / 1080p）。
- `SandVideo`：同样把 `width`/`height` 映射成 `ratio`，`length` 换算成 4–30 秒；也支持 `ratio=adaptive`、`duration=-1`（让模型自选时长）。**分辨率固定 `1080p`**，`ratio` **必须每次都传**（Magi 不会像 Seedance 那样从首帧图推导，首尾帧模式下也照传）。

## 参考素材：数量不固定，视频要先上传

ComfyUI 没有"动态数量的输入口"，所以两个视频节点都按下面的方式给到**不限个数**的参考图：

1. **接批次**。`ref_image1..3` 每个口都可以接 `ImageBatch` 链（或任何输出批次 IMAGE 的节点）。节点会把批次按帧展开——批次里 5 帧就是 5 张参考图，3 个口 × N 帧全部累计。单任务上限 10 张（服务端限制），超了会在提交前报错，不会白扣费。
2. **参考视频 / 参考音频**（`SandVideo`）。本地参考视频（`ref_video_path`）复用与 ArkVideo / HappyWanVideo 相同的 OpenList 内容寻址上传：已存在就复用并重新取签名直链，不存在才上传；签名 HTTPS URL 直接作为 `reference_video`（与 `ref_video_url` 二选一，仅参考素材模式）。本地参考音频（`ref_audio_path`）仍 `POST /v1/assets` 上传拿 id，再以 `asset://<id>` 引用；也都可以直接填公网 HTTPS 直链（允许签名 query，但必须无需 Cookie/额外头即可下载）或已有的 `asset://`。最新文档上限：参考图 ≤10 张；参考视频 ≤5 段、每段 2–30 秒且合计 ≤30 秒、MP4/MOV ≤200MB；参考音频 ≤5 段、合计 ≤30 秒、WAV/MP3 ≤15MB；提示词 ≤15,000 字符。
3. **混用规则**：`参考素材` 模式可以混（图 + 视频 + 音频）；`首帧` / `首尾帧` 模式**不能**混入参考素材，混了会在本地就报错（服务端也会拒）。

## 方舟（Seedance）的参考视频也一样：能传，但要先有 URL

方舟的「全模态参考生视频」在 `content[]` 里就是下面两种 part（和图片同一层）：

```json
{"type": "video_url", "role": "reference_video", "video_url": {"url": "https://…/ref.mp4"}}
{"type": "audio_url", "role": "reference_audio", "audio_url": {"url": "data:audio/wav;base64,…"}}
```

| 项 | 规则 |
| --- | --- |
| 视频 URL | **公网 HTTPS 直链** 或 **`asset://<素材ID>`**；**不支持 base64** |
| 音频 URL | 公网 HTTPS / `asset://` / **`data:audio/wav|mp3;base64,…`**（≤15MB，可内联） |
| 数量（Seedance-2.6 / 2.5 · 2.6-flash / 2.5-flash · 2.0） | 参考图 30 / 10 / 9 张；参考视频 10 / 5 / 3 个；参考音频 10 / 5 / 3 段 |
| 视频规格 | mp4/mov，单个 ≤200MB，2–30 秒（2.0 系列 2–15 秒），总时长 ≤30 秒（2.0 ≤15 秒），24–60 fps，300–6000 px |
| 音频规格 | wav/mp3，单段 ≤15MB，2–30 秒（2.0 系列 2–15 秒） |
| 三场景 | `首帧` / `首尾帧` / `全模态参考` **互斥**，不能混 |
| 真人脸 | **不接受含真人人脸的参考图/视频**（平台另有预置虚拟人像 / 授权素材方案；3D 角色脸不受影响） |

**本地视频怎么办**：Seedance-2.6 / 2.6-flash 仍然不行——创建任务接口的参考视频只收公网 URL 或 `asset://<素材ID>`，不接受 Base64 或本地文件字节。方舟没有"用一个 Bearer Key 直接上传媒体"的接口——进 `asset://` 要走**素材库 OpenAPI**（`CreateAssetGroup` + `CreateAsset`，AK/SK 签名、异步入库、而且要求传入的是公网 URL，不接受 base64）。所以 `ArkVideo` 的 `ref_video_url` 只收公网 URL / 已有的 `asset://`；**本地视频想用，先自己托管成 HTTPS 直链**。参考音频不受这个限制——`ref_audio_path` 会直接内联。

### 本地参考视频经 OpenList 上传（可选）

`ArkVideo` 在「参考素材 / reference」与「视频编辑 / edit」模式下支持 `ref_video_path`（绝对路径，或 ComfyUI `input` 目录下的文件名），与 `ref_video_url` 二选一。提交任务前节点会：

1. 检查本地文件（方舟要求 mp4/mov、2–30 秒、≤200MB；节点本地会检查后缀和大小）；
2. 目标文件按内容寻址命名 `arkflex-<SHA-256 前24位>.mp4`：每次先向 OpenList 要这个路径的最新签名直链，**文件已存在就直接复用、不再上传**；只有不存在（或已被手动删除）时才 `PUT /api/fs/put` 上传（`Overwrite: false`，不覆盖同名文件）。插件不会自动删除网盘文件，清理留给你在网盘/OpenList 手动处理；
3. `POST /api/fs/get` 取回**带签名的代理直链**，填进 `content[].video_url.url` 交给 Seedance。

在 **设置 → OpenList（网盘中转）** 配置一次：OpenList 公网地址（例如 `https://pan.example.com:8105`，必须 HTTPS 且火山方舟能访问）、管理员令牌（在部署 OpenList 的机器执行 `docker exec openlist ./openlist admin token`）、上传目录（默认 `/baidu`，即 OpenList 挂载点。若存储根目录已经指到网盘 `/ArkFlex`，文件直接在 `/baidu` 下；写成 `/baidu/ArkFlex` 会在网盘里多套一层 `ArkFlex` 空文件夹）。OpenList 里该存储必须开启**网页代理**，由它带百度 UA 回源；OpenList 后台「站点 URL」要填带端口的公网地址，否则生成的直链会是 localhost。上传后的文件会留在网盘目录里，不用了自己在网盘/OpenList 里删除。

## 阿里云百炼 HappyWan：业务空间专属域名 + 大写状态

HappyWan 不是 DashScope 公共域名能调的模型，端点形如
`https://{WorkspaceId}.{region}.maas.aliyuncs.com` —— 直接把这一整条粘进设置页的「接口地址」即可，
业务空间与地域都在域名里，不需要再分两个字段填。`WorkspaceId` 属于你的环境信息，只写在本机 `config.json`
（插件不会把它写进默认值或示例）。

| 项 | 规则 |
| --- | --- |
| 创建 | `POST /api/v1/services/aigc/video-generation/video-synthesis`，必须带 **`X-DashScope-Async: enable`**（缺了报 “does not support synchronous calls”） |
| 查询 | `GET /api/v1/tasks/{task_id}`，状态大写：`PENDING / RUNNING / SUCCEEDED / FAILED / CANCELED / UNKNOWN`（task_id 24 小时有效） |
| 时长 | `parameters.duration` 是**秒**（2–45）；`-1` = 智能时长，**视频编辑任务必须 -1** |
| 帧率 | 输出固定 **24 fps**（和 H3 一致，拼接不会有 25fps 那个坑） |
| 素材 | 首帧 / 尾帧 与 参考图 / 参考视频 / 参考音频 **互斥**；图片与音频可内联 `data:`，**视频只收公网 URL 或 `oss://`** |
| 上限 | 参考图 ≤50、参考视频 ≤10（总 ≤45s）、参考音频 ≤10（总 ≤45s） |
| 设置页 | **阿里云百炼** → 接口地址（base_url，域名里已含业务空间与地域）/ API Key / 默认模型（默认 `happywan`） |
| 模型名 | **实测套餐域名（`token-plan.…`）只认 `happywan`**；`happywan-prime` / `happywan-prime-us` 返回 `Model not exist`，业务空间域名下可能可用 |

节点把「模式」和 `reference_task_type` 绑死，避免拼出非法组合：文生 / 首帧 / 尾帧 / 首尾帧 = `auto`，
参考素材 = `reference`，视频编辑 = `edit`（强制 `ratio=adaptive`、`duration=-1`），视频延长 = `extend`（强制 `adaptive`）。

## 离线批量（0.3 元/秒）：拆成三个节点，不阻塞队列

Sand 的离线批量（`POST /v2/batches`）把 JSONL 里的任务交给**闲时算力**跑，完成窗口 1h–168h、不承诺时效，单价 0.3 元/秒（在线是 0.5）。它**不能做成一个阻塞节点**：ComfyUI 只有一条同步队列，卡几小时会把整个实例占住，重启即丢、也没有断点续跑。所以按服务本身的形态拆成三段：

| 节点 | 做什么 | 耗时 |
| --- | --- | --- |
| `SandBatchSubmit` | 组一行 JSONL → `POST /v2/batches`（带 `Idempotency-Key` 防重复扣费）→ 输出 `batch_id` | 几秒 |
| `SandBatchFetch` | 查进度 + **增量下载**已结算的行（`wait_seconds=0` 只查一次；已下载的行不会重复下载） | 秒级 |
| `SandBatchStatus` | 只读进度，含余额不足导致的 `insufficient_credits` 暂停 | 秒级 |

用法：晚上 `Submit` → 第二天 `Fetch`（可多次）→ 文件落在 `output/sand/<prefix>/<batch_id>/<custom_id>.mp4`。

几条必须知道的：

- **body 是原生 v2 形状**：`parts[]` / `aspectRatio` / `generateAudio` / `enhancePrompt`，和 `SandVideo` 的方舟兼容体（`content[]` / `ratio`）不是同一套，节点内部已按 v2 组装。
- **不支持首帧 / 尾帧**：原生 v2 不收 `role`。参考图（`reference_image`，单任务上限 10 张）可以混着用，也能内联 Base64。
- **按行扣费**：未派发的行不扣费，失败 / 过期（`batch_expired`）全额退款——所以一次提交一批是低风险的。
- **结果链接会过期**：生产 30 天（未走 CDN 7 天），`Fetch` 一拿到就落盘，别只记 URL。
- **前置条件**：组织需开通离线批量（未开通返回 `403 permission_denied`），且余额够。

## Sand AI（Magi）的几点不一样

最新官方文档（platform.sand.ai）主推**原生 `POST /v2/generations`**（`parts[]` / `aspectRatio` / `generateAudio` / `enhancePrompt`），同时仍完整保留 **Ark 兼容接口** `POST /compatible/ark/api/v3/contents/generations/tasks`（`content[]` / `ratio` / `generate_audio` / `enhance_prompt`）。`SandVideo` 走的是 Ark 兼容接口，因此复用了同一套客户端与轮询。域名注意：官方新文档用 `https://api.sand.ai/compatible/ark/api/v3`（代码默认已更新），但用旧 `api.sandai.cn` 签发的 Key 必须继续把 `sand.base_url` 配成 `https://api.sandai.cn/compatible/ark/api/v3`（实测旧 Key 打新域名会 401 invalid_api_key）。写在代码里的差异只有这些：

| | 方舟 Seedance | Sand AI Magi |
| --- | --- | --- |
| 分辨率 | 480p / 720p / 1080p 三档 | **只有 1080p** |
| `ratio` | 首帧 / 首尾帧模式**不能传**（会 400） | **必须传**（固定比例或 `adaptive`），首尾帧模式也一样 |
| `duration` | 4–30 秒 | 4–30 秒或 `-1`（模型自选） |
| 参数名 | `generate_audio` | 同 Ark，额外有 `enhance_prompt` |
| 终态 | `failed` | 多一个 `expired`（客户端已按失败处理） |
| 参考素材 | 参考图 data URL | 参考图（≤10 张）data URL；本地**视频**（≤5 段、每段 2–30s 且总 ≤30s）经共享 OpenList 内容寻址复用 → 签名 HTTPS 直链（也可填公网直链/已有 asset://）；本地**音频**（≤5 段、总 ≤30s）仍 `POST /v1/assets` 上传成 `asset://<id>`。提示词 ≤15,000 字符 |
| 任务类型 | 支持独立 `edit` 等 | Ark 兼容的 `omni_reference_task_type` **只支持 `auto`**（没有独立 edit 类型）；编辑类请用 Seedance/HappyWan 的 `video.edit` |

官方文档里的**离线批量**（`/v2/batches`，上传 JSONL、闲时算力、按行扣费、完成窗口 1h–168h）不适合放进节点图：它不是同步出片接口。批量请直接用 HTTP/脚本；`SandVideo` 只走在线的 Ark 兼容接口 `/compatible/ark/api/v3/contents/generations/tasks`（原生在线接口 `POST /v2/generations` 暂未切换）。另外最新文档写明：结果 `video_url` 有效期 1 小时，任务创建不是幂等的，超时重发可能重复扣费。

## 卸载

删掉 `custom_nodes/ComfyUI-ArkFlex` 并重启 —— 节点、设置项、Key 一起消失，没有残留。

## 测试

```bash
python3 -m unittest discover -s tests
```

离线运行（网络与 torch 都被隔离）：端点解析、迁移、请求体、multipart 帧格式、尺寸校验、视频换算。

## 许可

MIT。协议细节参考了 `HinaAyanami/comfyui-ark-nodes` 与 `fkxianzhou/ComfyUI-Jimeng-API`（均为 MIT）。
