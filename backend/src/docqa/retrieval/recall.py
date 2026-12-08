"""按检索模式召回候选，通过片段编号融合两路排名。"""

from collections.abc import Callable, Mapping, Sequence
from typing import Literal

from docqa.infrastructure.settings import get_settings
from docqa.retrieval.fusion import fuse
from docqa.retrieval.keywords import KeywordQuery, alternative_queries
from docqa.retrieval.policy import candidate_limit

RecallMode = Literal["keyword", "vector", "hybrid"]
CandidateSource = Callable[[int], Sequence[Mapping]]


def recall_keywords(query: KeywordQuery, limit: int, search: Callable[[KeywordQuery, int], Sequence[Mapping]]):
    rows = list(search(query, limit))
    if len(rows) >= limit:
        return rows
    # 每个片段在关键词通道只贡献一次名次，多个变体取最高分。
    seen = {row["chunk_id"] for row in rows}
    extra = {}
    for alternative in alternative_queries(query):
        for row in search(alternative, limit):
            key = row["chunk_id"]
            if key not in seen and (key not in extra or row["score"] > extra[key]["score"]):
                extra[key] = row
    floor = float(rows[-1]["score"]) if rows else None
    ordered = sorted(extra.values(), key=lambda row: (-row["score"], row["rank"], row["chunk_id"]))
    for row in ordered[:limit - len(rows)]:
        score = float(row["score"])
        # 保留补查结果的分数顺序，并使其低于最后一个原词命中。
        if floor is not None:
            score = floor * score / (1 + score)
        rows.append({**row, "rank": len(rows) + 1, "score": score})
    return rows


def recall(mode: RecallMode, limit: int, *, keyword: CandidateSource, vector: CandidateSource,
           hydrate: Callable[[Sequence[Mapping]], list[dict]]) -> list[dict]:
    if mode == "hybrid":
        max_candidates = get_settings().retrieval.max_candidates
        budget = candidate_limit(limit)
        lexical, semantic = keyword(budget), vector(budget)
        hits = _distinct_evidence(fuse(lexical, semantic, 2 * budget), limit, hydrate)
        if len(hits) < limit and budget < max_candidates and max(len(lexical), len(semantic)) == budget:
            # 重复段落可能占满首轮窗口，只扩大已取满的通道，再融合一次。
            if len(lexical) == budget:
                lexical = keyword(max_candidates)
            if len(semantic) == budget:
                semantic = vector(max_candidates)
            hits = _distinct_evidence(fuse(lexical, semantic, 2 * max_candidates), limit, hydrate)
        return hits

    source = {"keyword": keyword, "vector": vector}[mode]
    candidates = [{**row, f"{mode}_rank": row["rank"], f"{mode}_score": row["score"]} for row in source(limit)]
    return hydrate(candidates)


def _distinct_evidence(candidates, limit, hydrate):
    hits = []
    seen = set()
    # 常见情况只读取前 limit 条正文，遇到重复证据再读取同一批融合候选的余项。
    for batch in (candidates[:limit], candidates[limit:]):
        if not batch:
            break
        for hit in hydrate(batch):
            headings = tuple((item["kind"], item["text"]) for item in hit["context"])
            key = (hit["document_id"], hit["kind"], headings, hit["text"])
            if key in seen:
                continue
            seen.add(key)
            hits.append({**hit, "rank": len(hits) + 1})
            if len(hits) == limit:
                return hits
    return hits
