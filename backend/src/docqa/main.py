from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, TimeoutError as PoolTimeout

from docqa.api.answers import router as answers_router
from docqa.api.auth import load_users
from docqa.api.documents import router as documents_router
from docqa.api.errors import document_error
from docqa.api.health import router as health_router
from docqa.api.indexes import router as indexes_router
from docqa.api.search import router as search_router
from docqa.api.sessions import router as sessions_router
from docqa.documents.errors import DocumentError
from docqa.infrastructure.database import engine
from docqa.retrieval.embedding import EmbeddingUnavailable


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.users = load_users()
    try:
        yield
    finally:
        engine.dispose()


app = FastAPI(title="校园私有文档问答平台", lifespan=lifespan)
app.include_router(health_router)
app.include_router(documents_router)
app.include_router(indexes_router)
app.include_router(search_router)
app.include_router(answers_router)
app.include_router(sessions_router)
app.add_exception_handler(DocumentError, document_error)


@app.exception_handler(OperationalError)
@app.exception_handler(PoolTimeout)
async def database_unavailable(request: Request, exc: Exception):
    return JSONResponse(status_code=503, content={"detail": "数据库暂不可用"})


@app.exception_handler(EmbeddingUnavailable)
async def embedding_unavailable(request: Request, exc: EmbeddingUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(exc)})
