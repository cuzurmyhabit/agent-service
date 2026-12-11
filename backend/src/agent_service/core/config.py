"""Settings loader.

Reads backend/config/app.yaml and rejects any value that
would move the API, model server or database outside loopback (ENV-04).
"""

from __future__ import annotations

import ipaddress
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BACKEND_ROOT = Path(__file__).resolve().parents[3]   # config/, contracts/, migrations/, eval/
PROJECT_ROOT = BACKEND_ROOT.parent                   # .env, .agent-service/ (local state), samples/, frontend/
DEFAULT_CONFIG = BACKEND_ROOT / "config" / "app.yaml"

LOOPBACK_NAMES = {"localhost"}


class ConfigError(ValueError):
    pass


def is_loopback_host(host: str) -> bool:
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _require_loopback_url(url: str, field: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ConfigError(f"{field}: http(s) URL이 필요합니다: {url!r}")
    if not is_loopback_host(parsed.hostname):
        raise ConfigError(f"{field}: loopback 밖의 주소는 허용하지 않습니다: {parsed.hostname}")
    return url


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AppSection(_Strict):
    host: str
    port: int = Field(ge=1, le=65535)
    data_dir: str
    api_prefix: str
    allowed_hosts: list[str]
    allowed_origins: list[str]
    remote_llm_enabled: Literal[False]
    external_tracing_enabled: Literal[False]

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not is_loopback_host(v):
            raise ConfigError(f"app.host는 loopback이어야 합니다: {v}")
        return v

    @field_validator("allowed_hosts")
    @classmethod
    def _hosts(cls, v: list[str]) -> list[str]:
        for h in v:
            if not is_loopback_host(h):
                raise ConfigError(f"allowed_hosts에 loopback 밖 호스트: {h}")
        return v

    @field_validator("allowed_origins")
    @classmethod
    def _origins(cls, v: list[str]) -> list[str]:
        for o in v:
            _require_loopback_url(o, "allowed_origins")
        return v


class ModelSection(_Strict):
    # kapitsa_macos: Kapitsa (Apple-silicon engine, OpenAI-compatible API, DFlash drafter) — config/app.kapitsa.yaml
    runtime: Literal["ollama_native_macos", "kapitsa_macos"]
    base_url: str
    source_tag: str
    local_alias: str
    lock_file: str
    tokenizer_local_path: str
    context_tokens: Literal[4096]
    input_target_tokens: int
    output_max_tokens: int
    reasoning: Literal[False]
    temperature: float
    keep_alive: str
    warm_timeout_seconds: int
    cold_timeout_seconds: int
    max_parallel_requests: Literal[1]
    max_loaded_models: Literal[1]

    @field_validator("base_url")
    @classmethod
    def _url(cls, v: str) -> str:
        return _require_loopback_url(v, "model.base_url")

    @model_validator(mode="after")
    def _budget(self) -> "ModelSection":
        if self.input_target_tokens + self.output_max_tokens > self.context_tokens:
            raise ConfigError("입력 목표 + 생성 상한이 문맥을 넘습니다")
        return self

    @property
    def port(self) -> int:
        return urlparse(self.base_url).port or 80


class EmbeddingSection(_Strict):
    model_id: str
    local_path: str
    device: Literal["cpu"]
    local_files_only: Literal[True]
    dimensions: Literal[384]
    max_input_tokens: int
    chunk_target_tokens: int
    chunk_max_tokens: int
    overlap_tokens: int
    batch_size: int


class DatabaseSection(_Strict):
    engine: Literal["postgresql"]
    image_tag: str
    host: str
    port: int
    name: str
    database_url_env: str
    checkpoint_database_url_env: str
    migration_database_url_env: str
    app_schema: str
    retrieval_schema: str
    checkpoint_schema: str
    api_pool_max_size: int
    worker_pool_max_size: int
    checkpoint_pool_max_size: int
    connect_timeout_seconds: int
    statement_timeout_ms: int
    container_cpus: int
    container_memory_bytes: int
    max_connections: int
    shared_buffers: str
    work_mem: str

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not is_loopback_host(v):
            raise ConfigError(f"database.host는 loopback이어야 합니다: {v}")
        return v


class RetrievalSection(_Strict):
    vector_store: Literal["pgvector"]
    keyword_store: Literal["postgresql_tsvector"]
    text_search_config: str
    vector_dimensions: Literal[384]
    approximate_index_enabled: bool
    keyword_candidates: int
    semantic_candidates: int
    semantic_distance: Literal["cosine"]
    rrf_k: int
    context_documents: int
    max_tracked_files: int
    max_chunks: int
    max_file_bytes: int
    max_source_bytes: int


class ExecutionSection(_Strict):
    active_workers: Literal[1]
    concurrent_test_containers: Literal[1]
    container_cpus: int
    container_memory_bytes: int
    container_pids: int
    container_network: Literal["none"]
    test_timeout_seconds: int
    active_run_timeout_seconds: int
    max_model_calls: int
    max_actions: int
    max_patch_candidates: int
    max_changed_source_files: Literal[1]
    max_changed_lines: int
    max_replacement_utf8_bytes: int
    serialize_heavy_operations: bool


class ComparisonSection(_Strict):
    allowed_intervention: Literal["timezone"]
    timezones: list[str]
    repetitions_per_arm: int
    require_fresh_execution: Literal[True]


class ApprovalSection(_Strict):
    scope: Literal["apply_working_tree"]
    ttl_seconds: int
    require_clean_source: Literal[True]
    require_same_base_commit: Literal[True]
    auto_commit: Literal[False]
    auto_push: Literal[False]


class Settings(_Strict):
    app: AppSection
    model: ModelSection
    embedding: EmbeddingSection
    database: DatabaseSection
    retrieval: RetrievalSection
    execution: ExecutionSection
    comparison: ComparisonSection
    approval: ApprovalSection

    def path(self, rel: str) -> Path:
        p = Path(rel)
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def data_dir(self) -> Path:
        return self.path(self.app.data_dir)

    def env_dsn(self, which: Literal["app", "checkpoint", "migration"]) -> str | None:
        name = {
            "app": self.database.database_url_env,
            "checkpoint": self.database.checkpoint_database_url_env,
            "migration": self.database.migration_database_url_env,
        }[which]
        value = os.environ.get(name)
        if value:
            host = urlparse(value).hostname or ""
            if not is_loopback_host(host):
                raise ConfigError(f"{name}: loopback 밖 DB 주소는 허용하지 않습니다")
        return value


def load_settings(path: Path | None = None, overrides: dict | None = None) -> Settings:
    raw = yaml.safe_load((path or DEFAULT_CONFIG).read_text(encoding="utf-8"))
    if overrides:
        for dotted, value in overrides.items():
            section, key = dotted.split(".", 1)
            raw[section][key] = value
    try:
        return Settings.model_validate(raw)
    except ConfigError:
        raise
    except Exception as exc:  # pydantic wraps ConfigError raised in validators
        raise ConfigError(str(exc)) from exc


def load_dotenv(path: Path | None = None) -> None:
    """Minimal .env reader; never overrides existing environment values."""
    env = path or PROJECT_ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


def config_path() -> Path:
    """config/app.yaml, or AGENT_SERVICE_CONFIG (a file inside config/, e.g. config/app.kapitsa.yaml)."""
    name = os.environ.get("AGENT_SERVICE_CONFIG")
    if not name:
        return DEFAULT_CONFIG
    p = (BACKEND_ROOT / name).resolve() if not Path(name).is_absolute() else Path(name).resolve()
    if p.parent != (BACKEND_ROOT / "config").resolve() or p.suffix != ".yaml":
        raise ConfigError(f"AGENT_SERVICE_CONFIG는 config/ 안의 .yaml이어야 합니다: {name}")
    return p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    load_dotenv()
    return load_settings(config_path())
