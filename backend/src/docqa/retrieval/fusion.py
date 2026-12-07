"""按片段编号融合名次，每种模式都保留原始名次和分数。"""


def fuse(keyword, semantic, limit: int):
    hits = {}
    for channel, results in (("keyword", keyword), ("vector", semantic)):
        for row in results:
            key = row["chunk_id"]
            hit = hits.setdefault(key, {"chunk_id": key, "score": 0.0})
            hit[channel + "_rank"] = row["rank"]
            hit[channel + "_score"] = row["score"]
            hit["score"] += 1 / (60 + row["rank"])
    ordered = sorted(hits.values(), key=lambda h: (-h["score"], h.get("keyword_rank", 1_000),
                                                   h.get("vector_rank", 1_000), h["chunk_id"]))
    return [dict(hit, rank=i) for i, hit in enumerate(ordered[:limit], 1)]
