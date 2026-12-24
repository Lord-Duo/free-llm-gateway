# Free LLM Gateway

An OpenAI-compatible proxy that chains **free-tier LLM providers** with
automatic fallback. When one provider hits its daily quota or rate limit
(HTTP 429), the request transparently falls through to the next provider,
so a single exhausted free tier does not break your app.

Zero dependencies — Python 3.10+ standard library only.

## Why

Free tiers are generous but fragmented: each provider has its own daily
quota, rate limit, and model names. This gateway gives you one endpoint,
one API shape, and a fallback chain across all of them:

| Provider | Free tier (check current terms) | Default model |
| --- | --- | --- |
| [MegaSeek](https://megaseek.dev) | 100M tokens/day, no card | `deepseek-v4.1-flash` |
| [Groq](https://console.groq.com) | daily token quota, very fast | `llama-3.3-70b-versatile` |
| [OpenRouter](https://openrouter.ai) | `:free` models | `deepseek/deepseek-chat-v3-0324:free` |
| [Google Gemini](https://aistudio.google.com) | free Flash-Lite quota | `gemini-2.5-flash-lite` |

> Free-tier terms change often. Verify quotas with each provider, and
> never send secrets or customer data to a provider you do not trust —
> free endpoints may log requests.

## Live demo

**小鱼 AI 工具箱** (free copywriting tools powered by this gateway): https://lordxduo.dpdns.org

OpenAI-compatible API: `POST https://lordxduo.dpdns.org/v1/chat/completions`

## Quick start

```bash
git clone https://github.com/Lord-Duo/free-llm-gateway.git
cd free-llm-gateway

export MEGASEEK_API_KEY="..."     # any subset of providers works
export GROQ_API_KEY="..."
export OPENROUTER_API_KEY="..."
export GEMINI_API_KEY="..."

python3 -m free_llm_gateway
# free-llm-gateway 0.1.0 on http://127.0.0.1:8787
# fallback chain: megaseek -> groq -> openrouter -> gemini
```

Then point any OpenAI-compatible client at it:

```bash
curl http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "Hello!"}]}'
```

The response is the upstream provider's JSON, plus an
`x_gateway_provider` field naming the provider that actually answered.

## Configuration

| Environment variable | Purpose |
| --- | --- |
| `MEGASEEK_API_KEY` / `GROQ_API_KEY` / `OPENROUTER_API_KEY` / `GEMINI_API_KEY` | Enable a built-in provider |
| `<KEY>_MODEL` (e.g. `GROQ_API_KEY_MODEL`) | Override that provider's model |
| `FREE_LLM_PROVIDERS` | JSON list of custom OpenAI-compatible providers, tried first |
| `FREE_LLM_HOST` / `FREE_LLM_PORT` | Bind address (default `127.0.0.1:8787`) |
| `FREE_LLM_GATEWAY_KEY` | If set, clients must send `Authorization: Bearer <key>` |

Custom provider example:

```bash
export FREE_LLM_PROVIDERS='[{"name":"cloudflare","base_url":"https://api.cloudflare.com/client/v4/accounts/<account-id>/ai/v1","api_key":"...","model":"@cf/meta/llama-3.1-8b-instruct"}]'
```

## Fallback rules

The gateway falls through to the next provider on rate limits (429),
auth/quota problems (401/403/404), timeouts, and upstream outages
(5xx / network errors). A `400` is returned immediately — the request
itself is malformed and retrying elsewhere would not help.

## Endpoints

- `POST /v1/chat/completions` — OpenAI-compatible chat completions
  (streaming supported, with fallback before the first byte)
- `GET /v1/models` — models in the current chain
- `GET /health` — status and active provider chain

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## Roadmap

- [x] Streaming (SSE) passthrough
- [ ] Per-provider quota tracking and smart ordering
- [x] Cloudflare Workers deployment (API + tools web page)
- [ ] Docker image
- [ ] More built-in free providers

## License

[MIT](LICENSE)

## Cloudflare Workers deployment

The `worker/` directory contains a Cloudflare Worker edition: the same
OpenAI-compatible API backed by Workers AI's free daily allowance (with
fallback to any external providers whose keys you set as Worker secrets),
plus a small AI tools web page at `/`.

```bash
cd worker
npm install
npx wrangler login
npm run deploy
# optional external providers:
npx wrangler secret put MEGASEEK_API_KEY
npx wrangler secret put GROQ_API_KEY
npx wrangler secret put OPENROUTER_API_KEY
```
