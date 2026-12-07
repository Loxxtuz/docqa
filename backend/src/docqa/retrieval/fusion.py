"""按片段编号进行倒数排名融合，保留两路各自的名次。"""


def fuse(keyword, semantic, limit: int):
    hits = {}
    for field, results in (("keyword_rank", keyword), ("vector_rank", semantic)):
        for row in results:
            key = row["chunk_id"]
            hit = hits.setdefault(key, {**row, "score": 0.0})
            hit[field] = row["rank"]
            hit["score"] += 1 / (60 + row["rank"])
    ordered = sorted(hits.values(), key=lambda hit: (-hit["score"], hit["document_id"], hit["chunk_number"]))
    return [dict(hit, rank=i) for i, hit in enumerate(ordered[:limit], 1)]
