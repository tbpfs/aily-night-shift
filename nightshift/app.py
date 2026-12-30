"""Local web app. Bind it to 127.0.0.1 only."""

from __future__ import annotations

import json
import os
import re
import time
from contextlib import aclosing
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nightshift.desk import Desk, DeskError
from nightshift.meaning import create_search
from nightshift.models import create_model
from nightshift.sandbox import FAULTS

ROOT = Path(__file__).resolve().parent.parent
WEB = {"/": "index.html", "/app.js": "app.js", "/en.js": "en.js", "/style.css": "style.css"}

SHOP_EN = [
    ('lang="zh-Hant"', 'lang="en"'), ("夜晚營業中的楓葉雜貨店", "Maple Corner Shop, open at night"),
    ("楓葉雜貨店門口", "The front of Maple Corner Shop"), ("楓葉雜貨店", "Maple Corner Shop"), ("開到天亮，歡迎光臨。", "Open all night. Come on in."),
    ("營業中", "OPEN"), ("店長後台", "Manager page"), ("登入設定正常，今日訂單 18 筆。", "Sign-in works. 18 orders today."),
    ("503 後台暫停服務", "503 Manager page unavailable"), ("登入設定無法載入。", "The sign-in settings could not be loaded."),
    ("403 不能進入", "403 No access"), ("你的帳號沒有權限。", "Your account does not have permission."), ("網站維護中", "Under maintenance"),
    ("我們很快回來。", "We will be back soon."), ("維護中", "Maintenance"), ("500 首頁出錯", "500 Home page error"), ("請稍後再試。", "Please try again later."),
]


class BreakRequest(BaseModel):
    fault: str


class InvestigateRequest(BaseModel):
    lang: Literal["zh", "en"] = "zh"


class RunRequest(BaseModel):
    run_id: str


def create_app(desk: Desk | None = None) -> FastAPI:
    if desk is None:
        runtime = Path(os.getenv("NIGHTSHIFT_RUNTIME", ROOT / ".runtime"))
        desk = Desk(runtime / "sandbox", create_model(), history=runtime / "history.jsonl", search=create_search())
    started = int(time.time())
    app = FastAPI(title="Aily Night Shift", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Requiring JSON forces a CORS preflight, so other websites cannot press approve.
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "只接受 JSON。"}, status_code=415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'self'; base-uri 'none'"
        return response

    @app.exception_handler(DeskError)
    async def desk_error(_: Request, exc: DeskError) -> JSONResponse:
        return JSONResponse({"error": str(exc)}, status_code=409)

    @app.get("/api/state")
    def state() -> dict:
        return {**desk.state(), "faults": [
            {"id": f.id, "level": f.level, "label": f.label, "visitor_sees": f.visitor_sees} for f in FAULTS.values() if f.level in ("easy", "hard", "scale", "real")]}

    @app.get("/api/history")
    def history() -> list[dict]:
        return desk.history.recent()

    @app.post("/api/break")
    async def break_site(body: BreakRequest) -> dict:
        desk.break_site(body.fault)
        return desk.state()

    @app.post("/api/reset")
    async def reset() -> dict:
        desk.reset()
        return desk.state()

    @app.post("/api/investigate")
    async def investigate(body: InvestigateRequest) -> StreamingResponse:
        if desk.busy:
            raise DeskError("艾莉正在調查，請等她完成。")

        async def lines():
            # Close the run at once if the browser disconnects, so the desk is not left busy.
            async with aclosing(desk.investigate(body.lang)) as events:
                async for event in events:
                    yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(lines(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    @app.post("/api/approve")
    async def approve(body: RunRequest) -> dict:
        desk.approve(body.run_id)
        return desk.state()

    @app.post("/api/reject")
    async def reject(body: RunRequest) -> dict:
        desk.reject(body.run_id)
        return desk.state()

    @app.get("/sandbox/{path:path}")
    async def sandbox_page(path: str, lang: str = "zh") -> Response:
        res = desk.sandbox.respond("/" + path)
        body = res.body
        if res.media_type.startswith("text/html"):
            # A new address after every change, so the browser cannot show a stored copy of a missing file.
            version = f"lang={'en' if lang == 'en' else 'zh'}&v={started}-{desk.sandbox.revision}"
            body = re.sub(r'(/sandbox/(?:media|static)/[^"?]+)"', rf'\1?{version}"', body)
        if lang == "en":  # Only the words change. Status and headers stay the same.
            for old, new in SHOP_EN:
                body = body.replace(old, new)
        return Response(body, status_code=res.status, media_type=res.media_type,
                        headers={"Cache-Control": res.cache_control})

    for route, name in WEB.items():
        app.get(route)(lambda name=name: FileResponse(ROOT / "web" / name, headers={"Cache-Control": "no-cache"}))
    return app
