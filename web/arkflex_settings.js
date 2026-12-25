import { app } from "../../scripts/app.js";

// Provider pages in ComfyUI's Settings dialog:
//
//   方舟 Ark      → 密钥（标准 / Agent Plan）  · 图片（默认接入面） · 视频（默认接入面）
//   Sand AI       → 连接（地址 / Key）         · 视频（默认模型）
//   阿里云百炼     → 连接（业务空间 / 地域 / Key）· 视频（默认模型）
//   OpenAI 兼容   → 连接（地址 / Key / 参考图方式） · 图片（默认模型）
//
// ComfyUI groups settings by `category[0]` / `category[1]`, which is why both
// levels are given explicitly — an id like `Ark.StandardApiKey` alone would put
// each entry in its own sub-group.
//
// Secrets are write-only from this dialog: on change they are POSTed to
// /arkflex/settings (which writes the pack's config.json) and the field is
// replaced by a marker. Nothing secret stays in comfy.settings.json, so
// deleting the node folder is a complete uninstall.
// ComfyUI may be mounted under a prefix (e.g. /comfyui/ inside the DSH panel);
// resolve against document.baseURI so the request follows that prefix.
const ENDPOINT = new URL("arkflex/settings", document.baseURI).pathname;

// Must match the marker string the dialog writes; it is never sent as a key.
const MARKER = "✅ 已保存到 config.json（卸载插件即清除）";

// 设置页右侧输入框默认太窄，域名 / 模型名会被截断（截图里 `https://llm-d1ltzw3iqn`
// 就是一例）。统一加宽，让完整值可见、可全选复制。
function ensureWideInputStyle() {
  const id = "arkflex-settings-width";
  if (document.getElementById(id)) return;
  const style = document.createElement("style");
  style.id = id;
  // 每一行设置是 <div data-setting-id="DashScope.ApiKey">（ComfyUI 新版设置面板的结构），
  // 输入框在行内是 flex-1 min-w-0，所以按行加 min-width 才真的变宽。
  // 宽度要"够看完整值"但别把左边的标签挤扁：输入框给 360–460，标签保持原宽不收缩。
  // 这些输入框没有 type 属性（默认 text），所以不能用 input[type='text'] 选。
  // 实测（1280 宽视口）：输入框 ~494px 时，最长标签「接口地址（base_url）」152px 不被压缩，
  // 域名也能整条显示（scrollWidth 不超）。所以给 520px / 40vw 起步、标签固定不收缩。
  // 注意：这些输入框没有 type 属性（默认 text），不能用 input[type='text'] 选。
  style.textContent = [
    "div[data-setting-id] input,",
    "div[data-setting-id] textarea {",
    "  flex: 1 1 auto !important;",
    "  min-width: min(520px, 40vw) !important;",
    "  max-width: min(580px, 48vw) !important;",
    "}",
    "div[data-setting-id] [id$='-label'] {",
    "  flex: 0 0 auto !important;",
    "  white-space: nowrap !important;",
    "}",
    "div[data-setting-id] > * { min-width: 0; }",
  ].join("\n");
  document.head.appendChild(style);
}

const ARK_SURFACES = [
  { value: "standard", text: "标准 API（/api/v3）" },
  { value: "agent-plan", text: "Agent Plan（/api/plan/v3）" },
];

const REFS_MODES = [
  { value: "json", text: "json — data URL（方舟 / 多数中转）" },
  { value: "multipart", text: "multipart — /images/edits 上传（OpenAI 官方）" },
  { value: "none", text: "none — 不接受参考图" },
];

// Server-known values. ComfyUI fires onChange when a field merely loses focus, so a
// stale tab would silently POST its old value back over a newer config.json. Only
// values that actually changed (and only after the page has been hydrated from the
// server) are allowed to write.
const known = {};
let hydrated = false;

function shouldWrite(field, value) {
  if (!hydrated) return false;
  if (typeof value !== "string") return false;
  if (known[field] === value) return false;
  return true;
}

