from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import psycopg

from docqa.api.auth import load_users
from docqa.api.documents import router as documents_router
from docqa.api.health import router as health_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.users = load_users()
    yield


app = FastAPI(title="校园私有文档问答平台", lifespan=lifespan)
app.include_router(health_router)
app.include_router(documents_router)


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request: Request, exc: psycopg.OperationalError):
    return JSONResponse(status_code=503, content={"detail": "数据库暂不可用"})
