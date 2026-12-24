// Free LLM Gateway — Cloudflare Worker edition.
//
// One Worker serves both:
//   * an OpenAI-compatible API  (POST /v1/chat/completions, GET /v1/models)
//     backed by Workers AI's free daily allowance, with optional fallback
//     to external free-tier providers when their keys are configured as
//     Worker secrets (MEGASEEK_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY).
//   * a small AI tools web page at / (copywriting helpers) that calls the
//     same API, so the deployment is useful the moment it is live.

// Tried in order; model catalogs retire ids, so keep fallbacks.
const WORKERS_AI_MODELS = [
  "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
  "@cf/zai-org/glm-4.7-flash",
  "@cf/meta/llama-3.1-8b-instruct-fast",
];
const WORKERS_AI_MODEL = WORKERS_AI_MODELS[0];

const EXTERNAL_PROVIDERS = [
  {
    name: "megaseek",
    baseUrl: "https://api.megaseek.dev/v1",
    envKey: "MEGASEEK_API_KEY",
    model: "deepseek-v4.1-flash",
  },
  {
    name: "groq",
    baseUrl: "https://api.groq.com/openai/v1",
    envKey: "GROQ_API_KEY",
    model: "llama-3.3-70b-versatile",
  },
  {
    name: "openrouter",
    baseUrl: "https://openrouter.ai/api/v1",
    envKey: "OPENROUTER_API_KEY",
    model: "deepseek/deepseek-chat-v3-0324:free",
  },
];

const FALLBACK_STATUSES = new Set([0, 401, 403, 404, 408, 429, 500, 502, 503, 504]);

function json(status, obj) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

async function callExternal(provider, env, payload) {
  const body = { ...payload, model: provider.model, stream: false };
  let res;
  try {
    res = await fetch(`${provider.baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${env[provider.envKey]}`,
      },
      body: JSON.stringify(body),
    });
  } catch (err) {
    const e = new Error(`${provider.name} network error: ${err.message}`);
    e.status = 0;
    e.provider = provider.name;
    throw e;
  }
  if (!res.ok) {
    const text = await res.text();
    const e = new Error(`${provider.name} returned HTTP ${res.status}: ${text.slice(0, 200)}`);
    e.status = res.status;
    e.provider = provider.name;
    throw e;
  }
  return res.json();
}

async function callWorkersAI(env, payload) {
  let lastError = null;
  for (const model of WORKERS_AI_MODELS) {
    try {
      return await runWorkersAIModel(env, payload, model);
    } catch (err) {
      lastError = err;
    }
  }
  throw lastError;
}

async function runWorkersAIModel(env, payload, model) {
  const result = await env.AI.run(model, {
    messages: payload.messages,
    max_tokens: payload.max_tokens || 1024,
    temperature: payload.temperature ?? 0.7,
  });
  const content =
    typeof result === "string"
      ? result
      : result.response || result.choices?.[0]?.message?.content || "";
  if (!content) throw new Error(`empty response from ${model}`);
  return {
    id: `chatcmpl-${crypto.randomUUID()}`,
    object: "chat.completion",
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [
      {
        index: 0,
        message: { role: "assistant", content },
        finish_reason: "stop",
      },
    ],
    usage: result.usage || undefined,
  };
}

async function chatCompletion(env, payload) {
  const chain = EXTERNAL_PROVIDERS.filter((p) => env[p.envKey]);
  let lastError = null;
  for (const provider of chain) {
    try {
      const result = await callExternal(provider, env, payload);
      return { result, provider: provider.name };
    } catch (err) {
      lastError = err;
      if (!FALLBACK_STATUSES.has(err.status)) throw err;
    }
  }
  // Workers AI is always available on the free plan and goes last, so
  // configured external quotas are spent first.
  try {
    const result = await callWorkersAI(env, payload);
    return { result, provider: "cloudflare-workers-ai" };
  } catch (err) {
    if (lastError) throw lastError;
    err.status = 502;
    err.provider = "cloudflare-workers-ai";
    throw err;
  }
}

