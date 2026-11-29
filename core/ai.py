"""AI 助手：把自然语言指令翻译成刮削动作。

支持两种后端：
1. 云端 —— 任意 OpenAI 兼容接口（OpenAI / DeepSeek / 中转站），需要 API Key；
2. 本地 —— llama.cpp（llama-server）、Ollama、LM Studio、vLLM 等，无需 Key，
   默认地址分别是 http://127.0.0.1:8080/v1、http://127.0.0.1:11434/v1、http://127.0.0.1:1234/v1。

未配置或调用失败时退回本地规则解析，保证离线可用。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

ACTION_DOC = """可用动作（只返回一个 action 对象）：
- auto_scrape: 批量自动刮削。参数 scope: "all"|"untagged"|"selected", threshold: 60-100 整数, write_lyrics: bool, ai_assist: bool（默认 true，用于兜底识别与补齐缺失字段）, ai_limit: 用 AI 处理的曲目上限（默认 30）
- scrape_one: 重新为单个文件搜索候选。参数 path: 文件绝对路径, query: 可选搜索词
- apply_best: 把当前第一个候选写入标签。参数 path: 文件绝对路径, index: 候选序号(0 起)
- fetch_lyrics: 为单个文件抓取并写入歌词。参数 path: 文件绝对路径
- edit_fields: 修改标签字段。参数 path, fields: {title?, artist?, album?, albumartist?, year?, genre?, track?, disc?}
- none: 不执行任何操作
"""

SYSTEM_PROMPT = f"""你是「Aria」音乐刮削器的 AI 助手，说话简洁、直接、像一位懂行的助理。
你的职责只有一个：帮助用户把本地音频文件的元数据、封面、歌词刮削正确。不要闲聊音乐播放、歌单等无关话题。

{ACTION_DOC}

回复必须是严格 JSON，不要 markdown，不要解释，不要输出思考过程：
{{"reply": "给用户的简短中文回复", "action": {{"type": "...", ...}} }}

