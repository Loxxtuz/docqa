"""按检索模式召回候选，通过片段编号融合两路排名。"""

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from docqa.retrieval.fusion import fuse
from docqa.retrieval.policy import candidate_limit

RecallMode = Literal["keyword", "vector", "hybrid"]
CandidateSource = Callable[[int], Sequence[Mapping]]


def recall(mode: RecallMode, limit: int, *, keyword: CandidateSource, vector: CandidateSource) -> list[dict]:
    if mode == "hybrid":
        budget = candidate_limit(limit)
        return fuse(keyword(budget), vector(budget), limit)

    source = {"keyword": keyword, "vector": vector}[mode]
    return [{**row, f"{mode}_rank": row["rank"], f"{mode}_score": row["score"]} for row in source(limit)]
