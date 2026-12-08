"""向量模型的存储标识与维度。"""

from hashlib import sha256

from docqa.infrastructure.settings import get_settings

MODEL_KEY = "bge-small-zh-v1.5:75c43b0:int8:cls:context-windows-v2"
MAAS_MODEL_PREFIX = "modelarts-maas:"
MAAS_DIMENSIONS = 1024


def active_model_key() -> str:
    embedding = get_settings().embedding
    if embedding.provider == "local":
        return MODEL_KEY
    remote = embedding.maas
    deployment = sha256(remote.endpoint.encode()).hexdigest()[:16]
    return f"{MAAS_MODEL_PREFIX}{remote.model}:dense:{MAAS_DIMENSIONS}:{deployment}"


def is_maas_model(model_key: str) -> bool:
    return model_key.startswith(MAAS_MODEL_PREFIX)
