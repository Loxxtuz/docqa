"""在临时知识库上传公开 PDF 或自编课程资料，按原文、页码或行号评测召回。"""

import argparse
import asyncio
import json
from uuid import UUID

from docqa.workers.documents import run_one
from pathlib import Path
import sys
from time import perf_counter

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api_case import A, APITestCase, ROOT
from docqa.main import app


def matches_position(source, position, split):
    if split.startswith("markdown"):
        return source["start_line"] <= position <= source["end_line"]
    return source.get("page_number", source.get("start_line")) == position


async def evaluate(split, limit):
    cases = json.loads((Path(__file__).with_name("vector_queries.json")).read_text())
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://eval", headers=A
    ) as client:
        base = (await client.post("/knowledge-bases", json={"name": "检索对照"})).raise_for_status().json()["id"]
        names = {
            "campus": ("recall-handbook.txt", "recall-courses.txt"),
            "markdown": ("materials-guide.md", "optics-guide.md"),
            "markdown-nested": ("markdown-lab-notes.md",),
        }.get(split, ("pdf-layouts.pdf", "lab-manual.pdf", "image-only.pdf"))
        for name in names:
            result = await client.post(f"/knowledge-bases/{base}/documents", files={
                "file": (name, (ROOT / "tests/fixtures" / name).read_bytes())})
            job_id = result.raise_for_status().json()["job_id"]
            await asyncio.to_thread(run_one, UUID(job_id))
            assert (await client.get(f"/jobs/{job_id}")).raise_for_status().json()["status"] == "succeeded"
        start = perf_counter()
        built = (await client.post(f"/knowledge-bases/{base}/vector-index")).raise_for_status().json()
        print("index", built, round((perf_counter() - start) * 1000), "ms")
        for mode in ("keyword", "vector", "hybrid"):
            ranks, negatives = [], []
            for query, filename, position, quote in cases[split]:
                hits = (await client.post(f"/knowledge-bases/{base}/search", json={
                    "mode": mode, "query": query, "limit": limit})).raise_for_status().json()
                rank = next((i for i, h in enumerate(hits, 1) if h["filename"] == filename and quote in h["text"]
                             and any(matches_position(s, position, split) for s in h["sources"])), 0)
                if filename:
                    ranks.append(rank)
                else:
                    negatives.append(not hits)
                print(mode, query, "rank", rank, [(h["chunk_number"], round(h["score"], 3)) for h in hits])
            print("SUMMARY", split, mode, "top1", ranks.count(1), "hit", sum(bool(r) for r in ranks),
                  "/", len(ranks), "empty", sum(negatives), "/", len(negatives),
                  "MRR", round(sum(1/r for r in ranks if r)/len(ranks), 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "holdout", "campus", "markdown", "markdown-nested"], default="dev")
    parser.add_argument("--limit", type=int, choices=range(1, 51), default=3)
    args = parser.parse_args()
    try:
        APITestCase.setUpClass()
        asyncio.run(evaluate(args.split, args.limit))
    finally:
        APITestCase.doClassCleanups()