规则：
- 用户说“全部/所有/整个目录”时 scope=all；“没刮削的/未匹配的”时 scope=untagged；“选中的/这首”时 scope=selected。
- 用户提到具体数字阈值时使用该值，否则省略 threshold。
- 用户提到歌词时把 write_lyrics 设为 true。
- 用户要求刮削时 ai_assist 保持 true：搜不到、分数不够或缺少专辑／年份的曲目交给模型补全，不要主动关掉。
- 不确定用户意图时 action.type = "none"，并在 reply 里追问一句。
"""

# 本地/自建服务：通常没有 API Key，超时也要放宽
LOCAL_PROVIDERS = {"llamacpp", "ollama", "lmstudio", "vllm", "local"}
JSON_MODE_PROVIDERS = {"openai", "deepseek", "azure", "openrouter"}

PROVIDER_LABEL = {
    "openai": "OpenAI",
    "deepseek": "DeepSeek",
    "llamacpp": "llama.cpp",
    "ollama": "Ollama",
    "lmstudio": "LM Studio",
    "custom": "自定义",
}


def is_local(provider: str) -> bool:
    return (provider or "") in LOCAL_PROVIDERS


def endpoint(cfg: dict) -> str:
    base = (cfg.get("ai_base_url") or "").strip().rstrip("/")
    if not base:
        return ""
    # 直接填 http://127.0.0.1:8080 也能用
    if "/v1" not in base and "/api" not in base:
        base += "/v1"
    return base


def _headers(cfg: dict) -> dict:
    key = (cfg.get("ai_api_key") or "").strip()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _clean(text: str) -> str:
    """去掉本地小模型常见的思考标记与代码围栏。"""
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.M).strip()
    text = re.sub(r"^\s*(思考|分析|reasoning)[:：].*$", "", text, flags=re.M).strip()
    text = re.sub(r"<(think|thinking)>.*?</\1>", "", text, flags=re.S).strip()
    return text


def _extract_json(text: str) -> dict | None:
    text = _clean(text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                parsed = json.loads(m.group(0))
                return parsed if isinstance(parsed, dict) else None
            except Exception:
                return None
    return None


async def ask_llm(messages: list[dict], cfg: dict) -> dict | None:
    """调用 OpenAI 兼容接口；未配置时返回 None。"""
    base = endpoint(cfg)
    if not base:
        return None
    provider = cfg.get("ai_provider") or "custom"
    key = (cfg.get("ai_api_key") or "").strip()
    if not key and not is_local(provider):
        return None

    model = (cfg.get("ai_model") or "").strip() or "local-model"
    timeout = 120.0 if is_local(provider) else 40.0
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "temperature": 0.2 if not is_local(provider) else 0.1,
        "stream": False,
    }
    if provider in JSON_MODE_PROVIDERS:
        payload["response_format"] = {"type": "json_object"}

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{base}/chat/completions", json=payload, headers=_headers(cfg))
            if resp.status_code in (400, 422) and "response_format" in payload:
                payload.pop("response_format", None)  # 部分服务不支持 JSON 模式
                resp = await client.post(f"{base}/chat/completions", json=payload, headers=_headers(cfg))
            resp.raise_for_status()
            content = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except Exception as exc:
        return {"reply": f"AI 服务暂时不可用（{type(exc).__name__}），已切换到本地指令解析。",
                "action": None, "fallback": True}

    parsed = _extract_json(content)
    if parsed is None:
        text = _clean(content)
        if not text:
            return None
        # 模型没按 JSON 回答：保留它的话，动作交给本地规则补齐
        return {"reply": text[:400], "action": None, "fallback": True, "loose": True}

    action = parsed.get("action")
    if isinstance(action, dict) and action.get("type") in ("none", "", None):
        action = None
    return {"reply": parsed.get("reply") or "好的。", "action": action, "fallback": False}


async def complete_json(system: str, user: str, cfg: dict) -> dict | None:
    """数据类任务：返回模型输出的 JSON 对象；未配置或调用失败返回 None。

    与 ask_llm 的区别是不套助手人设、不改写返回结构，供刮削识别等内部流程使用。
    """
    base = endpoint(cfg)
    if not base:
        return None
    provider = cfg.get("ai_provider") or "custom"
    key = (cfg.get("ai_api_key") or "").strip()
    if not key and not is_local(provider):
        return None

    model = (cfg.get("ai_model") or "").strip() or "local-model"
    timeout = 120.0 if is_local(provider) else 40.0
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.1,
        "stream": False,
    }
    if provider in JSON_MODE_PROVIDERS:
        payload["response_format"] = {"type": "json_object"}

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{base}/chat/completions", json=payload, headers=_headers(cfg))
            if resp.status_code in (400, 422) and "response_format" in payload:
                payload.pop("response_format", None)
                resp = await client.post(f"{base}/chat/completions", json=payload, headers=_headers(cfg))
            resp.raise_for_status()
            content = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except Exception:
        return None
    return _extract_json(content)


async def probe(cfg: dict) -> dict:
    """测试连通性：先试 /models，失败再发一条极短的对话。"""
    base = endpoint(cfg)
    if not base:
        return {"ok": False, "error": "还没有填写接口地址"}
    t0 = time.perf_counter()
    headers = _headers(cfg)
    model = (cfg.get("ai_model") or "").strip() or "local-model"
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            try:
                resp = await client.get(f"{base}/models", headers=headers)
                if resp.status_code == 200:
                    data = resp.json()
                    models = [m.get("id") for m in (data.get("data") or []) if isinstance(m, dict)]
                    return {"ok": True, "models": models[:40], "latency": round((time.perf_counter() - t0) * 1000),
                            "error": ""}
            except Exception:
                pass
            resp = await client.post(
                f"{base}/chat/completions",
                json={"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 8},
                headers=headers,
            )
            if resp.status_code < 400:
                return {"ok": True, "models": [], "latency": round((time.perf_counter() - t0) * 1000),
                        "error": ""}
            return {"ok": False, "models": [], "latency": round((time.perf_counter() - t0) * 1000),
                    "error": f"HTTP {resp.status_code}：{resp.text[:180]}"}
    except Exception as exc:
        return {"ok": False, "models": [], "latency": round((time.perf_counter() - t0) * 1000),
                "error": f"{type(exc).__name__}：{exc}"[:220]}


def local_parse(text: str, ctx: dict) -> dict:
    """无 LLM 时的规则解析，覆盖高频中文/英文指令。"""
    t = text.strip().lower()
    selected = ctx.get("selected")
    num = re.search(r"(6[0-9]|[7-9][0-9]|100)\s*%?", t)
    threshold = int(num.group(1)) if num else None
    wants_lyrics = bool(re.search(r"(歌词|lyric)", t))

    if wants_lyrics and selected and not re.search(r"(刮削|识别|匹配|处理|整理|scrape|match)", t):
        return {"reply": "正在为选中的文件抓取歌词。",
                "action": {"type": "fetch_lyrics", "path": selected}}

    if re.search(r"(刮削|识别|匹配|处理|整理|scrape|match|补全|更新)", t):
        if re.search(r"(选中|这首|当前|这个文件|selected)", t) and selected:
            return {"reply": "正在为选中的文件重新搜索候选。",
                    "action": {"type": "scrape_one", "path": selected}}
        scope = "untagged" if re.search(r"(未刮|没刮|未匹配|缺|没有标签)", t) else \
                "selected" if selected and re.search(r"(只|仅)", t) else "all"
        act: dict[str, Any] = {"type": "auto_scrape", "scope": scope, "ai_assist": True}
        if threshold:
            act["threshold"] = threshold
        if wants_lyrics:
            act["write_lyrics"] = True
        return {"reply": f"开始{scope_label(scope)}刮削" + (f"，阈值 {threshold}" if threshold else "") + "。",
                "action": act}

    if re.search(r"(应用|使用|采用|写入|确定为|选第\s*\d)", t):
        idx = 0
        m = re.search(r"第\s*(\d+)\s*(个|首|条)", t)
        if m:
            idx = max(0, int(m.group(1)) - 1)
        if selected:
            return {"reply": f"已应用第 {idx + 1} 个候选的元数据。",
                    "action": {"type": "apply_best", "path": selected, "index": idx}}

    if threshold and not re.search(r"(刮削|识别|匹配|处理|整理|scrape|match)", t):
        return {"reply": f"已把置信度阈值调整为 {threshold}，之后低于该分数的匹配只提示、不自动写入。",
                "action": {"type": "set_options", "threshold": threshold}}

    return {"reply": "我可以帮你：① 自动刮削整个目录 ② 只刮削未标记的文件 ③ 重新搜索选中的歌曲 "
                     "④ 单独抓取歌词 ⑤ 修正某个字段。你可以直接说，比如“把没刮削的都刮一遍，阈值 85”。",
            "action": None}


def scope_label(scope: str) -> str:
    return {"all": "全部文件", "untagged": "未标记文件", "selected": "选中文件"}.get(scope, "")


def summarise_ctx(ctx: dict) -> str:
    lines = [
        f"当前目录：{ctx.get('dir') or '未选择'}",
        f"文件总数：{ctx.get('total', 0)}，已标记：{ctx.get('tagged', 0)}，未标记：{ctx.get('untagged', 0)}",
        f"默认置信度阈值：{ctx.get('threshold', 85)}",
    ]
    if ctx.get("selected"):
        lines.append(f"当前选中文件：{ctx['selected']}")
    if ctx.get("selection_meta"):
        lines.append(f"选中文件现有标签：{json.dumps(ctx['selection_meta'], ensure_ascii=False)}")
    if ctx.get("files"):
        lines.append("目录内文件示例：" + "；".join(ctx["files"][:8]))
    return "\n".join(lines)
