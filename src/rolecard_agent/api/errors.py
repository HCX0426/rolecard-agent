"""错误响应的唯一出口：正文工厂 + 异常族→状态码注册表。

为什么单独立这一处（2026-10-04 快照的错误收口条目）：错误响应从前**裂成两半**——

  * 路由走 JSON 的 `{"detail": 中文}`，而认证 / 限流 / 操作员分级 / 来源护栏四个中间件
    走 `PlainTextResponse` 裸文本。前端 `request()` 只解析 JSON detail（读不到就退回
    `"403 Forbidden"` 这种状态行），于是精心写的中文文案**在中间件那半到不了用户**，
    `Retry-After` 也从不被读取；
  * 映射散落：异常→HTTP 的 helper 只有少数路由采用，settings / records 十几处同形
    catch 手写 `raise HTTPException(status=..., detail=str(exc))` —— 同一异常在不同
    路由可以得到不同状态码，而"该是几码"这件事没有任何一处声明过。

于是收两件东西进来：

  1. **`error_response(status, detail, headers)`** —— 唯一的错误正文工厂。中间件的四个
     返回点、`HTTPException`/各族 handler 全走它；头（401 的 `WWW-Authenticate`、
     429 的 `Retry-After`）原样带上 —— 换正文形状不换语义。
  2. **`register_error_handlers(app)`** —— 异常族→状态码的注册表，交 FastAPI 的
     exception_handler 机制执行（按异常类的 MRO 找 handler，具体族盖过泛族）。
     注册表里的族，路由的 try/except 整段删除：让异常自己走到这里，比"每个路由记得
     catch"可靠 —— 漏 catch 的代价曾是 500 空壳。

**刻意不注册裸 `ValueError`**：`pydantic.ValidationError` 是它的子类，全局翻译会把
框架/三方的内部 bug 也变成 400，把"我们写错了"伪装成"用户输入错了"（fail-closed 的
另一半是**不许把故障伪装成拒收**）。路由边界上的 `ValueError` / `KeyError` 是**显式
断言且带定制文案**的（"模型 X 不存在"），那不是映射是文案，留在原地 —— 它们 raise 的
`HTTPException` 同样经本模块的 handler 出去，正文仍然只有一处组装。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from rolecard_agent.core.common.approvals import (
    ApprovalAlreadyDecided,
    ApprovalNotFound,
    ApprovalUnauthorised,
)
from rolecard_agent.core.common.thread_locks import ThreadBusy
from rolecard_agent.core.domain.domain_data import DomainRecordNotFound
from rolecard_agent.core.ingest.ingestion import (
    IngestionBadStatus,
    IngestionError,
    IngestionNotFound,
)
from rolecard_agent.core.ingest.upload_service import UploadRejected, UploadUnreadable
from rolecard_agent.core.model_settings import ModelSettingsError
from rolecard_agent.core.model_settings.rules import ModelNotFound
from rolecard_agent.core.models.services import (
    ServiceCategoryNotFound,
    ServiceEndpointNotFound,
    ServiceError,
)
from rolecard_agent.core.plugins import PluginError, UnknownPlugin
from rolecard_agent.core.plugins.mcp_store import McpServerNotFound
from rolecard_agent.roles.service import (
    BuiltinRoleProtected,
    RoleAlreadyExists,
    RoleError,
    RoleNotFound,
)

#: 存储层里属于"**这台机器现在的状态**"的错误（2026-10-04 快照的故障注入那一格）。
#: 按**消息**认而不是按类型认：`sqlite3.OperationalError` 是个大杂烩，里面既有环境故障
#: （磁盘满 / 写锁等不到 / IO 错 / 库文件打不开），也有编程错（`no such table`）。
#: 把整族映射成 503，等于让真 bug 伪装成"临时故障、重试就好" —— 那是本仓最恨的那种格子。
#: 认不出来的照旧 500，让人去看栈。
_STORAGE_TROUBLE = (
    "database or disk is full",
    "database is locked",
    "database table is locked",
    "disk i/o error",
    "unable to open database file",
    # 库文件不是 sqlite 库（被覆盖 / 截断）：与上面几条同族 —— 都是"这台机器现在的状态"。
    # 启动期它会被 `storage.db` 先翻成一句人话（`StorageUnreadable`，点名文件与怎么办）；
    # 运行期掉到这里的，是同一族故障的运行时那一面。
    "file is not a database",
)


def storage_trouble_status(exc: BaseException) -> int | None:
    """环境型存储故障 → 503；不是它 → `None`（调用方按 500 走）。

    为什么是 503 而不是行内写的 502：502 在本仓的含义是"**上游**（模型端点）答得不对"
    （见 `services` 探活那一族）；磁盘满/写锁是本机自己的状态，客户端重试或运维去看
    `/api/health/deep` 才有用 —— 那是 503 的语义。
    """
    text = str(exc).lower()
    return 503 if any(marker in text for marker in _STORAGE_TROUBLE) else None


def error_response(
    status: int, detail: Any, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    """唯一的错误正文工厂：`{"detail": ...}` + 可选头。

    `detail` 收 `Any` 不是偷懒：FastAPI 自带的 422 校验错误就是**数组**形状的 detail，
    在这里字符串化会把前端 `readableDetail` 的分支整个骗过（它专门处理两种形状）。
    """
    return JSONResponse(
        status_code=status,
        content={"detail": detail},
        headers=dict(headers) if headers else None,
    )


#: 异常族 → 状态码。**一份声明，一个执行点**：漏 catch 的代价从"500 空壳"变成"正确的码"，
#: 同一异常在所有路由里的码也从此只有一处答案。
#: 第三列是"为什么是这个码"——码是判据不是习惯，改一个码要连理由一起改。
_FAMILIES: tuple[tuple[type[Exception], int, str], ...] = (
    # —— 角色卡族（与从前 `role_error_to_http` 的映射逐位一致，纯搬家）——
    (RoleNotFound, 404, "不存在（403 会把 id 面变成'猜中即存在'的清单，与 get_thread 同理）"),
    (RoleAlreadyExists, 409, "同名冲突，不是'没权限'"),
    (BuiltinRoleProtected, 409, "出厂卡不许删 —— 保护冲突，仍不是'不存在'"),
    (RoleError, 400, "族里其余：角色卡语义错（读方给的信息不合法）"),
    # —— 插件族（与 `plugin_error_to_http` 逐位一致）——
    (UnknownPlugin, 404, "插件 id 没登记过"),
    (PluginError, 400, "族里其余：启停/配置的语义错"),
    # —— 模型配置（settings 七处手写 catch 的合并，全部 400）——
    (ModelSettingsError, 400, "模型配置校验不过 —— 文案本来就是写给人看的"),
    # —— 审批族（approvals 三处手写 catch 的合并）——
    (ApprovalNotFound, 404, "这条审批不存在（猜自增 id 不该得到别的答案）"),
    (ApprovalAlreadyDecided, 400, "已经裁决过 —— 重复点击/并发裁决"),
    (
        ApprovalUnauthorised,
        403,
        "没持这条待批下发的令牌：403 而不是 401 —— 缺口不是'没登录'"
        "（单机形态本来就不登录），而是'没持有凭据'",
    ),
    # —— 摄取与上传 ——
    (IngestionNotFound, 404, "摄取任务不存在"),
    # 这两格**顺序承重**：Starlette 按 `type(exc).__mro__` 找 handler，先命中先赢
    # （`starlette/_exception_handler._lookup_exception_handler`）。`IngestionBadStatus` 是
    # `IngestionError` 的子类，泛族写在前面的话两格都会落到 400 —— 404 那格静默失效。
    (
        IngestionBadStatus,
        400,
        "状态值不合法，是调用方给错了字面量（不在 INGESTION_STATUSES 里，"
        "或状态机不允许这一步）—— 不是服务端故障，重试同一份请求只会再错一次",
    ),
    (IngestionError, 400, "族里其余：摄取的入参不合法（读方给的信息不对）"),
    (UploadRejected, 400, "超限/空文件：什么都没登记，400 让用户改一改再传"),
    (UploadUnreadable, 500, "已登记但读不出来（台账已 failed）—— 要人来看，不是用户能修的"),
    # —— 会话外的"按 id 找不到"三族（2026-12-27，评审 BE-4 收口）——
    # 它们从前是路由里 12 处手写的 `except KeyError → 404`，文案还各拼一遍。
    # 现在异常带着 id 从 service 抛出来，这里只声明"该是几码"。
    (ModelNotFound, 404, "模型配置不存在（改窗口/采样/能力位、删除都会撞上）"),
    (ServiceCategoryNotFound, 404, "服务类别不在登记表里（model/embedding/rerank/ocr…）"),
    (ServiceEndpointNotFound, 404, "该类别下没有这个端点 id"),
    (ServiceError, 400, "族里其余：服务端点的语义错（读方给的信息不合法）"),
    (McpServerNotFound, 404, "MCP server 不存在（按 id 查不到）"),
    (DomainRecordNotFound, 404, "领域记录不存在（改/删都会撞上）"),
)


def register_error_handlers(app: FastAPI) -> None:
    """把注册表装到 app 上（`create_app` 里调一次）。

    `HTTPException` 也经 `error_response` 出去：FastAPI 默认 handler 拼的正文与我们
    同形，但**两处拼**就是两处真相 —— 而且默认 handler 不会经过本文件，401/429 从路由
    侧 raise 时带的头得靠这里透传（`exc.headers`）。
    """

    @app.exception_handler(HTTPException)
    async def _http_exception(_: Request, exc: HTTPException) -> JSONResponse:
        return error_response(exc.status_code, exc.detail, exc.headers)

    # 写检查点等不到会话锁 ⇒ 409 + 一句人话（六个写检查点的口子共用这一句，
    # 而不是各写各的 try —— 六种说法的下场在下面这些注册点里已经见过）。
    @app.exception_handler(ThreadBusy)
    async def _thread_busy(_: Request, exc: ThreadBusy) -> JSONResponse:
        return error_response(409, "这一轮还在跑 —— 先按「停止」或等它说完，再改这段历史。")

    # 存储层的环境型故障：读得懂的 503 + 一句可操作的话（从前它落到泛化的 500 空壳上，
    # 而"磁盘满了"与"我们写错了"对用户是两件完全不同的事）。认不出来的照旧 500 ——
    # 见 `_STORAGE_TROUBLE` 上面那段：不许把真 bug 伪装成临时故障。
    @app.exception_handler(sqlite3.OperationalError)
    async def _storage(_: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        status = storage_trouble_status(exc) or 500
        if status == 503:
            detail = (
                f"存储层现在写不进去（{exc}）—— 这不是这次请求的问题，"
                "看一眼磁盘空间，或问 /api/health/deep 要一张依赖体检表。"
            )
        else:
            detail = f"存储层报了一个不该出现的错：{exc}"
        return error_response(status, detail)

    for family, status, _why in _FAMILIES:

        def _handler(_: Request, exc: Exception, *, _status: int = status) -> JSONResponse:
            return error_response(_status, str(exc))

        app.add_exception_handler(family, _handler)


def value_error_to_http(exc: ValueError) -> HTTPException:
    """路由边界的 `ValueError`（可读的用户输入/业务断言）→ 400。

    为什么不进注册表：见模块文档那句"不注册裸 ValueError"。它是**调用点自己 raise**
    的显式翻译（配定制文案时也先 raise 它），所以留在可 import 的这一处，而不是让每个
    路由重新拼 `HTTPException(400, ...)`。
    """
    return HTTPException(status_code=400, detail=str(exc))
