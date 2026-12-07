import asyncio
import sys
from threading import Event
from unittest.mock import patch
from uuid import UUID

import psycopg

from api_case import A, B, APITestCase, ROOT
from docqa.dao.search import SearchDAO
from docqa.documents.parsers.pdf import extract_pages
from docqa.workers.documents import run_one


class ProcessingJobTests(APITestCase):
    async def test_upload_returns_before_ocr_and_citations_survive_pdf_rebuild(self):
        content = (ROOT / "tests/fixtures/image-only.pdf").read_bytes()
        started, release = Event(), Event()

        def parse(content):
            started.set()
            if not release.wait(10):
                raise RuntimeError("等待查询超时")
            return extract_pages(content)

        with patch("docqa.services.documents.extract_pages", side_effect=parse):
            headers = {**A, "Idempotency-Key": "scan"}
            response = await self.client.post(self.files, headers=headers, files={"file": ("扫描.pdf", content)})
            doc = response.raise_for_status().json()
            path, job_id = response.headers["location"], doc["job_id"]
            self.assertFalse(started.is_set())
            self.assertEqual(doc["revision"], 0)
            self.assertEqual((await self.client.get(f"/jobs/{job_id}", headers=A)).json()["status"], "queued")
            worker = asyncio.create_task(asyncio.to_thread(run_one))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 10))
                self.assertFalse(await asyncio.to_thread(run_one, UUID(job_id)))
                duplicate = await self.client.post(self.files, headers=headers, files={"file": ("扫描.pdf", content)})
                self.assertEqual(duplicate.json()["job_id"], job_id)
                progress = (await self.client.get(f"/jobs/{job_id}", headers=A)).json()
                self.assertEqual((progress["stage"], progress["status"]), ("parsing", "running"))
            finally:
                release.set()
                self.assertTrue(await worker)
        search = f"/knowledge-bases/{self.base}/search"
        hit, = (await self.client.post(search, headers=A, json={"query": "scanned notes"})).json()
        old_page = (await self.client.get(path + "/pages", headers=A)).json()
        job = (await self.client.post(path + "/reindex", headers=A)).json()
        new = await self.finish_job(job["id"])
        self.assertEqual((new["revision"], new["status"]), (2, "succeeded"))
        for mode in ("keyword", "vector", "hybrid"):
            body = {"query": "scanned notes", "mode": mode, "document_ids": [doc["id"]]}
            found, = (await self.client.post(search, headers=A, json=body)).raise_for_status().json()
            self.assertEqual(found["revision"], 2)
            self.assertNotEqual(found["chunk_id"], hit["chunk_id"])
        citation = hit["citation_url"]
        saved = (await self.client.get(citation, headers=A)).raise_for_status().json()
        self.assertEqual((saved["text"], saved["sources"], saved["revision"]), (hit["text"], hit["sources"], 1))
        self.assertEqual((await self.client.get(path + "/pages?revision=1", headers=A)).json(), old_page)
        for url in (citation, path + "/pages?revision=1", path + "/jobs", f"/jobs/{job_id}"):
            self.assertEqual((await self.client.get(url, headers=B)).status_code, 404)
            self.assertEqual((await self.client.get(url)).status_code, 401)
        self.assertEqual((await self.client.post(f"/jobs/{job_id}/retry", headers=B)).status_code, 404)
        await self.client.delete(path, headers=A)
        for url in (citation, f"/jobs/{job_id}"):
            self.assertEqual((await self.client.get(url, headers=A)).status_code, 404)

    async def test_recover_interrupted_job_and_resolve_old_txt_encoding(self):
        text = "課程".encode("big5")
        response = await self.client.post(self.files, headers=A, files={"file": ("通知.txt", text)})
        job_id = response.json()["job_id"]
        with psycopg.connect() as db:
            db.execute("UPDATE processing_jobs SET status='running', attempts=1 WHERE id=%s", (job_id,))
        self.assertTrue(await asyncio.to_thread(run_one))
        job = (await self.client.get(f"/jobs/{job_id}", headers=A)).json()
        self.assertEqual((job["attempts"], job["status"]), (2, "succeeded"))
        path = response.headers["location"]
        old = (await self.client.get(path + "/chunks", headers=A)).json()[0]
        repaired = await self.parse(path, encoding="big5")
        self.assertEqual((repaired["status"], repaired["revision"]), ("succeeded", 2))
        preview = (await self.client.get(path + "/text?revision=1", headers=A)).json()
        self.assertEqual(preview["lines"][0]["text"], old["text"])
        self.assertNotEqual(preview["lines"][0]["text"], "課程")
        self.assertEqual((await self.client.get(path + "/text", headers=A)).json()["lines"][0]["text"], "課程")
        self.assertEqual((await self.client.get(path + "/citations/" + old["id"], headers=A)).json(), old)

    async def test_publication_between_ranking_and_reading_source(self):
        uploaded = await self.upload("课程.txt", "到教务处提交申请。".encode())
        path = uploaded.headers["location"]
        accepted = (await self.client.post(path + "/reindex", headers=A)).json()
        hydrate = SearchDAO.hydrate

        def publish_then_read(dao, scope, candidates):
            self.assertTrue(run_one(UUID(accepted["id"])))
            return hydrate(dao, scope, candidates)

        with patch.object(SearchDAO, "hydrate", publish_then_read):
            hits = await self.client.post(f"/knowledge-bases/{self.base}/search", headers=A, json={"query": "教务处"})
        self.assertEqual([hit["revision"] for hit in hits.raise_for_status().json()], [1])
        self.assertEqual((await self.metadata(uploaded))["revision"], 2)

    async def test_restart_worker_process_with_an_interrupted_job(self):
        response = await self.client.post(self.files, headers=A, files={"file": ("实验.txt", b"lab notes")})
        doc = response.raise_for_status().json()
        url = "/jobs/" + doc["job_id"]

        async def start_worker():
            return await asyncio.create_subprocess_exec(sys.executable, "-m", "docqa.workers.documents", cwd=ROOT)

        async def wait_status(expected):
            async with asyncio.timeout(15):
                while True:
                    job = (await self.client.get(url, headers=A)).raise_for_status().json()
                    if job["status"] == expected:
                        return job
                    await asyncio.sleep(0.05)

        # 行锁让第一个进程在领取后暂停，以便确定中断时任务的状态。
        with psycopg.connect() as db:
            db.execute("SELECT id FROM documents WHERE id=%s FOR UPDATE", (doc["id"],))
            first = await start_worker()
            try:
                await wait_status("running")
            finally:
                first.terminate()
                await first.wait()

        second = await start_worker()
        try:
            job = await wait_status("succeeded")
            self.assertEqual((job["attempts"], job["revision"]), (2, 1))
            chunks = (await self.client.get(response.headers["location"] + "/chunks", headers=A)).json()
            self.assertEqual([c["text"] for c in chunks], ["lab notes"])
        finally:
            second.terminate()
            await second.wait()
