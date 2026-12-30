"""Local web app. Bind it to 127.0.0.1 only."""

from __future__ import annotations

import json
import os
from contextlib import aclosing
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from nightshift.desk import Desk, DeskError
from nightshift.models import create_model
from nightshift.sandbox import FAULTS

ROOT = Path(__file__).resolve().parent.parent
WEB = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}


class BreakRequest(BaseModel):
    fault: str


class RunRequest(BaseModel):
    run_id: str


def create_app(desk: Desk | None = None) -> FastAPI:
    desk = desk or Desk(Path(os.getenv("NIGHTSHIFT_RUNTIME", ROOT / ".runtime")) / "sandbox", create_model())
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
            {"id": f.id, "label": f.label, "visitor_sees": f.visitor_sees} for f in FAULTS.values() if f.level in ("easy", "hard", "scale", "real")]}

    @app.post("/api/break")
    async def break_site(body: BreakRequest) -> dict:
        desk.break_site(body.fault)
        return desk.state()

    @app.post("/api/reset")
    async def reset() -> dict:
        desk.reset()
        return desk.state()

    @app.post("/api/investigate")
    async def investigate() -> StreamingResponse:
        if desk.busy:
            raise DeskError("艾莉正在調查，請等她完成。")

        async def lines():
            # Close the run at once if the browser disconnects, so the desk is not left busy.
            async with aclosing(desk.investigate()) as events:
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
    async def sandbox_page(path: str) -> Response:
        res = desk.sandbox.respond("/" + path)
        return Response(res.body, status_code=res.status, media_type=res.media_type,
                        headers={"Cache-Control": res.cache_control})

    for route, name in WEB.items():
        app.get(route)(lambda name=name: FileResponse(ROOT / "web" / name, headers={"Cache-Control": "no-cache"}))
    return app
