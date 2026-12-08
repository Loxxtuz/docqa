"""向量模型配置、本地 ONNX 编码器与 ModelArts MaaS 编码器子包。"""

from docqa.retrieval.embedding.config import MAAS_DIMENSIONS, MODEL_KEY, active_model_key, is_maas_model
from docqa.retrieval.embedding.local import (
    QUERY_PREFIX,
    EmbeddingUnavailable,
    LocalEncoder,
    local_encoder,
)
from docqa.retrieval.embedding.maas import MaaSEncoder, parse_vectors
from docqa.retrieval.embedding.model_files import FILES, REVISION, matches, model_directory

__all__ = [
    "FILES",
    "MAAS_DIMENSIONS",
    "MODEL_KEY",
    "QUERY_PREFIX",
    "REVISION",
    "EmbeddingUnavailable",
    "LocalEncoder",
    "MaaSEncoder",
    "active_model_key",
    "is_maas_model",
    "local_encoder",
    "matches",
    "model_directory",
    "parse_vectors",
]
