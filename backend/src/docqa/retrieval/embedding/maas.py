"""通过 ModelArts MaaS 的文本向量接口调用 BGE-M3。"""

import os

import numpy as np
import requests

from docqa.infrastructure.settings import get_settings
from docqa.retrieval.embedding.config import MAAS_DIMENSIONS
from docqa.retrieval.embedding.local import EmbeddingUnavailable


class MaaSEncoder:
    def encode(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.empty((0, MAAS_DIMENSIONS), dtype=np.float32)
        key = os.getenv("DOCQA_MAAS_API_KEY", "").strip()
        if not key:
            raise EmbeddingUnavailable("MaaS 向量服务需要配置 DOCQA_MAAS_API_KEY")
        remote = get_settings().embedding.maas
        try:
            response = requests.post(
                remote.endpoint, timeout=remote.timeout, allow_redirects=False,
                headers={"Authorization": f"Bearer {key}"},
                json={"model": remote.model, "input": texts, "encoding_format": "float"},
            )
        except requests.RequestException:
            raise EmbeddingUnavailable("MaaS 向量服务连接失败或响应超时") from None
        if not 200 <= response.status_code < 300:
            raise EmbeddingUnavailable(f"MaaS 向量服务返回 HTTP {response.status_code}")
        return parse_vectors(response, len(texts))


def parse_vectors(response: requests.Response, count: int) -> np.ndarray:
    try:
        items = response.json()["data"]
        indexes = [item["index"] for item in items]
        if sorted(indexes) != list(range(count)) or any(type(index) is not int for index in indexes):
            raise ValueError
        vectors = np.asarray([item["embedding"] for item in sorted(items, key=lambda row: row["index"])],
                             dtype=np.float32)
    except (ValueError, KeyError, TypeError, OverflowError):
        raise EmbeddingUnavailable("MaaS 返回的向量数据格式无效") from None
    if vectors.shape != (count, MAAS_DIMENSIONS) or not np.isfinite(vectors).all() or not np.all(np.any(vectors, axis=1)):
        raise EmbeddingUnavailable("MaaS 返回的向量维度或数值无效")
    return vectors
