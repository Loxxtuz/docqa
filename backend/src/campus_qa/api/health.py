from fastapi import APIRouter, HTTPException

from campus_qa.infrastructure.database import database_ready

router = APIRouter(prefix="/health", tags=["环境检查"])


@router.get("/live")
def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
def ready() -> dict[str, str]:
    if not database_ready():
        raise HTTPException(status_code=503, detail="请检查数据库连接和 pgvector 环境。")
    return {"status": "ready"}