const TOOLS_PAGE = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小鱼AI工具箱 · 免费文案助手</title>
<style>
  body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;margin:0;background:#f6f8fc;color:#1c2733}
  main{max-width:720px;margin:0 auto;padding:24px 16px 48px}
  h1{font-size:24px;margin:8px 0 4px}
  .sub{color:#5b6b7b;margin:0 0 20px}
  .tools{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}
  .tools button{border:1px solid #cfd9e4;background:#fff;border-radius:999px;padding:8px 14px;cursor:pointer;font-size:14px}
  .tools button.active{background:#2563eb;color:#fff;border-color:#2563eb}
  textarea{width:100%;box-sizing:border-box;min-height:110px;border:1px solid #cfd9e4;border-radius:12px;padding:12px;font-size:15px}
  #go{margin-top:12px;background:#2563eb;color:#fff;border:0;border-radius:12px;padding:12px 28px;font-size:16px;cursor:pointer}
  #go:disabled{opacity:.5}
  #out{margin-top:20px;background:#fff;border:1px solid #e2e9f2;border-radius:12px;padding:16px;white-space:pre-wrap;line-height:1.7;min-height:60px}
  footer{margin-top:24px;color:#8a99a8;font-size:13px}
  a{color:#2563eb}
</style>
</head>
<body>
<main>
  <h1>🐟 小鱼AI工具箱</h1>
  <p class="sub">免费文案助手，由 free-llm-gateway 驱动（免费额度串联，限流自动切换）。</p>
  <div class="tools" id="tools"></div>
  <textarea id="input" placeholder=""></textarea>
  <br><button id="go">生成</button>
  <div id="out">结果会出现在这里。</div>
  <footer>开源项目：<a href="https://github.com/Lord-Duo/free-llm-gateway">github.com/Lord-Duo/free-llm-gateway</a> · API 兼容 OpenAI 格式：POST /v1/chat/completions</footer>
</main>
<script>
const TOOLS = [
  { id:"xhs", name:"小红书文案", hint:"输入产品或主题，比如：宿舍小冰箱，夏天冰西瓜", prompt:"你是一名小红书文案高手。根据用户给的主题写一篇小红书笔记：标题带emoji、正文口语化有画面感、分段短、结尾加5个相关话题标签。只输出文案本身。" },
  { id:"name", name:"起名助手", hint:"输入要起名的东西和风格，比如：给蓝发鲸鱼女仆形象起名，可爱一点", prompt:"你是一名起名专家。根据用户需求给出10个名字，每个名字附一句简短寓意说明，风格贴合需求。只输出名单。" },
  { id:"rewrite", name:"文案改写", hint:"粘贴要改写的文字", prompt:"把用户给的文字改写得更流畅、更有感染力，保持原意和大致长度。只输出改写后的文字。" },
  { id:"weekly", name:"周报生成", hint:"输入这周做了什么，流水账也行", prompt:"根据用户的工作流水账生成一份条理清晰的周报：本周完成、进行中、下周计划三部分，语言专业简洁。只输出周报。" },
  { id:"chat", name:"随便聊聊", hint:"想问什么都可以", prompt:"你是一个友好、简洁的中文助手。" },
];
let current = TOOLS[0];
const toolsEl = document.getElementById("tools");
const inputEl = document.getElementById("input");
const outEl = document.getElementById("out");
const goEl = document.getElementById("go");
function renderTools(){
  toolsEl.innerHTML = "";
  for (const t of TOOLS){
    const b = document.createElement("button");
    b.textContent = t.name;
    if (t === current) b.className = "active";
    b.onclick = () => { current = t; inputEl.placeholder = t.hint; renderTools(); };
    toolsEl.appendChild(b);
  }
}
inputEl.placeholder = current.hint;
renderTools();
goEl.onclick = async () => {
  const text = inputEl.value.trim();
  if (!text){ outEl.textContent = "先输入点内容吧。"; return; }
  goEl.disabled = true; outEl.textContent = "生成中…";
  try{
    const res = await fetch("/v1/chat/completions", {
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({ model:"auto", messages:[
        {role:"system", content: current.prompt},
        {role:"user", content: text},
      ]}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error?.message || res.status);
    outEl.textContent = data.choices[0].message.content;
  }catch(e){
    outEl.textContent = "出错了：" + e.message + "，稍后再试。";
  }finally{ goEl.disabled = false; }
};
</script>
</body>
</html>`;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/index.html")) {
      return new Response(TOOLS_PAGE, {
        headers: { "Content-Type": "text/html; charset=utf-8" },
      });
    }

    if (request.method === "GET" && (url.pathname === "/health" || url.pathname === "/healthz")) {
      return json(200, {
        status: "ok",
        providers: [
          ...EXTERNAL_PROVIDERS.filter((p) => env[p.envKey]).map((p) => p.name),
          "cloudflare-workers-ai",
        ],
      });
    }

    if (request.method === "GET" && url.pathname === "/v1/models") {
      return json(200, {
        object: "list",
        data: [
          ...EXTERNAL_PROVIDERS.filter((p) => env[p.envKey]).map((p) => ({
            id: p.model,
            object: "model",
            owned_by: p.name,
          })),
          { id: WORKERS_AI_MODEL, object: "model", owned_by: "cloudflare-workers-ai" },
        ],
      });
    }

    if (request.method === "POST" && url.pathname === "/v1/chat/completions") {
      if (env.GATEWAY_KEY) {
        const auth = request.headers.get("Authorization") || "";
        if (auth !== `Bearer ${env.GATEWAY_KEY}`) {
          return json(401, { error: { message: "invalid gateway key" } });
        }
      }
      let payload;
      try {
        payload = await request.json();
      } catch {
        return json(400, { error: { message: "invalid JSON body" } });
      }
      if (!Array.isArray(payload.messages) || payload.messages.length === 0) {
        return json(400, { error: { message: "messages is required" } });
      }
      try {
        const { result, provider } = await chatCompletion(env, payload);
        result.x_gateway_provider = provider;
        return json(200, result);
      } catch (err) {
        const status = err.status >= 400 && err.status < 600 ? err.status : 502;
        return json(status, { error: { message: err.message, provider: err.provider } });
      }
    }

    return json(404, { error: { message: "not found" } });
  },
};
