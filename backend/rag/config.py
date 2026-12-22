"""Central configuration loaded from environment variables / .env.

Every tunable value lives here so nothing (keys, URLs, sizes) is hardcoded
elsewhere. Secrets are only ever read from the environment.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

CsvList = Annotated[list[str], NoDecode]

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_DIR / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- storage -------------------------------------------------------
    data_dir: Path = Field(default=PROJECT_DIR / "data")

    # ---- crawling ------------------------------------------------------
    crawl_start_urls: CsvList = ["https://aaaenggcoll.ac.in/"]
    crawl_allowed_domains: CsvList = ["aaaenggcoll.ac.in", "www.aaaenggcoll.ac.in"]
    crawl_max_pages: int = 5000
    crawl_use_sitemaps: bool = True  # seed from robots.txt / wp-sitemap.xml sitemaps
    crawl_max_depth: int = 4
    crawl_delay_seconds: float = 1.0
    crawl_concurrency: int = 2
    crawl_timeout_seconds: int = 30
    crawl_user_agent: str = "AAACET-RAG-Bot/1.0 (+educational chatbot indexer)"
    crawl_obey_robots: bool = True
    crawl_include_pdfs: bool = True
    crawl_max_pdf_bytes: int = 60 * 1024 * 1024
    crawl_pdf_max_pages: int = Field(default=500, ge=1)  # pages read of one PDF (a department's syllabus has over 400)
    # Scanned PDFs (photos of paper: signed notices, committee lists) are read with OCR_ENGINE, about 2 s a page. What was
    # read is kept, so the next refresh only reads new files; a run out of time continues at the next one.
    pdf_ocr_max_pages: int = Field(default=40, ge=0)  # scanned pages read of one PDF; 0 = skip scanned PDFs
    pdf_ocr_max_minutes: float = Field(default=120, ge=0)

    # ---- chunking ------------------------------------------------------
    # bge-small reads the first 512 tokens of a chunk: what comes after is not found by meaning, only by its words
    chunk_size_tokens: int = 450
    chunk_overlap_tokens: int = 80
    chunk_min_tokens: int = 40
    boilerplate_page_ratio: float = 0.5

    # ---- images --------------------------------------------------------
    image_max_bytes: int = 10 * 1024 * 1024
    image_min_dimension: int = 80
    image_download_timeout: int = 30
    image_max_count: int = 1500
    image_allowed_domains: CsvList = []  # extra image/CDN hosts besides the crawl domains
    image_download_workers: int = 3
    ocr_engine: Literal["rapidocr", "tesseract", "none"] = "rapidocr"
    ocr_min_confidence: float = 0.6
    vision_enabled: bool = False
    vision_model: str = "claude-opus-5-5"
    vision_max_images: int = 300

    # ---- embeddings ----------------------------------------------------
    embedding_provider: Literal["bge-m3", "fastembed", "hashing"] = "bge-m3"
    # bge-small has a third of bge-base's parameters, so it indexes ~3x faster on a laptop CPU;
    # its benchmark retrieval scores are slightly lower. Set FASTEMBED_MODEL=BAAI/bge-base-en-v1.5 to trade back.
    fastembed_model: str = "BAAI/bge-small-en-v1.5"
    fastembed_cache_dir: str = ""
    embedding_model: str = "BAAI/bge-m3"
    embedding_device: str = "cpu"
    embedding_batch_size: int = 16
    hashing_dim: int = 1024

    # ---- vector store --------------------------------------------------
    qdrant_url: str = ""  # empty => embedded local mode at qdrant_path
    qdrant_api_key: str = ""
    qdrant_path: Path | None = None
    qdrant_timeout: int = 120  # seconds per request to a Qdrant server; slow uplinks need long uploads
    qdrant_upsert_batch: int = 16  # points per upload to a Qdrant server (each carries its text)
    qdrant_text_collection: str = "aaacet_text"
    qdrant_image_collection: str = "aaacet_images"

    # ---- retrieval -----------------------------------------------------
    retrieval_top_k: int = 18
    retry_top_k: int = Field(default=40, ge=0)  # the AI finds no answer: search once more, this wide; 0 = off
    semantic_candidates: int = 30
    bm25_candidates: int = 30
    rrf_k: int = 60
    image_top_k: int = 4
    image_min_semantic_score: float = 0.35
    text_min_semantic_score: float = 0.25
    min_query_coverage: float = 0.34  # IDF-weighted share of query terms a lexical-only hit must contain
    kind_weights: dict[str, float] = {"page": 1.0, "section": 1.0, "document": 0.95, "news": 0.85}
    title_boost: float = 0.03  # small tie-breaker when the question's terms appear in the page title/headings
    # Short forms people type -> the names the website uses; appended to the question before
    # searching (patterns are case-insensitive; "(?-i:...)" keeps one case-sensitive, e.g. "IT" vs "it").
    query_expansions: dict[str, str] = {
        r"AI\s*(?:&|and|-)?\s*DS|AIDS": "Artificial Intelligence and Data Science",
        r"CSE\s*\(?\s*CS\s*\)?|CSE\s*-?\s*cyber": "Computer Science and Engineering Cyber Security",
        r"CSE": "Computer Science and Engineering",
        r"ECE": "Electronics and Communication Engineering",
        r"EEE": "Electrical and Electronics Engineering",
        r"MECH|mechanical(?!\s+engineering)": "Mechanical Engineering",
        r"civil(?!\s+engineering)": "Civil Engineering",
        r"(?-i:IT)": "Information Technology",
        r"S\s*&\s*H": "Science and Humanities",
        r"HOD|H\.O\.D": "Head of the Department",
        # Tanglish and chat words, the way students and parents type (no AI model needed to understand them)
        r"evlo|evalo|evvalo|evvalavu|evalavu|ethana|ethanai": "how much",
        r"enna|yenna": "what",
        r"enga|engey|enge|yenga": "where",
        r"iruka|irukka|irukaa|irukkaa|irukudha|irukutha|irukkudha": "available",
        r"venum|vennum|venuma|vendum|venam": "needed",
        r"bro|pls|plz|pl[sz]e|sir|mam|madam|dude|da|machi|macha": "",
        r"wat|wht": "what",
        r"r u|r": "are",
    }
    # Words the website uses for a question's intent, added to the search (pattern -> words).
    query_synonyms: dict[str, str] = {
        r"\b(where|located|location|situated|how to reach)\b": "address",
        r"\b(phone|mobile|call|contact number)\b": "phone",
        r"^(?!.*\b(apply|applying|application|book|booking|reserve)\b).*\bseats?\b": "intake",  # not "apply for a seat"
        # "how to apply online": admission, unless the question is about a job
        r"^(?!.*\b(jobs?|faculty|vacanc\w*|careers?|recruit\w*|posts?|staff)\b).*\b(apply|applying|application)\b":
            "admission online admission apply now",
        # "my cut off is 123.5, am I eligible for AI&DS?": the website's eligibility rules (it lists no department
        # cut-offs, which TNEA counselling sets each year); a cut-off for a scholarship stays a scholarship question
        r"^(?!.*\bscholar).*\b(cut[- ]?off|cutoff|eligib\w*|minimum marks|marks? (needed|required))\b":
            "TNEA B.E./B.Tech. Eligibility admission",
        r"\b(bus|buses|transport)\b": "transport facilities",
        r"\bwi-?fi\b": "Wi-Fi internet",
        r"\bplacement (officer|cell|head)|\btpo\b": "training placement cell",
        # "why should I choose / join this college", "what is special about AAACET": its strengths, as the
        # website's "About AAACET" / "About College" sections state them
        r"\bwhy\b.*\b(choose|join|select|prefer|study|apply)\b|\b(special|unique|advantages?|highlights?|strengths?)\b"
        r"|\b(best|good|top)\s+(engineering\s+)?college\b": "About AAACET college youngest NAAC A grade ISO 21001 accredited",
    }
    # Pages of another intent, ranked lower when the search matches the pattern (search pattern -> page pattern,
    # matched against the page's address, title and headings).
    query_demotions: dict[str, str] = {
        r"\badmission\b": r"career|vacanc|faculty[- ]application|recruit",
    }
    # Department names as the website writes them; type-ahead suggests questions about each.
    departments: CsvList = [
        "Artificial Intelligence and Data Science", "Computer Science and Engineering",
        "Computer Science and Engineering (Cyber Security)", "Electronics and Communication Engineering",
        "Electrical and Electronics Engineering", "Mechanical Engineering", "Civil Engineering",
        "Information Technology", "Science and Humanities", "Electronics Engineering (VLSI Design and Technology)",
    ]
    section_expand_max: int = 10  # the best match's whole section (e.g. all rows of a faculty table), up to this many chunks
    label_rank_weight: float = 3.0  # RRF weight of "Label: value" facts whose label the question names
    title_rank_weight: float = 6.0  # RRF weight of the title/headings field ranking (0 disables it)
    rerank_enabled: bool = False
    rerank_model: str = "BAAI/bge-reranker-v2-m3"

    # ---- LLM -----------------------------------------------------------
    # Which AI writes the answers: gemini (Google Gemini, GEMINI_API_KEY), anthropic (Claude, ANTHROPIC_API_KEY) or
    # extractive (none: always quote the website). Without the chosen one's key the other is used if its key is set;
    # without either, and whenever the AI fails or is slow, answers quote the website.
    llm_provider: Literal["gemini", "anthropic", "extractive"] = "gemini"
    gemini_api_key: str = ""  # from https://aistudio.google.com/apikey, read from .env (or GEMINI_API_KEY / GOOGLE_API_KEY)
    gemini_model: str = "gemini-flash-latest"  # the alias follows Google's current Flash model (free tier)
    # How long Gemini thinks before it answers. Thinking is most of the wait: "low" answers in seconds,
    # "auto" (Google's default) can take 30-40 s. minimal | low | medium | high | auto
    gemini_thinking: Literal["minimal", "low", "medium", "high", "auto"] = "low"
    anthropic_api_key: str = ""  # read from .env; the ANTHROPIC_API_KEY environment variable works too
    # Without an AI model: quote the best sections whole (true) or pick single matching sentences (false)
    extractive_whole_sections: bool = True
    llm_model: str = "claude-opus-5-5"
    llm_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    llm_max_tokens: int = 16000
    # under the browser's 90 s limit (chatTimeoutMs in frontend/js/config.js), so a slow model still ends in an answer quoting the website
    llm_timeout_seconds: float = 45.0
    llm_server_fallbacks: bool = True
    llm_history_turns: int = 6

    # ---- feedback: unanswered questions and thumbs up / down, emailed once a day ---------------------
    feedback_enabled: bool = True  # save unanswered questions and ratings in DATA_DIR/feedback (no personal details)
    report_email_to: CsvList = []  # who gets the daily report (comma separated); empty: no email
    report_hour: int = Field(default=18, ge=0, le=23)  # when, in the server's local time
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587  # 587 STARTTLS, 465 SSL
    smtp_user: str = ""  # the sending account, e.g. a Gmail address
    smtp_password: str = ""  # for Gmail an app password (Google account > Security > App passwords)
    smtp_from: str = ""  # defaults to SMTP_USER

    # Keeping the answers current: crawl the website again every N days (30 = monthly) while the server runs,
    # index what changed, and email REPORT_EMAIL_TO what was updated. 0 = only by hand (python -m rag.cli refresh).
    refresh_every_days: int = Field(default=0, ge=0, le=365)
    refresh_hour: int = Field(default=2, ge=0, le=23)  # at night, in the server's local time
    # A refresh whose crawl finds fewer than this share of last time's pages keeps the old knowledge base
    # (and the admin gets a FAILED email) instead of deleting the rest. 0 turns the check off.
    refresh_min_ratio: float = Field(default=0.7, ge=0, le=1)

    # ---- API -----------------------------------------------------------
    # browsers may call the API from these other sites (the page served by this API needs no entry)
    cors_origins: CsvList = ["http://localhost:5173", "http://127.0.0.1:5173"]
    # the chat page (plain HTML, CSS and JavaScript), served at / ; empty or missing: API only
    frontend_dir: Path | None = PROJECT_DIR / "frontend"
    admin_token: str = ""  # also the admin panel's password (http://<server>/admin.html)
    login_required: bool = True  # the chat asks for a name and mobile number first (saved in DATA_DIR/admin/users.xlsx)
    dashboard_timezone: str = "Asia/Kolkata"  # the admin dashboard's hours and days
    rate_limit_per_minute: int = 30
    max_question_chars: int = 1000
    max_request_bytes: int = 256 * 1024  # a page loaded before history trimming sends whole earlier answers
    log_level: str = "INFO"
    auto_index_on_startup: bool = True  # build the index at API start when only processed chunks exist

    @field_validator(
        "crawl_start_urls", "crawl_allowed_domains", "image_allowed_domains", "cors_origins", "departments",
        "report_email_to", mode="before"
    )
    @classmethod
    def _split_csv(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if value.startswith("["):
                import json

                return json.loads(value)
            return [v.strip() for v in value.split(",") if v.strip()]
        return value

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _provider(cls, value):
        value = str(value or "gemini").strip().lower()
        return {"auto": "gemini", "google": "gemini", "claude": "anthropic", "opus": "anthropic"}.get(value, value)

    @field_validator("data_dir")
    @classmethod
    def _resolve_data_dir(cls, value: Path) -> Path:
        # A relative DATA_DIR (e.g. "./data" from .env) is relative to the project root,
        # not to whichever folder the command happens to run in.
        return value if value.is_absolute() else (PROJECT_DIR / value).resolve()

    @field_validator("chunk_overlap_tokens")
    @classmethod
    def _overlap_smaller_than_chunk(cls, value: int, info) -> int:
        size = info.data.get("chunk_size_tokens", 450)
        if value >= size:
            raise ValueError("chunk_overlap_tokens must be smaller than chunk_size_tokens")
        return value

    # ---- derived paths -------------------------------------------------
    @property
    def raw_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def processed_dir(self) -> Path:
        return self.data_dir / "processed"

    @property
    def images_dir(self) -> Path:
        return self.data_dir / "images"

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def qdrant_local_path(self) -> Path:
        return self.qdrant_path or (self.data_dir / "qdrant")

    @property
    def pages_file(self) -> Path:
        return self.raw_dir / "pages.jsonl"

    @property
    def scans_dir(self) -> Path:
        return self.raw_dir / "pdf"

    @property
    def pdf_ocr_cache_dir(self) -> Path:
        return self.data_dir / "cache" / "pdf_ocr"

    @property
    def documents_file(self) -> Path:
        return self.processed_dir / "documents.jsonl"

    @property
    def chunks_file(self) -> Path:
        return self.processed_dir / "chunks.jsonl"

    @property
    def images_file(self) -> Path:
        return self.processed_dir / "images.jsonl"

    @property
    def image_chunks_file(self) -> Path:
        return self.processed_dir / "image_chunks.jsonl"

    @property
    def status_file(self) -> Path:
        return self.data_dir / "status.json"

    def ensure_dirs(self) -> None:
        for path in (self.raw_dir, self.processed_dir, self.images_dir, self.index_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
