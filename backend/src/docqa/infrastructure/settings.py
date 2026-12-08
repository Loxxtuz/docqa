"""加载 API、后台工作进程和本地脚本共用的设置。"""

from functools import lru_cache
import os
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_CONFIG_FILE = PROJECT_ROOT / "backend" / "config" / "config.yaml"
ENV_OVERRIDES = {
    "DOCQA_TOKEN_FILE": ("auth", "token_file"),
    "DOCQA_EMBEDDING_PROVIDER": ("embedding", "provider"),
    "DOCQA_EMBEDDING_BATCH_SIZE": ("embedding", "batch_size"),
    "DOCQA_EMBEDDING_DIR": ("embedding", "local_model_dir"),
    "DOCQA_MAAS_ENDPOINT": ("embedding", "maas", "endpoint"),
    "DOCQA_VECTOR_STRATEGY": ("retrieval", "vector_strategy"),
    "DOCQA_VECTOR_MIN_SIMILARITY": ("retrieval", "vector_min_similarity"),
    "DOCQA_CHAT_MODEL": ("chat", "model"),
    "DOCQA_WORKER_BUILD_VECTORS_ON_UPLOAD": ("worker", "build_vectors_on_upload"),
}


class SettingsSection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True, allow_inf_nan=False)


class AuthSettings(SettingsSection):
    token_file: Path


class EndpointSettings(SettingsSection):
    endpoint: str
    model: str = Field(min_length=1)
    connect_timeout_seconds: float = Field(gt=0)
    read_timeout_seconds: float = Field(gt=0)

    @classmethod
    def validate_endpoint(cls, value: str, schemes: tuple[str, ...]) -> str:
        url = urlsplit(value)
        if url.scheme not in schemes or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("请使用完整服务地址，凭据使用环境变量")
        return value

    @property
    def timeout(self) -> tuple[float, float]:
        return self.connect_timeout_seconds, self.read_timeout_seconds


class MaaSSettings(EndpointSettings):
    @field_validator("endpoint")
    @classmethod
    def https_endpoint(cls, value: str) -> str:
        return cls.validate_endpoint(value, ("https",))


class EmbeddingSettings(SettingsSection):
    provider: Literal["local", "maas"]
    batch_size: int = Field(ge=1)
    local_model_dir: Path
    maas: MaaSSettings


class RetrievalSettings(SettingsSection):
    vector_strategy: Literal["exact", "auto", "hnsw"]
    vector_min_similarity: float = Field(ge=-1, le=1)
    auto_hnsw_min_chunks: int = Field(ge=1)
    min_candidates: int = Field(ge=1)
    max_candidates: int = Field(ge=50)
    candidate_multiplier: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_budget(self):
        if self.min_candidates > self.max_candidates:
            raise ValueError("min_candidates 不能大于 max_candidates")
        return self


class ChatSettings(EndpointSettings):
    context_tokens: int = Field(ge=1024)

    @field_validator("endpoint")
    @classmethod
    def http_endpoint(cls, value: str) -> str:
        return cls.validate_endpoint(value, ("http", "https"))


class WorkerSettings(SettingsSection):
    poll_interval_seconds: float = Field(gt=0)
    build_vectors_on_upload: bool = True


class Settings(SettingsSection):
    auth: AuthSettings
    embedding: EmbeddingSettings
    retrieval: RetrievalSettings
    chat: ChatSettings
    worker: WorkerSettings


def get_settings() -> Settings:
    path = Path(os.environ.get("DOCQA_CONFIG_FILE", DEFAULT_CONFIG_FILE))
    values = tuple((name, os.environ[name]) for name in ENV_OVERRIDES if name in os.environ)
    return _load_settings(path.resolve(), values)


@lru_cache(maxsize=8)
def _load_settings(path: Path, overrides: tuple[tuple[str, str], ...]) -> Settings:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        validated = Settings.model_validate(raw).model_dump()
        for name, value in overrides:
            *sections, field = ENV_OVERRIDES[name]
            target = validated
            for section in sections:
                target = target[section]
            target[field] = value.strip().lower() if name == "DOCQA_EMBEDDING_PROVIDER" else value
        return Settings.model_validate(validated)
    except ValidationError as exc:
        fields = [".".join(map(str, item["loc"])) or "配置根节点" for item in exc.errors(include_input=False)]
        raise RuntimeError(f"配置无效 {path}，请检查 {', '.join(fields)}") from None
    except (OSError, UnicodeError, yaml.YAMLError):
        raise RuntimeError(f"无法读取 YAML 配置 {path}") from None
