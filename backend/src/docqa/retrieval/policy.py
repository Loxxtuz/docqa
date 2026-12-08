"""候选预算和本地评测使用的余弦门槛。"""

from dataclasses import dataclass
import re

from docqa.infrastructure.settings import get_settings


@dataclass(frozen=True)
class RecallPolicy:
    similarity: float
    strategy: str

    @classmethod
    def from_env(cls):
        retrieval = get_settings().retrieval
        return cls(retrieval.vector_min_similarity, retrieval.vector_strategy)


def candidate_limit(limit: int) -> int:
    retrieval = get_settings().retrieval
    return min(retrieval.max_candidates, max(retrieval.min_candidates, retrieval.candidate_multiplier * limit))


def semantic_query(text: str) -> str:
    # 保留原问句，仅在明确询问计量单位时补充该单位的名称。
    for pattern, unit in ((r"(?:几|多少)(?:个)?(?:天|日)", "天数"),
                          (r"(?:几|多少)(?:个)?(?:小时|课时|学时)", "学时"),
                          (r"(?:几|多少)(?:个)?学分", "学分")):
        if re.search(pattern, text):
            return f"{text} 所问信息：{unit}"
    return text
