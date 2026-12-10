"""FastAPI application.

Endpoints (all under /api):
  POST /chat                 grounded answer + sources + images
  POST /search/text          hybrid text retrieval (debug / integrations)
  POST /search/images        image retrieval
  GET  /sources/{chunk_id}   full text and metadata of one chunk
  GET  /images/{image_id}         image metadata
  GET  /images/{image_id}/file    the downloaded image file
  POST /feedback             👍 / 👎 on an answer (saved without personal details, emailed daily)
  GET  /health               liveness + component status
  GET  /status               crawl / extraction / indexing status
  POST /admin/reindex        start a reindex job      (Bearer ADMIN_TOKEN)
  GET  /admin/jobs/{job_id}  reindex job status       (Bearer ADMIN_TOKEN)

Everything else is the chat page from frontend/ (plain HTML, CSS and JavaScript), so
http://127.0.0.1:8000/ is the whole assistant.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from rag import __version__
from rag.api.security import (
    BodySizeLimitMiddleware,
    GlobalBudget,
    HistorySigner,
    RateLimiter,
    SecurityHeadersMiddleware,
    TrustedProxies,
    content_security_policy,
    inline_script_hashes,
    make_admin_dependency,
    make_budget_dependency,
    make_rate_limit_dependency,
)
from rag.api.services import Services
from rag.config import Settings, get_settings
from rag.feedback import FeedbackLog, daily_reports, email_configured
from rag.images.stage import image_file_path
from rag.index.indexer import manifest_path
from rag.llm.answer import HISTORY_TURN_CHARS, ChatResult, ChatTurn
from rag.llm.client import LLMUnavailable
from rag.models import RetrievedChunk, RetrievedImage
from rag.utils import read_json

log = logging.getLogger("rag.api")


class TranslateRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)  # create_app applies settings.translate_max_chars
    target: Literal["English"] = "English"


class TranslateResponse(BaseModel):
    text: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10_000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)

    @field_validator("message")
    @classmethod
    def _strip(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("message must not be empty")
        return value


class FeedbackRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(default="", max_length=20_000)
    rating: Literal["up", "down"]
    comment: str = Field(default="", max_length=1000)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=10_000)
    top_k: int = Field(default=6, ge=1, le=20)


class ReindexRequest(BaseModel):
    full: bool = False
    recrawl: bool = True


def create_app(settings: Settings | None = None, services: Services | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Qdrant Cloud request is noise

    feedback = (FeedbackLog(settings.data_dir / "feedback", max_bytes=settings.feedback_max_bytes)
                if settings.feedback_enabled else None)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = getattr(app.state, "services", None) is None
        if owned:
            app.state.services = Services(settings, background=True)
        # the daily email of unanswered questions and ratings, when an address and SMTP account are set
        reporter = asyncio.create_task(daily_reports(settings, feedback)) if feedback and email_configured(settings) else None
        yield
        if reporter:
            reporter.cancel()
        if owned:  # injected services belong to the caller
            app.state.services.close()

    app = FastAPI(title="Arivazhai - AAACET admission assistant API", version=__version__, lifespan=lifespan)
    app.state.services = services
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(SecurityHeadersMiddleware, page_csp=page_policy(settings))
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
    )
    proxies = TrustedProxies(settings.trusted_proxies)

    def limited(per_minute: int):
        return Depends(make_rate_limit_dependency(RateLimiter(per_minute), proxies))

    rate_limited = limited(settings.rate_limit_per_minute)
    # cheap reads (type-ahead, sources, images, health): their own, more generous limit
    read_limited = limited(max(120, settings.rate_limit_per_minute * 6)) if settings.rate_limit_per_minute > 0 else limited(0)
    ai_budget_store = GlobalBudget(settings.llm_calls_per_minute_global, settings.llm_calls_per_day_global)
    ai_budget = Depends(make_budget_dependency(ai_budget_store))
    admin_only = Depends(make_admin_dependency(settings.admin_token))
    signer = HistorySigner(settings.history_signing_key, HISTORY_TURN_CHARS)
    admin_limited = limited(10)  # starting a reindex (a full recrawl) is rare

    def svc(request: Request) -> Services:
        return request.app.state.services

    def ready(request: Request) -> Services:
        services = svc(request)
        if services.starting:
            raise HTTPException(status_code=503, headers={"Retry-After": "30"},
                                detail="The assistant is starting up (the first start builds the search index). Try again shortly.")
        if not services.ready:
            raise HTTPException(status_code=503, detail="The assistant is not ready: " + (services.error or "index not loaded"))
        return services

    def check_length(text: str) -> None:
        if len(text) > settings.max_question_chars:
            raise HTTPException(status_code=422, detail=f"Message too long (max {settings.max_question_chars} characters)")

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):  # pragma: no cover - safety net
        log.exception("Unhandled error on %s", request.url.path)
        return JSONResponse({"detail": "Internal server error"}, status_code=500)

    # ------------------------------------------------------------------ chat
    @app.post("/api/chat", response_model=ChatResult, dependencies=[rate_limited, ai_budget])
    async def chat(body: ChatRequest, services: Services = Depends(ready)) -> ChatResult:
        check_length(body.message)
        if not services.corpus.chunks:
            raise HTTPException(status_code=503, detail="The knowledge base is empty. Run the crawl/index pipeline first.")
        # only answers this server gave (signed) count as earlier assistant turns
        history = signer.verified(body.history, settings.max_question_chars)
        result = await services.answers.answer(body.message, history)
        if feedback and result.mode == "no_answer":
            # what people ask that the website does not answer: for the admission office's daily report
            feedback.unanswered(body.message, services.answers.retrieval_query(body.message, history))
        if services.suggester is not None:
            asked = [t.content for t in history if t.role == "user"]
            # "what about its labs?" after a CSE question is a CSE question: offer CSE follow-ups
            topic = services.answers.retrieval_query(body.message, history)
            result.follow_ups = services.suggester.follow_ups(topic, [*asked, body.message])
        result.signature = signer.sign(result.answer)
        return result

    @app.post("/api/translate", response_model=TranslateResponse, dependencies=[rate_limited])
    async def translate(body: TranslateRequest, services: Services = Depends(ready)) -> TranslateResponse:
        """English version of an answer given in another language (needs the AI answer service)."""
        if len(body.text) > settings.translate_max_chars:
            raise HTTPException(status_code=422, detail=f"Text too long (max {settings.translate_max_chars} characters)")
        allowed, retry_after = ai_budget_store.take()
        if not allowed:
            raise HTTPException(status_code=503, detail="The assistant is very busy right now. Please try again later.",
                                headers={"Retry-After": str(retry_after)})
        try:
            return TranslateResponse(text=await services.answers.translate(body.text, body.target))
        except LLMUnavailable as exc:
            raise HTTPException(status_code=503, detail="Translation needs the AI answer service (GEMINI_API_KEY).") from exc

    @app.post("/api/feedback", dependencies=[rate_limited])
    def give_feedback(body: FeedbackRequest):
        """👍 / 👎 on an answer, with an optional comment; saved without personal details."""
        if feedback is None:
            raise HTTPException(status_code=404, detail="Feedback is turned off")
        feedback.rating(body.question, body.answer, body.rating, body.comment)
        return {"ok": True}

    @app.get("/api/suggest", dependencies=[read_limited])
    def suggest(request: Request, q: str = "", limit: int = 6):
        services = svc(request)
        if services.suggester is None or len(q) > 200:
            return {"suggestions": []}
        return {"suggestions": services.suggester.suggest(q, max(1, min(limit, 10)))}

    @app.post("/api/search/text", response_model=list[RetrievedChunk], dependencies=[rate_limited])
    def search_text(body: SearchRequest, services: Services = Depends(ready)):
        check_length(body.query)
        return services.retriever.search_text(body.query, body.top_k).chunks

    @app.post("/api/search/images", response_model=list[RetrievedImage], dependencies=[rate_limited])
    def search_images(body: SearchRequest, services: Services = Depends(ready)):
        check_length(body.query)
        text = services.retriever.search_text(body.query, settings.retrieval_top_k)
        return services.retriever.search_images(body.query, body.top_k, text.chunks)

    # ------------------------------------------------------------------ sources / images
    @app.get("/api/sources/{chunk_id}", dependencies=[read_limited])
    def source(chunk_id: str, services: Services = Depends(ready)):
        chunk = services.corpus.chunks.get(chunk_id)
        if chunk is None:
            raise HTTPException(status_code=404, detail="Source not found")
        return chunk.model_dump()

    @app.get("/api/images/{image_id}", dependencies=[read_limited])
    def image_meta(image_id: str, services: Services = Depends(ready)):
        record = services.corpus.images.get(image_id)
        if record is None or record.status != "ok":
            raise HTTPException(status_code=404, detail="Image not found")
        data = record.model_dump(exclude={"local_path", "sha256", "ahash"})
        data["description_is_ai_generated"] = bool(record.description)
        return data

    @app.get("/api/images/{image_id}/file", dependencies=[read_limited])
    def image_file(image_id: str, services: Services = Depends(ready)):
        record = services.corpus.images.get(image_id)
        if record is None or record.status != "ok":
            raise HTTPException(status_code=404, detail="Image not found")
        path = image_file_path(settings, record.local_path)
        if path is None:
            raise HTTPException(status_code=404, detail="Image file missing")
        return FileResponse(path, media_type=record.mime_type or "application/octet-stream",
                            headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

    # ------------------------------------------------------------------ health / status
    @app.get("/api/health", dependencies=[read_limited])
    def health(request: Request):
        services = svc(request)
        if services.starting or services.indexing:  # the vector index is being built: leave the store alone
            return {"status": "starting" if services.starting else "indexing", "version": __version__,
                    "ready": services.ready, "indexed": False, "error": "", "components": {}, "counts": {},
                    "search": "keyword" if services.indexing else "", "progress": services.index_progress}
        components = {"embedder": getattr(services.embedder, "name", None), "llm": getattr(services.llm, "name", None) or "extractive"}
        try:
            components["qdrant"] = "ok" if services.store is not None else "unavailable"
            counts = {
                "text_points": services.store.count(settings.qdrant_text_collection) if services.store else 0,
                "image_points": services.store.count(settings.qdrant_image_collection) if services.store else 0,
            }
        except Exception:  # the details (hosts, URLs) stay in the server log
            log.exception("Health check: vector store error")
            components["qdrant"] = "error"
            counts = {}
        indexed = bool(services.corpus and services.corpus.chunks)
        state = "ok" if services.ready and indexed else "degraded"
        search = "hybrid" if services.retriever is not None and services.retriever.semantic_enabled else "keyword"
        return {"status": state, "version": __version__, "ready": services.ready, "indexed": indexed,
                "error": public_error(services.error or services.index_error), "components": components, "counts": counts, "search": search}

    @app.get("/api/status", dependencies=[read_limited] if settings.expose_status else [read_limited, admin_only])
    def pipeline_status(request: Request):
        services = svc(request)
        manifest = read_json(manifest_path(settings))
        return {
            "stages": read_json(settings.status_file),
            "index": {k: manifest.get(k) for k in ("embedder", "dim", "indexed_at", "counts")},
            "reindex_running": services.job_running,
        }

    # ------------------------------------------------------------------ admin
    @app.post("/api/admin/reindex", dependencies=[admin_limited, admin_only], status_code=202)
    def reindex(body: ReindexRequest, request: Request):
        try:
            job = svc(request).start_reindex(full=body.full, recrawl=body.recrawl)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return job.__dict__

    @app.get("/api/admin/jobs/{job_id}", dependencies=[read_limited, admin_only])
    def job_status(job_id: str, request: Request):
        job = svc(request).jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job.__dict__

    # ------------------------------------------------------------------ the chat page
    page = settings.frontend_dir
    if page and (page / "index.html").is_file():
        app.mount("/", StaticFiles(directory=page, html=True), name="page")
    return app


# the chat may be embedded on the official website (?embed=1), nowhere else
FRAME_ANCESTORS = "'self' https://aaaenggcoll.ac.in https://www.aaaenggcoll.ac.in"


def page_policy(settings: Settings) -> str:
    """Content-Security-Policy of the chat page: its own scripts only (plus the hashed inline embed check),
    images from this server and the official website, API calls to this server and the configured origins."""
    hashes = inline_script_hashes(settings.frontend_dir / "index.html") if settings.frontend_dir else []
    image_hosts = list(dict.fromkeys([*settings.crawl_allowed_domains, *settings.image_allowed_domains]))
    return content_security_policy(FRAME_ANCESTORS, image_hosts, [], hashes)


def public_error(error: str) -> str:
    """Health errors without internals (hosts, paths, exception text): those stay in the server log."""
    if not error:
        return ""
    log.debug("Health error detail: %s", error)
    return "The search index is not available yet."

app = create_app()
