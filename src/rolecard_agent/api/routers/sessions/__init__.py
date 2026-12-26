"""会话与对话路由：session CRUD / SSE 对话 / 历史回放 / 上传。

2026-12-27 从单文件 1088 行切成四个模块（第五轮架构优化）。切法是**按职责**，不是按行数：

  * `crud.py`    —— 建会话 / 主动会话 / 读会话 / 改会话（标题、角色、模型、模式）
  * `_turn.py`   —— SSE 对话、叫停、提取精华
  * `_history.py`—— 历史编辑（改一条并重生成、删问答对）
  * `_reads.py`  —— 只读查询（列表 / 轮次状态 / 回放 / 上下文预算）+ 删除 + 上传
  * `_shared.py` —— 两条以上路由共用的东西（归属校验、轮次读取器、SSE 收束、提取调度）

**注册顺序刻意保持不变**（crud → turn → history → reads）：OpenAPI 契约比对按路径名排序
（`export_openapi.py` 用 `sort_keys=True`），顺序理论上无关，但 `TestClient` 的路由匹配
在"同一形状不同参数"时依赖注册先后 —— 重排会让"改顺序却不自知"变成一次难查的回归。
所以这里逐条 `include_router`，顺序与切包前一致。

`router` 这个名字对外不变：`main.py` 仍 `from ...routers import sessions`。
"""

from __future__ import annotations

from fastapi import APIRouter

from rolecard_agent.api.routers.sessions import _history, _reads, _turn
from rolecard_agent.api.routers.sessions.crud import router as _crud_router

router = APIRouter()
router.include_router(_crud_router)
router.include_router(_turn.router)
router.include_router(_history.router)
router.include_router(_reads.router)

__all__ = ["router"]
