"""api/errors.py 的「边界输入错误 → HTTP」映射（+ 它的家在哪儿这件事）。

`value_error_to_http` 是路由层十几处 `raise HTTPException(400, str(exc))` 的统一入口。
2026-10-04 错误收口时它随三个收口 helper 一起搬进 `api/errors.py`：`role_error_to_http`
与 `plugin_error_to_http` 被注册表（`_FAMILIES`）**取代**（路由的对应 catch 已删），
只有 ValueError 这支留作显式翻译 —— 裸 ValueError 不进注册表的理由写在模块文档里
（pydantic.ValidationError 是它的子类，全局翻译会把框架 bug 伪装成"用户输入错"）。
状态码与 detail 透传不能被「顺手改成别的码」，这里直接钉。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from rolecard_agent.api.deps import AppContext, get_context
from rolecard_agent.api.errors import _FAMILIES, value_error_to_http
from rolecard_agent.api.main import create_app
from rolecard_agent.core.ingest.ingestion import (
    IngestionBadStatus,
    IngestionError,
    IngestionNotFound,
)


def test_value_error_maps_to_400_with_detail() -> None:
    exc = value_error_to_http(ValueError("不支持在线修改的配置项：WEB_SEARCH_ENABLED"))
    assert exc.status_code == 400
    assert exc.detail == "不支持在线修改的配置项：WEB_SEARCH_ENABLED"


def test_registry_covers_every_formerly_hand_mapped_family() -> None:
    """注册表要接住从前散落手写的那批码 —— 少一条就是某个路由退回手写 catch。

    码本身也钉死：它们不是选择题（404/409/403 各自的判据见 `_FAMILIES` 第三列）。
    """
    mapping = {cls.__name__: status for cls, status, _why in _FAMILIES}
    assert mapping["RoleNotFound"] == 404
    assert mapping["RoleAlreadyExists"] == 409
    assert mapping["BuiltinRoleProtected"] == 409
    assert mapping["UnknownPlugin"] == 404
    assert mapping["ModelSettingsError"] == 400
    assert mapping["ApprovalNotFound"] == 404
    assert mapping["ApprovalAlreadyDecided"] == 400
    assert mapping["ApprovalUnauthorised"] == 403  # 缺口是"没持凭据"，不是"没登录"
    assert mapping["IngestionNotFound"] == 404
    assert mapping["IngestionBadStatus"] == 400  # 状态值不合法 = 调用方给错了字面量
    assert mapping["IngestionError"] == 400  # 族里其余：入参不合法
    assert mapping["UploadRejected"] == 400
    assert mapping["UploadUnreadable"] == 500  # 已登记但读不出来：要人来看
    # 泛族在后、具体族在前无所谓 —— Starlette 按异常类的 MRO 找 handler，具体盖泛族。
    assert mapping["RoleError"] == 400
    assert mapping["PluginError"] == 400


def test_registry_order_keeps_the_specific_ingestion_family_at_404() -> None:
    """`IngestionBadStatus` 与 `IngestionError` 进表之后，`IngestionNotFound` 必须还在 404。

    这条守的是注册表的**顺序**（不是某一格的值）：Starlette 按 `type(exc).__mro__` 找
    handler，`IngestionNotFound` 是 `IngestionError` 的子类 —— 泛族一旦写进表且排在前面，
    它会先命中、把 404 静默改写成 400，而每一格的字面值都没变，只看 mapping 断言不出来。
    """
    order = [cls for cls, _status, _why in _FAMILIES]
    assert order.index(IngestionNotFound) < order.index(IngestionError)
    assert order.index(IngestionBadStatus) < order.index(IngestionError)


def test_bad_status_reaches_the_user_as_400_through_a_real_route(tmp_path: Path) -> None:
    """状态串写错 ⇒ 400，且 detail 是用户看得懂的话（不是 500 空壳、不是英文内部串）。

    走**真实路由**而不是直接 raise：钉的是"异常自己走到注册表"这条链 —— 路由里没有
    `except IngestionBadStatus`，码与正文全部来自 `register_error_handlers`。

    为什么探针路由插在 `app.router.routes[0]`：控制台那条 `StaticFiles` mount 在 `/`
    上，后加的路由会被它先接走（表现为 405，不是 500）—— 插到最前面才真的走到本探针。

    修复前的读数（2026-12-27 实测）：同样两条请求都回 **500**，正文是通用空壳
    "服务端出了没预料的错…"；`IngestionBadStatus` 与 `IngestionError` 都不在 `_FAMILIES` 里。
    """
    app = create_app(sqlite_path=tmp_path / "bad_status.db")

    def bad_status(ctx: AppContext = Depends(get_context)) -> object:  # noqa: B008
        task_id = ctx.ingestion.create(user_id=ctx.current_user(), file_hash="probe")
        ctx.ingestion.advance(task_id, "bogus-status")  # 字面量写错：正是这条族的由来
        return {}

    app.router.routes.insert(0, APIRoute("/probe/bad_status", bad_status, methods=["POST"]))
    client = TestClient(app, raise_server_exceptions=False, headers={"host": "127.0.0.1:8000"})

    res = client.post("/probe/bad_status")

    assert res.status_code == 400, res.text
    detail = str(res.json()["detail"])
    assert "bogus-status" in detail, f"要指出是哪个字面量错了：{detail!r}"
    assert "pending" in detail and "indexed" in detail, f"要给出可接受的值：{detail!r}"
    # 不是英文内部串（从前 `unknown status: 'x'` 会原样透给用户）
    assert "unknown status" not in detail
    # 也不是 500 那个通用空壳
    assert "服务端出了没预料的错" not in detail
