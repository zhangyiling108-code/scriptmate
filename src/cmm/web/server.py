"""Local web workflow: settings, script input, progress, review with feedback, history, calibration."""
from __future__ import annotations

from contextlib import asynccontextmanager
import csv
import hmac
import io
import json
import logging
from pathlib import Path
import secrets
import socket
import threading
import time
from typing import Any, Dict, List, Literal, Optional
import webbrowser

from pydantic import BaseModel, Field

from cmm import __version__
from cmm.config import Settings, scoring_mode
from cmm.evaluation import evaluate_root
from cmm.feedback import load_feedback, record_feedback
from cmm.mcp_service import ScriptMateService
from cmm.rematch import MAX_HINT_CHARS, RematchError, rematch_segment
from cmm.web import config_store

STATIC_DIR = Path(__file__).resolve().parent / "static"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class StartJob(BaseModel):
    text: str
    aspect: str = "9:16"
    resolution: str = "1080"
    top: int = Field(default=3, ge=3, le=8)
    download: bool = False
    allow_planner_fallback: bool = False
    allow_judge_fallback: bool = False
    allow_search_fallback: bool = False
    allow_generated_fallback: bool = False
    media_type: Literal["auto", "video", "image"] = "auto"


class Rematch(BaseModel):
    hint: str = Field(default="", max_length=MAX_HINT_CHARS)
    media_type: Optional[Literal["auto", "video", "image"]] = None


class Feedback(BaseModel):
    segment_id: int
    candidate_id: str = Field(min_length=1, max_length=500)
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    clear_rating: bool = False
    select: Optional[bool] = None


def _versioned_index() -> str:
    """Append each asset's mtime so browsers fetch fresh JS/CSS after an update."""
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "app.css"):
        version = int((STATIC_DIR / name).stat().st_mtime)
        html = html.replace("/static/" + name + '"', "/static/" + name + "?v=" + str(version) + '"')
    return html


def _load_settings(config_path: Path) -> Settings:
    return Settings.from_file(str(config_path)) if config_path.exists() else Settings()


class WebState:
    def __init__(self, config_path: Path, output_root: Path):
        self.config_path = Path(config_path).expanduser().resolve()
        self.output_root = Path(output_root).expanduser().resolve()
        self.service = ScriptMateService(self._settings_or_default(), self.output_root, self.config_path)
        # Jobs with a re-match in flight: each rewrites that job's manifest.json.
        self.rematching: set = set()

    def _settings_or_default(self) -> Settings:
        try:
            return _load_settings(self.config_path)
        except Exception:
            return Settings()

    def reload(self) -> None:
        self.service.settings = _load_settings(self.config_path)

    def job_folder(self, job_id: str) -> Path:
        return self.service._folder(job_id)


