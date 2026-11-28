"""当前请求的角色上下文 + 操作审计写入。

角色由认证中间件设置；审计写入不依赖 FastAPI 请求对象的具体形态，
只取角色与客户端地址，方便 CLI/后台任务也复用。
"""
from __future__ import annotations

from contextvars import ContextVar
from typing import Optional

ROLE: ContextVar[str] = ContextVar("pvdiag_role", default="admin")
ACTOR: ContextVar[str] = ContextVar("pvdiag_actor", default="")


def current_role() -> str:
    return ROLE.get()


def current_actor() -> str:
    """操作人：按人账户启用后是真名，否则退回角色名。"""
    return ACTOR.get() or ROLE.get()


def set_role(role: str):
    return ROLE.set(role)


def reset_role(token) -> None:
    ROLE.reset(token)


def record(store, request=None, action: str = "", target: str = "", detail: str = "") -> None:
    """写一条操作审计；失败只记日志，不影响业务动作。"""
    try:
        ip = ""
        if request is not None and getattr(request, "client", None):
            ip = request.client.host or ""
        store.audit(actor=current_actor(), action=action, target=str(target), detail=str(detail), ip=ip)
    except Exception:                      # 审计不能把业务写崩
        pass
