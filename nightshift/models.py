"""Model backends. There is no cloud backend, so this prototype cannot spend money.

- `scripted`: a test double. It is NOT AI. It exercises the real ADK Runner, tools,
  and approval flow without a model.
- `lmstudio`: a local model through LM Studio's OpenAI-compatible API. Only loopback
  addresses are accepted, and a failure never falls back to `scripted`.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import urlsplit

import httpx
from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types
from pydantic import PrivateAttr

EVIDENCE_MARKER = "EVIDENCE_JSON:\n"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ModelError(RuntimeError):
    """A local model problem that should be shown to the person on shift."""


def require_loopback(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in LOOPBACK or parts.username:
        raise ModelError("只允許連到本機的模型伺服器（127.0.0.1），已拒絕其他位址。")
    return url.rstrip("/")


def create_model(backend: str | None = None) -> BaseLlm:
    backend = (backend or os.getenv("NIGHTSHIFT_BACKEND", "scripted")).strip().lower()
    if backend == "scripted":
        return ScriptedLlm(model="scripted-test-double")
    if backend == "lmstudio":
        name = os.getenv("NIGHTSHIFT_MODEL", "").strip()
        if not name:
            raise ModelError("請先用 NIGHTSHIFT_MODEL 指定 LM Studio 已載入的模型名稱。")
        return LmStudioLlm(model=name, base_url=os.getenv("LMSTUDIO_URL", "http://127.0.0.1:1234/v1"))
    raise ModelError(f"未知的模型後端：{backend}。只支援 scripted 與 lmstudio。")


def _call(tool: str, /, **args: Any) -> types.Part:
    return types.Part(function_call=types.FunctionCall(name=tool, args=args))


class ScriptedLlm(BaseLlm):
    """Deterministic stand-in that follows the evidence, never the injected fault ID."""

    _english: bool = PrivateAttr(default=False)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        names = set(llm_request.tools_dict)
        done = sum(1 for c in llm_request.contents for p in c.parts or [] if p.function_response)
        instruction = str(llm_request.config.system_instruction or "")
        self._english = "plain English" in instruction
        evidence: list[dict] = []
        if EVIDENCE_MARKER in instruction:
            evidence, _ = json.JSONDecoder().raw_decode(instruction.split(EVIDENCE_MARKER, 1)[1])
        yield LlmResponse(content=types.Content(role="model", parts=self._next(names, done, evidence)))

    def _next(self, names: set[str], done: int, evidence: list[dict]) -> list[types.Part]:
        if "probe_site" in names:
            steps = [_call("probe_site"), _call("read_log")]
            return [steps[done]] if done < 2 else [types.Part(text="已完成網站檢查，並讀過今晚的紀錄。")]

        probe = next((e["data"] for e in evidence if e["tool"] == "probe_site"), [])
        problem = next((row for row in probe if row["problem"]), None)
        path = problem["path"] if problem else ""
        if path == "/" and problem["status"] == 503:
            looks = [_call("read_config", name="maintenance")]
            query = "home page 503 maintenance mode after release"
        elif path == "/admin" and problem["status"] == 403:
            looks = [_call("read_config", name="access")]
            query = "admin 403 access rule manager role"
        elif path.startswith("/static/") and problem["status"] == 404:
            looks = [_call("list_files", area="static")]
            query = "stylesheet css 404 missing after release"
        elif path == "/admin":
            looks = [_call("list_files", area="vault"), _call("read_config", name="cleanup")]
            query = "protected page 503 auth config missing after cleanup"
        elif path and problem["status"] == 404:
            looks = [_call("list_files", area="media"), _call("read_config", name="media_manifest")]
            query = "image 404 missing media after release"
        elif path:
            looks = [_call("read_config", name="cache")]
            query = "static css no-store cache-control origin traffic"
        else:
            looks, query = [], "slow first response cold start"

        if "propose_repair" not in names:
            steps = [*looks, _call("search_runbook", query=query)]
            return [steps[done]] if done < len(steps) else [types.Part(text="已比對設定、檔案與維運手冊。")]

        if done:
            return [types.Part(text="提案已送交安全檢查。")]
        ids = [e["id"] for e in evidence]
        books = next((e["data"] for e in evidence if e["tool"] == "search_runbook"), [])
        if not problem or not books:
            return [_call("propose_repair", runbook_ids=[], diagnosis="網站目前正常，不需要修復。", evidence_ids=ids, actions=[])]
        return [_call(
            "propose_repair", runbook_ids=[books[0]["runbook_id"]], evidence_ids=ids, actions=books[0]["approved_actions"],
            diagnosis=f"{path} has a problem ({problem['problem']}). It matches runbook {books[0]['runbook_id']}." if self._english
            else f"{path} 出現異常（{problem['problem']}），符合手冊 {books[0]['runbook_id']}。",
        )]


def _schema(schema: types.Schema | None) -> dict:
    if schema is None:
        return {"type": "object", "properties": {}}
    out: dict[str, Any] = {}
    if schema.type:
        out["type"] = schema.type.value.lower()
    if schema.description:
        out["description"] = schema.description
    if schema.enum:
        out["enum"] = schema.enum
    if schema.items:
        out["items"] = _schema(schema.items)
    if schema.properties is not None:
        out["properties"] = {k: _schema(v) for k, v in schema.properties.items()}
    if schema.required:
        out["required"] = schema.required
    return out


def to_chat_payload(model: str, request: LlmRequest) -> dict:
    """Translate an ADK request into an OpenAI-compatible chat request."""
    messages: list[dict] = []
    if request.config.system_instruction:
        messages.append({"role": "system", "content": str(request.config.system_instruction)})
    pending: list[tuple[str, str]] = []
    counter = 0
    for content in request.contents:
        texts = [p.text for p in content.parts or [] if p.text and not p.thought]
        calls = []
        for part in content.parts or []:
            if part.function_call:
                counter += 1
                call_id = part.function_call.id or f"call_{counter}"
                pending.append((part.function_call.name, call_id))
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": part.function_call.name,
                    "arguments": json.dumps(part.function_call.args or {}, ensure_ascii=False)}})
            elif part.function_response:
                name = part.function_response.name
                match = next((p for p in pending if p[0] == name), (name, f"call_{counter}"))
                if match in pending:
                    pending.remove(match)
                messages.append({"role": "tool", "tool_call_id": part.function_response.id or match[1],
                                 "content": json.dumps(part.function_response.response, ensure_ascii=False)})
        if calls:
            messages.append({"role": "assistant", "content": "\n".join(texts), "tool_calls": calls})
        elif texts:
            messages.append({"role": "assistant" if content.role == "model" else "user", "content": "\n".join(texts)})
    tools = []
    for tool in request.config.tools or []:
        for fn in tool.function_declarations or []:
            tools.append({"type": "function", "function": {
                "name": fn.name, "description": fn.description or "",
                "parameters": fn.parameters_json_schema or _schema(fn.parameters)}})
    payload = {"model": model, "messages": messages, "temperature": 0, "max_tokens": 2048, "stream": False,
               "reasoning_effort": os.getenv("NIGHTSHIFT_REASONING", "none")}
    if tools:
        payload["tools"] = tools
    return payload


def from_chat_response(data: dict) -> LlmResponse:
    choices = data.get("choices") or []
    if not choices:
        raise ModelError("本機模型沒有回傳內容。")
    message = choices[0].get("message") or {}
    parts = []
    text = (message.get("content") or "").rsplit("</think>", 1)[-1].strip()
    if text:
        parts.append(types.Part(text=text))
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        try:
            args = json.loads(fn.get("arguments") or "{}")
        except json.JSONDecodeError:
            args = {}  # ADK then reports the missing arguments back to the model.
        parts.append(types.Part(function_call=types.FunctionCall(
            id=call.get("id") or None, name=fn.get("name"), args=args if isinstance(args, dict) else {})))
    if not parts:
        raise ModelError("本機模型回傳了空白內容。")
    usage = data.get("usage") or {}
    meta = None
    if usage:
        meta = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=usage.get("prompt_tokens"), candidates_token_count=usage.get("completion_tokens"),
            total_token_count=usage.get("total_tokens"))
    return LlmResponse(content=types.Content(role="model", parts=parts), usage_metadata=meta)


class LmStudioLlm(BaseLlm):
    base_url: str
    _transport: Any = PrivateAttr(default=None)  # Tests inject a mock transport here.

    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)
        self.base_url = require_loopback(self.base_url)

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        payload = to_chat_payload(self.model, llm_request)
        try:
            # trust_env=False ignores proxy settings, so traffic stays on this computer.
            async with httpx.AsyncClient(timeout=180, trust_env=False, transport=self._transport) as client:
                res = await client.post(f"{self.base_url}/chat/completions", json=payload)
                res.raise_for_status()
                data = res.json()
        except httpx.HTTPStatusError as exc:
            raise ModelError(f"本機模型回傳 HTTP {exc.response.status_code}，請確認模型已載入。") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError("連不上本機模型，請確認 LM Studio 已啟動伺服器。") from exc
        yield from_chat_response(data)
