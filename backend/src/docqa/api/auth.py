"""业务路由共用的认证入口，在读取请求正文前建立用户上下文。"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from functools import wraps
from hashlib import sha256
import json
import os
from pathlib import Path

from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute
from fastapi.security import HTTPBearer

bearer = HTTPBearer(scheme_name="LocalBearer", description="本地开发用户令牌", auto_error=False)
_user: ContextVar[str] = ContextVar("docqa_user")
Handler = Callable[[Request], Awaitable[Response]]


def load_users() -> dict[bytes, str]:
    default = Path(__file__).resolve().parents[4] / "data" / "auth-tokens.json"
    path = Path(os.environ.get("DOCQA_TOKEN_FILE", default))
    try:
        credentials = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise RuntimeError("缺少本地令牌文件，请先运行 scripts/init_env.py") from None
    if not isinstance(credentials, dict) or not credentials:
        raise ValueError("本地令牌文件应包含用户与令牌的映射")
    users = {}
    for username, token in credentials.items():
        if not username.strip() or not isinstance(token, str) or not token.strip():
            raise ValueError("本地用户和令牌不能为空")
        digest = sha256(token.encode()).digest()
        if digest in users:
            raise ValueError("各用户必须使用不同的令牌")
        users[digest] = username
    return users


def current_user() -> str:
    return _user.get()


def authenticated(handler: Handler) -> Handler:
    @wraps(handler)
    async def guarded(request: Request) -> Response:
        credentials = await bearer(request)
        username = None
        if credentials:
            digest = sha256(credentials.credentials.encode()).digest()
            username = request.app.state.users.get(digest)
        if username is None:
            raise HTTPException(401, "请提供有效的访问令牌", headers={"WWW-Authenticate": "Bearer"})
        previous = _user.set(username)
        try:
            return await handler(request)
        finally:
            _user.reset(previous)

    return guarded


class AuthenticatedRoute(APIRoute):
    def get_route_handler(self):
        return authenticated(super().get_route_handler())