async function post(payload) {
  const response = await fetch(ENDPOINT, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await response.json().catch(() => null);
  if (!response.ok || !body || body.ok !== true) {
    throw new Error(body?.error || `HTTP ${response.status}`);
  }
  return body;
}

function complain(error) {
  console.error("[ArkFlex] save failed:", error);
  app.ui.dialog?.show?.(`Ark Flex：保存失败 —— ${error?.message || error}`);
}

// A secret: save it, then show the marker. Blank or marker values (a second
// onChange fired by that write) are ignored.
async function adoptSecret(settingId, field, value) {
  const text = typeof value === "string" ? value.trim() : "";
  if (text === "" || text === MARKER) return;
  // 密钥是"填了才存"的：页面刚加载时不算改动；但用户重新填同一把 key 时仍要允许覆盖
  if (!hydrated && known[field] === text) return;
  try {
    await post({ [field]: text });
    known[field] = text;
    app.ui.settings.setSettingValue(settingId, MARKER);
  } catch (error) {
    complain(error);
  }
}

async function adopt(settingId, field, value) {
  if (typeof value !== "string") return;
  try {
    await post({ [field]: value });
  } catch (error) {
    complain(error);
    return;
  }
  if (settingId === "OpenAI.RefsMode") return;
}

// Plain values (addresses, model names) are mirrored back into the field so the
// dialog shows what config.json actually says.
async function adoptVisible(field, value) {
  const text = typeof value === "string" ? value.trim() : "";
  if (text === "" || !shouldWrite(field, text)) return;
  try {
    await post({ [field]: text });
    known[field] = text;
  } catch (error) {
    complain(error);
  }
}

const SECRETS = [
  ["Ark.StandardApiKey", "arkStandard"],
  ["Ark.PlanApiKey", "arkPlan"],
  ["OpenAI.ApiKey", "openaiApiKey"],
  ["OpenList.Token", "openlistToken"],
];

app.registerExtension({
  name: "ArkFlex.Settings",
  settings: [
    {
      id: "Ark.StandardApiKey",
      name: "标准 API Key（/api/v3）",
      category: ["方舟 Ark","密钥","标准 API Key（/api/v3）"],
      type: "text",
      defaultValue: "",
      tooltip: "粘贴即保存到 custom_nodes/ComfyUI-ArkFlex/config.json，字段变成「已保存」标记；再粘一次即覆盖。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("Ark.StandardApiKey", "arkStandard", value);
      },
    },
    {
      id: "Ark.PlanApiKey",
      name: "Agent Plan Key（/api/plan/v3）",
      category: ["方舟 Ark","密钥","Agent Plan Key（/api/plan/v3）"],
      type: "text",
      defaultValue: "",
      tooltip: "Agent Plan 控制台的 Key；与标准入口不通用，粘错入口会得到 403（节点会说明）。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("Ark.PlanApiKey", "arkPlan", value);
      },
    },
    {
      id: "Ark.ImageSurface",
      name: "图片默认接入面",
      category: ["方舟 Ark","图片","图片默认接入面"],
      type: "combo",
      options: ARK_SURFACES,
      defaultValue: "standard",
      tooltip: "Ark 图片节点上 profile 选「自定义」时的回退；一般节点上选 profile 就够了。",
      onChange(value) {
        void adopt("Ark.ImageSurface", "imageDefault", value);
      },
    },
    {
      id: "Ark.VideoSurface",
      name: "视频默认接入面",
      category: ["方舟 Ark","视频","视频默认接入面"],
      type: "combo",
      options: ARK_SURFACES,
      defaultValue: "standard",
      tooltip: "视频只支持方舟；这里决定默认走标准入口还是 Agent Plan。",
      onChange(value) {
        void adopt("Ark.VideoSurface", "videoDefault", value);
      },
    },
    {
      id: "Sand.BaseUrl",
      name: "接口地址（base_url）",
      category: ["Sand AI", "连接", "接口地址（base_url）"],
      type: "text",
      defaultValue: "",
      tooltip: "留空即用默认的方舟兼容端点 https://api.sandai.cn/compatible/ark/api/v3 。只有走自建代理时才需要改。",
      onChange(value) {
        void adoptVisible("sandBaseUrl", value);
      },
    },
    {
      id: "Sand.ApiKey",
      name: "API Key",
      category: ["Sand AI", "连接", "API Key"],
      type: "text",
      defaultValue: "",
      tooltip: "Sand AI 开放平台的组织级 Key（Bearer）。也可以改用环境变量 SAND_API_KEY。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("Sand.ApiKey", "sandApiKey", value);
      },
    },
    {
      id: "Sand.VideoModel",
      name: "默认模型",
      category: ["Sand AI", "视频", "默认模型"],
      type: "text",
      defaultValue: "magi-2",
      tooltip: "SandVideo 节点的初始模型（可改；节点上也能覆盖）。",
      onChange(value) {
        void adoptVisible("sandVideoModel", value);
      },
    },
    {
      id: "DashScope.BaseUrl",
      name: "接口地址（base_url）",
      category: ["阿里云百炼", "连接", "接口地址（base_url）"],
      type: "text",
      defaultValue: "",
      tooltip: "百炼的业务空间地址：https://{WorkspaceId}.{region}.maas.aliyuncs.com —— 域名里已经含业务空间与地域，填这一个就够，节点上无需再填。",
      onChange(value) {
        void adoptVisible("dashscopeBaseUrl", value);
      },
    },
    {
      id: "DashScope.ApiKey",
      name: "API Key",
      category: ["阿里云百炼", "连接", "API Key"],
      type: "text",
      defaultValue: "",
      tooltip: "百炼控制台的 API Key（也会读环境变量 DASHSCOPE_API_KEY）。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("DashScope.ApiKey", "dashscopeApiKey", value);
      },
    },
    {
      id: "DashScope.VideoModel",
      name: "默认模型",
      category: ["阿里云百炼", "视频", "默认模型"],
      type: "text",
      defaultValue: "happywan-prime",
      tooltip: "HappyWanVideo 节点的初始模型（可改；节点上也能覆盖）。",
      onChange(value) {
        void adoptVisible("dashscopeVideoModel", value);
      },
    },
    {
      id: "OpenAI.BaseUrl",
      name: "接口地址（base_url）",
      category: ["OpenAI 兼容","连接","接口地址（base_url）"],
      type: "text",
      defaultValue: "",
      tooltip: "到版本号为止，例如 https://你的中转/v1 。保存到 config.json 的 openai.apiyi.base_url。",
      onChange(value) {
        void adoptVisible("openaiBaseUrl", value);
      },
    },
    {
      id: "OpenAI.ApiKey",
      name: "API Key",
      category: ["OpenAI 兼容","连接","API Key"],
      type: "text",
      defaultValue: "",
      tooltip: "粘贴即保存进插件目录；字段变成「已保存」标记，不在 ComfyUI 全局设置里留明文。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("OpenAI.ApiKey", "openaiApiKey", value);
      },
    },
    {
      id: "OpenAI.RefsMode",
      name: "参考图传输方式",
      category: ["OpenAI 兼容","连接","参考图传输方式"],
      type: "combo",
      options: REFS_MODES,
      defaultValue: "json",
      tooltip:
        "图生图时怎么送参考图：json=塞进 JSON body 的 image 字段（方舟 / 多数中转）；multipart=真正的 /images/edits 上传（OpenAI 官方）；none=不允许参考图。不确定就用 json。",
      onChange(value) {
        void adopt("OpenAI.RefsMode", "openaiRefsMode", value);
      },
    },
    {
      id: "OpenAI.DefaultModel",
      name: "默认模型",
      category: ["OpenAI 兼容","图片","默认模型"],
      type: "text",
      defaultValue: "gpt-image-2.6-sunburst",
      tooltip: "节点上 model 留空时使用；也可以直接写进节点。",
      onChange(value) {
        void adoptVisible("openaiModel", value);
      },
    },
    {
      id: "Ark.ImageModel",
      name: "默认模型",
      category: ["方舟 Ark","图片","默认模型"],
      type: "text",
      defaultValue: "doubao-seedream-5-0-pro",
      tooltip: "ArkImage 节点的初始模型（可改；节点上也能覆盖）。",
      onChange(value) {
        void adoptVisible("arkImageModel", value);
      },
    },
    {
      id: "Ark.VideoModel",
      name: "默认模型",
      category: ["方舟 Ark","视频","默认模型"],
      type: "text",
      defaultValue: "doubao-seedance-2-6-flash-261215",
      tooltip: "ArkVideo 节点的初始模型（可改；节点上也能覆盖）。",
      onChange(value) {
        void adoptVisible("arkVideoModel", value);
      },
    },
    {
      id: "OpenList.BaseUrl",
      name: "OpenList 地址（base_url）",
      category: ["OpenList（网盘中转）", "连接", "OpenList 地址（base_url）"],
      type: "text",
      defaultValue: "",
      tooltip: "你自己部署的 OpenList 公网地址，例如 https://pan.example.com:8105（不要填 /@manage 或 /p/...）。ArkVideo 的 ref_video_path 会先把本地视频上传到网盘，再用 OpenList 的签名直链交给 Seedance。",
      onChange(value) {
        void adoptVisible("openlistBaseUrl", value);
      },
    },
    {
      id: "OpenList.Token",
      name: "管理员令牌（Token）",
      category: ["OpenList（网盘中转）", "连接", "管理员令牌（Token）"],
      type: "text",
      defaultValue: "",
      tooltip: "OpenList 管理员 token：在服务器上执行 docker exec openlist ./openlist admin token 获取。粘贴即保存到 config.json；不填任何视频直链给插件以外的人。",
      attrs: { autocomplete: "off" },
      onChange(value) {
        void adoptSecret("OpenList.Token", "openlistToken", value);
      },
    },
    {
      id: "OpenList.RemoteDir",
      name: "上传目录（OpenList 内路径）",
      category: ["OpenList（网盘中转）", "视频", "上传目录（OpenList 内路径）"],
      type: "text",
      defaultValue: "/baidu",
      tooltip: "参考视频上传到 OpenList 的哪个目录，必须已真实存在。默认 /baidu（OpenList 挂载点）。若 OpenList 存储的根目录已经指到网盘 /ArkFlex，这里就只填 /baidu；写成 /baidu/ArkFlex 会在网盘里多套一层空文件夹。",
      onChange(value) {
        void adoptVisible("openlistRemoteDir", value);
      },
    },
  ],

  async setup() {
    ensureWideInputStyle();
    // Secrets arrive as markers so the dialog reflects "already saved".
    for (const [id, field] of SECRETS) {
      const current = app.ui.settings.getSettingValue(id, "");
      if (typeof current === "string" && current.trim() !== "" && current.trim() !== MARKER) {
        // A value typed before this version: move it into config.json.
        await adoptSecret(id, field, current);
      }
    }
    // Visible values come from config.json, so they are never stale.
    try {
      const response = await fetch(ENDPOINT);
      const body = await response.json();
      const ark = body?.ark || {};
      const sand = body?.sand || {};
      const ds = body?.dashscope || {};
      const openai = body?.openai || {};
      const ol = body?.openlist || {};
      const defaults = body?.defaults || {};
      // 记下服务端真值：之后任何"没变化的 blur"都不会写回旧值
      Object.assign(known, {
        _refresh: undefined,
      });
      const serverValues = {
        dashscopeBaseUrl: ds.baseUrl,
        dashscopeVideoModel: ds.videoModel,
        dashscopeApiKey: ds.apiKey ? "saved" : "",
        sandBaseUrl: sand.baseUrl,
        sandVideoModel: sand.videoModel,
        sandApiKey: sand.apiKey ? "saved" : "",
        openaiBaseUrl: openai.baseUrl,
        openaiModel: openai.model,
        arkImageModel: ark.imageModel,
        arkVideoModel: ark.videoModel,
        openlistBaseUrl: ol.baseUrl,
        openlistRemoteDir: ol.remoteDir,
        openlistToken: ol.token ? "saved" : "",
      };
      for (const [key, value] of Object.entries(serverValues)) {
        if (typeof value === "string") known[key] = value;
      }
      const setIfDifferent = (id, value) => {
        if (typeof value !== "string" || value === "") return;
        if (app.ui.settings.getSettingValue(id, "") === value) return;
        app.ui.settings.setSettingValue(id, value);
      };
      setIfDifferent("OpenAI.BaseUrl", openai.baseUrl);
      setIfDifferent("OpenAI.DefaultModel", openai.model);
      setIfDifferent("Ark.ImageModel", ark.imageModel);
      setIfDifferent("Ark.VideoModel", ark.videoModel);
      setIfDifferent("Sand.BaseUrl", sand.baseUrl);
      setIfDifferent("DashScope.BaseUrl", ds.baseUrl);
      setIfDifferent("DashScope.VideoModel", ds.videoModel);
      setIfDifferent("Sand.VideoModel", sand.videoModel);
      setIfDifferent("OpenList.BaseUrl", ol.baseUrl);
      setIfDifferent("OpenList.RemoteDir", ol.remoteDir);
      if (typeof openai.refsMode === "string" && openai.refsMode) {
        app.ui.settings.setSettingValue("OpenAI.RefsMode", openai.refsMode);
      }
      for (const [id, saved] of [
        ["Ark.StandardApiKey", ark.standard],
        ["Ark.PlanApiKey", ark.agentPlan],
        ["Sand.ApiKey", sand.apiKey],
        ["DashScope.ApiKey", ds.apiKey],
        ["OpenAI.ApiKey", openai.apiKey],
        ["OpenList.Token", ol.token],
      ]) {
        if (saved && app.ui.settings.getSettingValue(id, "") !== MARKER) {
          app.ui.settings.setSettingValue(id, MARKER);
        }
      }
      if (defaults.image === "standard" || defaults.image === "agent-plan") {
        app.ui.settings.setSettingValue("Ark.ImageSurface", defaults.image);
      }
      if (defaults.video === "standard" || defaults.video === "agent-plan") {
        app.ui.settings.setSettingValue("Ark.VideoSurface", defaults.video);
      }
    } catch (error) {
      console.warn("[ArkFlex] could not read the saved settings:", error);
    } finally {
      // 让本轮的 setSettingValue 触发的 onChange 落空，之后再放行
      setTimeout(() => { hydrated = true }, 0);
    }
  },
});
