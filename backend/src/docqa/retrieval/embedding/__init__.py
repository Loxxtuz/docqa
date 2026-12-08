"""向量模型配置、本地 ONNX 编码器与 ModelArts MaaS 编码器子包。"""

from docqa.retrieval.embedding.config import MAAS_DIMENSIONS, MAAS_MODEL_KEY, MODEL_KEY
from docqa.retrieval.embedding.local import (
    BATCH_SIZE,
    QUERY_PREFIX,
    EmbeddingUnavailable,
    LocalEncoder,
    active_model_key,
    local_encoder,
)
from docqa.retrieval.embedding.maas import ENDPOINT, MaaSEncoder, parse_vectors
from docqa.retrieval.embedding.model_files import FILES, REVISION, matches, model_directory

__all__ = [
    "BATCH_SIZE",
    "ENDPOINT",
    "FILES",
    "MAAS_DIMENSIONS",
    "MAAS_MODEL_KEY",
    "MODEL_KEY",
    "QUERY_PREFIX",
    "REVISION",
    "EmbeddingUnavailable",
    "LocalEncoder",
    "MaaSEncoder",
    "active_model_key",
    "local_encoder",
    "matches",
    "model_directory",
    "parse_vectors",
]
