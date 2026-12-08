"""候选预算和本地评测使用的余弦门槛。"""

from dataclasses import dataclass
import math
import os
import re


@dataclass(frozen=True)
class RecallPolicy:
    similarity: float
    strategy: str

    @classmethod
    def from_env(cls):
        similarity = float(os.getenv("DOCQA_VECTOR_MIN_SIMILARITY", "0.48"))
        strategy = os.getenv("DOCQA_VECTOR_STRATEGY", "exact")
        if not math.isfinite(similarity) or not -1 <= similarity <= 1:
            raise ValueError("DOCQA_VECTOR_MIN_SIMILARITY 必须在 -1 至 1 之间")
        if strategy not in {"exact", "auto", "hnsw"}:
            raise ValueError("DOCQA_VECTOR_STRATEGY 只支持 exact、auto 或 hnsw")
        return cls(similarity, strategy)


AUTO_HNSW_MIN_CHUNKS = 2048
MAX_CANDIDATES = 100


def candidate_limit(limit: int) -> int:
    return min(MAX_CANDIDATES, max(12, 3 * limit))


def semantic_query(text: str) -> str:
    # 保留原问句，仅在明确询问计量单位时补充该单位的名称。
    for pattern, unit in ((r"(?:几|多少)(?:个)?(?:天|日)", "天数"),
                          (r"(?:几|多少)(?:个)?(?:小时|课时|学时)", "学时"),
                          (r"(?:几|多少)(?:个)?学分", "学分")):
        if re.search(pattern, text):
            return f"{text} 所问信息：{unit}"
    return text
