from fastapi import FastAPI

from campus_qa.api.health import router as health_router

app = FastAPI(title="校园私有文档问答平台")
app.include_router(health_router)