def create_app(config_path: Path, output_root: Path, token: str = ""):
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
    from fastapi.staticfiles import StaticFiles

    # Provider URLs can carry keys in query strings (e.g. Pixabay); keep request logs quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    state = WebState(config_path, output_root)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await state.service.close()

    app = FastAPI(title="ScriptMate", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.web = state

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        if token and request.url.path.startswith("/api/"):
            supplied = request.headers.get("x-scriptmate-token") or request.query_params.get("token") or ""
            if not hmac.compare_digest(supplied, token):
                return JSONResponse({"detail": "需要访问令牌（启动时显示的链接里带有 token）。"}, status_code=401)
        return await call_next(request)

    def fail(error: Exception, status: int = 400):
        raise HTTPException(status_code=status, detail=state.service._safe_error(error) if not isinstance(error, ValueError) else str(error))

    @app.get("/")
    async def index():
        return HTMLResponse(_versioned_index(), headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/api/state")
    async def get_state():
        return {
            "version": __version__,
            "config_path": str(state.config_path),
            "output_root": str(state.output_root),
            "readiness": config_store.readiness(state.config_path),
            "settings": config_store.settings_view(state.config_path),
            "presets": {"models": config_store.MODEL_PRESETS, "embeddings": config_store.EMBEDDING_PRESETS,
                        "sources": config_store.SOURCE_INFO},
            "running_job": next((job_id for job_id, task in state.service.tasks.items() if not task.done()), None),
        }

    @app.put("/api/settings")
    async def save_settings(form: Dict[str, Any]):
        try:
            config_store.apply_form(state.config_path, form)
            state.reload()
        except Exception as exc:
            fail(exc)
        return await get_state()

    @app.post("/api/test/{target}")
    async def test_connection(target: str):
        settings = state.service.settings
        started = time.monotonic()
        try:
            message = await _probe(settings, target)
        except Exception as exc:
            return {"ok": False, "message": state.service._safe_error(exc)}
        return {"ok": True, "message": message, "seconds": round(time.monotonic() - started, 2)}

    @app.post("/api/jobs")
    async def start_job(body: StartJob):
        readiness = config_store.readiness(state.config_path)
        if not readiness.get("ready"):
            raise HTTPException(400, readiness.get("scoring_error") or "请先在设置里填好模型和素材源的 API Key。")
        try:
            record = state.service.start_match(
                body.text, body.aspect, body.top, body.resolution, body.download,
                body.allow_planner_fallback, body.allow_judge_fallback,
                body.allow_search_fallback, body.allow_generated_fallback, body.media_type,
            )
        except Exception as exc:
            fail(exc)
        settings = state.service.settings
        _write_json(Path(record["output_dir"]) / "input.json", {
            "text": body.text, "aspect": body.aspect, "resolution": body.resolution, "top": body.top,
            "media_type": body.media_type, "download": body.download, "created_at": record["created_at"],
            "scoring_mode": _safe_mode(settings), "judge_model": settings.judge_model.model,
            "vision": settings.judge.vision,
            "embedding_model": settings.embedding_model.model if settings.embedding_model else "",
        })
        return record

    @app.get("/api/jobs")
    async def list_jobs():
        jobs: List[dict] = []
        if state.output_root.is_dir():
            for folder in state.output_root.iterdir():
                record = _read_json(folder / "job.json")
                if not record:
                    continue
                if record.get("status") == "running" and record.get("job_id") not in state.service.tasks:
                    record["status"] = "interrupted"
                job_input = _read_json(folder / "input.json") or {}
                feedback = load_feedback(folder) if (folder / "feedback.json").exists() else {"ratings": {}, "selections": {}}
                jobs.append({
                    "job_id": record.get("job_id"), "status": record.get("status"),
                    "created_at": record.get("created_at"), "total_segments": record.get("total_segments"),
                    "snippet": str(job_input.get("text", ""))[:60], "aspect": job_input.get("aspect", ""),
                    "scoring_mode": job_input.get("scoring_mode", ""),
                    "rated": sum(len(items) for items in feedback.get("ratings", {}).values()),
                })
        jobs.sort(key=lambda item: item.get("created_at") or "", reverse=True)
        return {"jobs": jobs[:100]}

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str):
        try:
            record = await state.service.get_result(job_id)
            folder = state.job_folder(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        payload = {"job": record, "input": _read_json(folder / "input.json") or {}}
        if record.get("status") == "completed":
            payload["manifest"] = _read_json(folder / "manifest.json")
            payload["feedback"] = load_feedback(folder)
        return payload

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str):
        try:
            return await state.service.cancel_match(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))

    @app.put("/api/jobs/{job_id}/feedback")
    async def put_feedback(job_id: str, body: Feedback):
        try:
            folder = state.job_folder(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        manifest = _read_json(folder / "manifest.json")
        if not manifest:
            raise HTTPException(409, "任务完成后才能评分。")
        known = {
            candidate["id"]
            for segment in manifest.get("segments", []) if segment.get("id") == body.segment_id
            for candidate in [segment.get("chosen"), *(segment.get("alternatives") or [])] if candidate and candidate.get("id")
        }
        if body.candidate_id not in known:
            raise HTTPException(404, "该段落里没有这个候选。")
        return record_feedback(folder, body.segment_id, body.candidate_id, rating=body.rating,
                               clear_rating=body.clear_rating, select=body.select)

    @app.post("/api/jobs/{job_id}/segments/{segment_id}/rematch")
    async def rematch(job_id: str, segment_id: int, body: Rematch):
        try:
            folder = state.job_folder(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        readiness = config_store.readiness(state.config_path)
        if not readiness.get("ready"):
            raise HTTPException(400, readiness.get("scoring_error") or "请先在设置里填好模型和素材源的 API Key。")
        if job_id in state.rematching:
            raise HTTPException(409, "这个任务正在二次匹配，请等当前这次完成。")
        state.rematching.add(job_id)
        try:
            return await rematch_segment(folder, segment_id, state.service.settings, str(state.service.data_dir),
                                         hint=body.hint, media_type=body.media_type or "")
        except RematchError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            fail(exc)
        finally:
            state.rematching.discard(job_id)

    @app.get("/api/jobs/{job_id}/export/{kind}")
    async def export(job_id: str, kind: str):
        try:
            folder = state.job_folder(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        files = {"manifest": "manifest.json", "summary": "summary.md", "review": "review.html",
                 "attributions": "attributions.md", "overview": "segments_overview.csv"}
        if kind == "selection":
            manifest = _read_json(folder / "manifest.json")
            if not manifest:
                raise HTTPException(409, "任务尚未完成。")
            content = _selection_csv(manifest, load_feedback(folder))
            return Response(content, media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": 'attachment; filename="scriptmate-selection-{0}.csv"'.format(job_id[:8])})
        if kind not in files or not (folder / files[kind]).is_file():
            raise HTTPException(404, "文件不存在。")
        return FileResponse(folder / files[kind], filename=files[kind])

    @app.get("/api/jobs/{job_id}/media")
    async def media(job_id: str, path: str):
        try:
            folder = state.job_folder(job_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        target = Path(path).expanduser().resolve()
        roots = [folder]
        library_root = state.service.settings.library.root
        if library_root:
            roots.append(Path(library_root).expanduser().resolve())
        if not target.is_file() or not any(target.is_relative_to(root) for root in roots):
            raise HTTPException(404, "只能预览任务目录或本地素材库里的文件。")
        return FileResponse(target)

    @app.get("/api/eval")
    async def get_eval():
        return evaluate_root(state.output_root)

    return app


def _safe_mode(settings: Settings) -> str:
    try:
        return scoring_mode(settings)
    except ValueError:
        return ""


async def _probe(settings: Settings, target: str) -> str:
    from cmm.utils.http import build_async_client

    if target in {"planner", "judge"}:
        model = settings.planner_model if target == "planner" else settings.judge_model
        if not model.api_key or not model.base_url:
            raise ValueError("请先填写并保存 API Key。")
        payload = {"model": model.model, "messages": [{"role": "user", "content": "只回复 OK"}], "max_tokens": 5}
        async with build_async_client(timeout=30) as client:
            response = await client.post(model.base_url.rstrip("/") + "/chat/completions",
                                         headers={"Authorization": "Bearer " + model.api_key}, json=payload)
            response.raise_for_status()
            data = response.json()
        return "连接成功：{0}".format(data.get("model") or model.model)
    if target == "embedding":
        from cmm.embeddings import EmbeddingClient

        if settings.embedding_model is None or not settings.embedding_model.configured():
            raise ValueError("请先开启并保存向量模型设置。")
        vectors = await EmbeddingClient(settings.embedding_model).embed(["测试素材评分"])
        return "连接成功：向量维度 {0}".format(len(vectors[0]))
    if target in {"pexels", "pixabay"}:
        key = getattr(settings.sources, target).api_key
        if not key:
            raise ValueError("请先填写并保存 API Key。")
        async with build_async_client(timeout=20) as client:
            if target == "pexels":
                response = await client.get("https://api.pexels.com/v1/search", params={"query": "city", "per_page": 1},
                                            headers={"Authorization": key})
            else:
                response = await client.get("https://pixabay.com/api/", params={"key": key, "q": "city", "per_page": 3})
            response.raise_for_status()
        return "连接成功"
    raise ValueError("未知的测试目标。")


def _selection_csv(manifest: dict, feedback: dict) -> str:
    selections = feedback.get("selections", {})
    ratings = feedback.get("ratings", {})
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["段落", "文案", "最终素材", "人工改选", "素材类型", "直链/文件", "来源页", "作者", "许可", "署名要求",
                     "署名文本", "可直接使用概率", "评审结论", "你的评分"])
    for segment in manifest.get("segments", []):
        key = str(segment.get("id"))
        candidates = {item["id"]: item for item in [segment.get("chosen"), *(segment.get("alternatives") or [])] if item and item.get("id")}
        chosen_id = (selections.get(key) or {}).get("candidate_id") or (segment.get("chosen") or {}).get("id")
        candidate = candidates.get(chosen_id) or {}
        rating = ((ratings.get(key) or {}).get(chosen_id) or {}).get("rating", "")
        p_usable = candidate.get("p_usable")
        writer.writerow([
            segment.get("id"), segment.get("text", ""), candidate.get("id", "（未选）"),
            "是" if key in selections else "", candidate.get("media_type", ""), candidate.get("file") or candidate.get("uri", ""),
            candidate.get("source_page", ""), candidate.get("creator", ""),
            " ".join(str(item) for item in (candidate.get("license_type"), candidate.get("license_version")) if item),
            "需要" if candidate.get("attribution_required") else "", candidate.get("attribution", ""),
            "" if p_usable is None else "{0:.0%}".format(p_usable), candidate.get("fit_statement", ""), rating,
        ])
    return "﻿" + output.getvalue()


def _read_json(path: Path) -> Optional[dict]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _write_json(path: Path, payload: dict) -> None:
    Path(path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _free_port(host: str, start: int) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError("找不到可用端口，请用 --port 指定。")


def serve(config_path: Path, output_root: Path, host: str = "127.0.0.1", port: int = 8790,
          token: str = "", open_browser: bool = True) -> None:
    try:
        import uvicorn
    except ImportError:
        raise SystemExit("网页版需要 fastapi 和 uvicorn：pip install 'copy-material-matcher[web]'") from None
    if host not in LOOPBACK and not token:
        # Anyone who can reach the port could spend the configured API quota.
        token = secrets.token_urlsafe(18)
    port = _free_port(host, port)
    app = create_app(config_path, output_root, token=token)
    shown_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    url = "http://{0}:{1}/".format("[" + shown_host + "]" if ":" in shown_host else shown_host, port)
    if token:
        url += "?token=" + token
    print("ScriptMate 网页版已启动：{0}".format(url))
    print("配置文件：{0}\n输出目录：{1}\n按 Ctrl+C 退出。".format(Path(config_path).resolve(), Path(output_root).resolve()))
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
