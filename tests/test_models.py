import asyncio
import json
import socket

import httpx
import pytest

from nightshift.models import LmStudioLlm, ModelError, create_model, require_loopback


@pytest.mark.parametrize("url", [
    "https://generativelanguage.googleapis.com/v1", "http://192.168.1.5:1234/v1", "http://127.0.0.1.evil.test/v1",
    "http://127.0.0.1@evil.test/v1", "https://127.0.0.1/v1", "",
])
def test_only_loopback_model_servers_are_accepted(url):
    with pytest.raises(ModelError):
        require_loopback(url)


@pytest.mark.parametrize("backend", ["gemini", "vertex_ai", "openai", ""])
def test_cloud_backends_do_not_exist(monkeypatch, backend):
    monkeypatch.setenv("NIGHTSHIFT_BACKEND", backend or "gemini")
    with pytest.raises(ModelError):
        create_model(backend)


def test_full_shift_opens_no_external_connection(monkeypatch, desk, investigate):
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "must-not-be-used")
    real, attempts = socket.socket.connect, []

    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if host not in ("127.0.0.1", "::1"):
            attempts.append(host)
            raise OSError("blocked")
        return real(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: attempts.append(host) or [])
    desk.break_site("cleanup")
    investigate(desk)
    assert desk.run["status"] == "awaiting_approval" and attempts == []


def test_lmstudio_protocol_through_the_real_runner(desk, investigate):
    """A mock server speaks the chat-completions format. This checks translation, not AI quality."""
    requests = []

    def server(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        names = {t["function"]["name"] for t in body["tools"]}
        done = sum(m["role"] == "tool" for m in body["messages"])

        def call(tool, args):
            return {"tool_calls": [{"id": f"c{len(requests)}", "type": "function",
                                    "function": {"name": tool, "arguments": json.dumps(args)}}]}
        if "probe_site" in names:
            msg = call(["probe_site", "read_log"][done], {}) if done < 2 else {"content": "<think>x</think>主圖不見了"}
        elif "list_files" in names:
            msg = [call("list_files", {"area": "media"}), call("search_runbook", {"query": "image 404 release"}),
                   {"content": "漏傳圖片"}][done]
        else:
            msg = call("propose_repair", {"runbook_ids": ["RB-02"], "diagnosis": "漏傳圖片", "evidence_ids": ["E1", "E3"],
                                          "actions": ["resync_media"]}) if not done else {"content": "已提案"}
        return httpx.Response(200, json={"choices": [{"message": msg}], "usage": {
            "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})

    desk.model = LmStudioLlm(model="mock", base_url="http://127.0.0.1:1234/v1")
    desk.model._transport = httpx.MockTransport(server)
    desk.break_site("media")
    events = investigate(desk)
    run = desk.run
    assert run["status"] == "awaiting_approval" and run["is_ai"]
    assert run["tokens"] == 15 * len(requests) and run["llm_calls"] == len(requests)
    assert "主圖不見了" in [e.get("text") for e in events]
    for body in requests:
        ids = [c["id"] for m in body["messages"] for c in m.get("tool_calls", [])]
        assert [m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"] == ids
    schema = next(t["function"]["parameters"] for t in requests[-1]["tools"] if t["function"]["name"] == "propose_repair")
    assert schema["type"] == "object" and schema["properties"]["actions"]["items"]["type"] == "string"


def test_model_server_errors_are_readable():
    llm = LmStudioLlm(model="mock", base_url="http://localhost:1234/v1")
    llm._transport = httpx.MockTransport(lambda r: httpx.Response(500))
    from google.adk.models.llm_request import LlmRequest

    async def ask():
        return [r async for r in llm.generate_content_async(LlmRequest())]
    with pytest.raises(ModelError, match="500"):
        asyncio.run(ask())
