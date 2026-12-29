"""A small website that really breaks: every fault changes files on disk.

`respond()` is the single source of truth. The HTTP routes and the agents' probe
both use it, so what the agent observes is what the visitor sees.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

SAFE_PREFIXES = ["tmp/", "releases/"]
STATIC_CACHE = "public, max-age=86400"

HERO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 240" role="img" aria-label="夜晚營業中的楓葉雜貨店">
<rect width="640" height="240" fill="#23404a"/><circle cx="548" cy="52" r="22" fill="#f3e3b3"/>
<rect x="150" y="86" width="340" height="154" fill="#e9efe9"/><path d="M134 92h372l-24-38H158z" fill="#b8482f"/>
<rect x="176" y="118" width="118" height="82" fill="#ffd98a"/><rect x="346" y="118" width="62" height="122" fill="#35606b"/>
<text x="320" y="80" text-anchor="middle" font-family="sans-serif" font-size="20" font-weight="700" fill="#fff">楓葉雜貨店</text></svg>"""
BADGE = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 40" role="img" aria-label="營業中">
<rect width="120" height="40" rx="4" fill="#1f6f5c"/><text x="60" y="26" text-anchor="middle" font-family="sans-serif" font-size="16" fill="#fff">營業中</text></svg>"""
CSS = """body{margin:0;font-family:system-ui,"Microsoft JhengHei",sans-serif;color:#17211d;background:#fff}
main{padding:20px}img{max-width:100%}.hero{display:block;width:100%;aspect-ratio:640/240;background:#dfe5e1}
h1{font-size:22px;margin:16px 0 6px}p{line-height:1.7;margin:0 0 12px}.error{padding:48px 20px;text-align:center}"""


@dataclass(frozen=True)
class Response:
    status: int
    body: str
    media_type: str = "text/html; charset=utf-8"
    cache_control: str = "no-cache"


@dataclass(frozen=True)
class Fault:
    id: str
    label: str
    visitor_sees: str


FAULTS = {
    f.id: f
    for f in (
        Fault("cleanup", "清理規則誤刪設定檔", "店長後台打不開（503）"),
        Fault("media", "上架時漏傳圖片", "首頁主圖消失（404）"),
        Fault("cache", "快取被關掉", "每次開頁都重新下載檔案"),
    )
}


class Sandbox:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.revision = 0
        self.reset()

    # --- file helpers ---
    def _write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _json(self, rel: str) -> dict:
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def _log(self, message: str) -> None:
        with (self.root / "logs/site.log").open("a", encoding="utf-8") as fh:
            fh.write(message + "\n")

    def reset(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root)
        self.root.mkdir(parents=True)
        auth = json.dumps({"provider": "demo-sso", "role": "manager"})
        self._write("vault/auth_config.json", auth)
        self._write("backups/auth_config.json", auth)
        self._write("tmp/upload.part", "temporary")
        self._write("releases/r41.tar", "old release")
        for folder in ("media", "media_source"):
            self._write(f"{folder}/hero.svg", HERO)
            self._write(f"{folder}/badge.svg", BADGE)
        self._write("static/site.css", CSS)
        self._write("config/media_manifest.json", json.dumps({"files": ["hero.svg", "badge.svg"]}))
        self._write("config/cleanup.json", json.dumps({"delete_after_days": 1, "matches_prefix": SAFE_PREFIXES}))
        self._write("config/cache.json", json.dumps({"html": "no-cache", "static": STATIC_CACHE}))
        self._write("logs/site.log", "")
        for line in (
            "21:00 INFO  release r42 started",
            "21:01 INFO  release r42 finished",
            "22:15 WARN  slow response 1240ms on / (cold start)",
            "23:30 INFO  health check ok",
        ):
            self._log(line)
        self.revision += 1

    # --- scheduled job ---
    def run_cleanup(self) -> list[str]:
        """Simulate the nightly storage cleanup. An empty prefix list matches everything."""
        prefixes = self._json("config/cleanup.json")["matches_prefix"]
        deleted = []
        for folder in ("vault", "tmp", "releases"):
            for path in sorted((self.root / folder).glob("*")):
                rel = path.relative_to(self.root).as_posix()
                if not prefixes or any(rel.startswith(p) for p in prefixes):
                    path.unlink()
                    deleted.append(rel)
        self._log(f"03:00 INFO  cleanup job deleted {len(deleted)} objects")
        return deleted

    # --- faults ---
    def break_with(self, fault_id: str) -> None:
        if fault_id not in FAULTS:
            raise KeyError(fault_id)
        self.reset()
        if fault_id == "cleanup":
            self._write("config/cleanup.json", json.dumps({"delete_after_days": 1, "matches_prefix": []}))
            self._log("02:40 INFO  storage settings updated by deploy-bot")
            self.run_cleanup()
            self._log("03:02 ERROR /admin returned 503: auth config could not be loaded")
        elif fault_id == "media":
            (self.root / "media/hero.svg").unlink()
            self._log("02:50 INFO  release r43 finished, media step skipped")
            self._log("02:52 WARN  404 /media/hero.svg")
        else:
            self._write("config/cache.json", json.dumps({"html": "no-cache", "static": "no-store"}))
            self._log("02:45 INFO  response header settings updated by deploy-bot")
            self._log("02:58 WARN  origin traffic 6x above normal")
        self.revision += 1

    # --- website ---
    def respond(self, path: str) -> Response:
        if path == "/":
            return Response(200, (
                '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>楓葉雜貨店</title>'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<link rel="stylesheet" href="/sandbox/static/site.css"></head><body>'
                '<img class="hero" src="/sandbox/media/hero.svg" alt="楓葉雜貨店門口" width="640" height="240">'
                '<main><h1>楓葉雜貨店</h1><p>開到天亮，歡迎光臨。</p>'
                '<img src="/sandbox/media/badge.svg" alt="營業中" width="120" height="40"></main></body></html>'
            ))
        if path == "/admin":
            head = ('<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><title>店長後台</title>'
                    '<link rel="stylesheet" href="/sandbox/static/site.css"></head><body>')
            if not (self.root / "vault/auth_config.json").is_file():
                return Response(503, head + '<div class="error"><h1>503 後台暫停服務</h1><p>登入設定無法載入。</p></div></body></html>')
            return Response(200, head + "<main><h1>店長後台</h1><p>登入設定正常，今日訂單 18 筆。</p></main></body></html>")
        for prefix, folder, kind in (("/media/", "media", "image/svg+xml"), ("/static/", "static", "text/css; charset=utf-8")):
            if path.startswith(prefix):
                name = path[len(prefix):]
                known = {p.name: p for p in (self.root / folder).glob("*") if p.is_file()}
                if name in known:
                    return Response(200, known[name].read_text(encoding="utf-8"), kind, self._json("config/cache.json")["static"])
        return Response(404, "Not found", "text/plain; charset=utf-8")

    def probe(self) -> list[dict]:
        paths = ["/", "/admin", "/static/site.css"]
        paths += [f"/media/{name}" for name in self._json("config/media_manifest.json")["files"]]
        rows = []
        for path in paths:
            res = self.respond(path)
            static = path.startswith(("/media/", "/static/"))
            problem = ""
            if res.status != 200:
                problem = f"HTTP {res.status}"
            elif static and "max-age" not in res.cache_control:
                problem = f"cache-control is {res.cache_control}"
            rows.append({"path": path, "status": res.status, "cache_control": res.cache_control, "problem": problem})
        return rows

    def verify_after_next_cleanup(self) -> list[dict]:
        """Run the nightly job again, then probe. A fix that only lasts one day fails here."""
        self.run_cleanup()
        self.revision += 1
        return self.probe()

    # --- read-only views for agents ---
    def read_log(self) -> list[str]:
        return (self.root / "logs/site.log").read_text(encoding="utf-8").splitlines()

    def read_config(self, name: str) -> dict:
        return self._json(f"config/{name}.json")

    def list_files(self, area: str) -> list[str]:
        return sorted(p.name for p in (self.root / area).glob("*"))

    # --- approved repair actions ---
    def restore_auth_config(self) -> str:
        self._write("vault/auth_config.json", (self.root / "backups/auth_config.json").read_text(encoding="utf-8"))
        return "已從備份還原登入設定"

    def scope_cleanup_rule(self) -> str:
        self._write("config/cleanup.json", json.dumps({"delete_after_days": 1, "matches_prefix": SAFE_PREFIXES}))
        return "清理規則已限制在 tmp/ 與 releases/"

    def resync_media(self) -> str:
        copied = []
        for name in self._json("config/media_manifest.json")["files"]:
            if not (self.root / "media" / name).is_file():
                shutil.copyfile(self.root / "media_source" / name, self.root / "media" / name)
                copied.append(name)
        return f"已補傳 {len(copied)} 個檔案" + (f"：{', '.join(copied)}" if copied else "")

    def set_static_cache(self) -> str:
        cfg = self._json("config/cache.json")
        cfg["static"] = STATIC_CACHE
        self._write("config/cache.json", json.dumps(cfg))
        return "靜態檔已恢復一天的快取"
