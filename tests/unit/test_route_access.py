"""路由访问分级的清单与执行（P0-3 第三步前半，`api/access.py`）。

为什么值得单独立一个文件钉：这张表是"哪些端点能影响主机"的**唯一答案**，而它的价值
一半在运行时拦截、一半在**没人能悄悄加一条没表态的端点**。所以这里既有枚举全量路由的
清单检查（新端点没进清单 → 落 operator；清单里写了却不匹配任何路由 → 红），也有
中间件真跑一遍的行为用例。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rolecard_agent.api.access import (
    DOC_PATHS,
    OPERATOR,
    PUBLIC,
    PUBLIC_EXACT,
    USER,
    USER_ROUTES,
    allowed,
    classify,
)
from rolecard_agent.api.main import create_app


def _live_routes(app: Any) -> list[tuple[str, str]]:
    """枚举运行时 (method, path)。

    这个版本 FastAPI 把 `include_router` 存成惰性的 `_IncludedRouter`，`app.routes` 里
    根本没有 APIRoute —— 不展开就会"看到 19 条"而实际 75 条，清单检查会假绿。

    **必须递归**（2026-12-27）：路由按职责切包后，`sessions` 这一条变成了
    `app → sessions(router) → crud/_turn/_history/_reads`，是**两层** include。
    只展开一层的版本会把 `/api/chat` 漏掉 —— 而它漏的方式正是"清单说降级了、
    运行时没降级"，也就是这条判据本身要防的那种假绿。所以这里按层递归到底。
    """
    out: list[tuple[str, str]] = []

    def walk(route: Any, depth: int = 0) -> None:
        if depth > 10:  # 防环：include 图不该有环，有环就是构建错了
            return
        if type(route).__name__ == "_IncludedRouter":
            for item in route.effective_candidates():
                walk(item, depth + 1)
            return
        target = getattr(route, "route", route)
        path = getattr(target, "path", None) or getattr(route, "path", "")
        for method in sorted(getattr(target, "methods", None) or {"GET"}):
            if method not in ("HEAD", "OPTIONS"):
                out.append((method, path))

    for route in app.routes:
        walk(route)
    return out


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    """库落用例自己的 `tmp_path`（从前是裸 `mkdtemp()`、无收尾：每条清单用例在 `%TEMP%`
    留一个匿名目录，本机实测 28 个带 `access.db` 的残留）。判据不看路径，换根不改断言。"""
    return create_app(sqlite_path=tmp_path / "access.db", **kwargs)


# ------------------------------------------------------------------ 清单本身


def test_every_live_route_is_classified_and_undeclared_is_operator(tmp_path: Path) -> None:
    routes = _live_routes(_app(tmp_path))
    assert len(routes) > 50, f"路由枚举不对，只看到 {len(routes)} 条（清单检查会假绿）"
    for method, path in routes:
        assert classify(path, method) in (PUBLIC, USER, OPERATOR)
    # 未表态 = 最严那一档，这是整张表的设计前提。
    assert classify("/api/brand-new-admin-button", "POST") is OPERATOR
    assert classify("/api/settings/runtime", "PUT") is OPERATOR


def test_no_manifest_entry_is_dead(tmp_path: Path) -> None:
    """清单里每一条都必须真匹配到某个路由。

    前缀打错字、端点改了名都会让降级**悄悄失效** —— 那时行为是"更严"（掉回 operator），
    测试与界面却还以为它被降级过，于是某天开始 403 而没人知道为什么。宁可现在红。
    """
    routes = _live_routes(_app(tmp_path))
    for prefix, methods in USER_ROUTES:
        hit = any(
            method in methods and (path == prefix or path.startswith(f"{prefix}/"))
            for method, path in routes
        )
        assert hit, f"清单里的 {prefix} 匹配不到任何路由（写错了还是端点改名了？）"
    for prefix in PUBLIC_EXACT:
        assert any(path == prefix for _, path in routes), f"PUBLIC_EXACT 里的 {prefix} 已失效"


def test_boundaries_that_are_easy_to_get_wrong() -> None:
    """几条最容易在重构中被改错的分界，逐条点名。"""
    cases: list[tuple[str, str, str]] = [
        # 对话链路是使用者的日常
        ("POST", "/api/chat", USER),
        ("GET", "/api/sessions", USER),
        ("POST", "/api/roles", USER),
        ("PUT", "/api/settings/memory", USER),
        # 读侧降级、写侧收紧：同一个前缀两档
        ("GET", "/api/settings/models", USER),
        ("PUT", "/api/settings/models", OPERATOR),
        # 知识库/上传目录：共享语料的读侧归使用者（角色卡作用域下拉、任务进度轮询），
        # 写侧收操作员（安全审计 #2：任一使用者凭据不该能清空/投毒全实例语料）。
        ("GET", "/api/knowledge", USER),
        ("GET", "/api/knowledge/scopes", USER),
        ("POST", "/api/knowledge/scopes", OPERATOR),
        ("DELETE", "/api/knowledge/notes", OPERATOR),
        ("POST", "/api/knowledge/scopes/notes/documents", OPERATOR),
        ("DELETE", "/api/knowledge/notes/documents/报告.pdf", OPERATOR),
        # 域清单的增删是操作员面（域集合绝不交给使用者改写，同 registry 开头那条自我
        # 扩权红线）；路径特意住 `/api/settings/domains` 而非 `/api/domains` —— 后者前缀
        # 整体归 user（使用者要在自己域里增删记录），新建/删除若挂在那儿就会被那条 _ANY
        # 一并放行成 user。这条与知识库"读侧 user、写侧 operator"是同一条纪律的两半。
        ("POST", "/api/settings/domains", OPERATOR),
        ("DELETE", "/api/settings/domains/notes", OPERATOR),
        ("GET", "/api/uploads/tasks/t1", USER),
        ("POST", "/api/uploads/cleanup", OPERATOR),
        # 审批整条收操作员（安全审计 #4）：列表没有归属过滤，读侧留 user 等于把别人
        # 待批的命令行全文交给使用者；红点轮询吃 403 静默为 0 是可接受的代价。
        ("GET", "/api/approvals", OPERATOR),
        ("POST", "/api/approvals/7/decide", OPERATOR),
        # 管理面与主机影响
        ("GET", "/api/workspace/tree", OPERATOR),
        ("GET", "/api/mcp/servers", OPERATOR),
        ("POST", "/api/local-service/unload", OPERATOR),
        ("GET", "/api/shell-release/download", OPERATOR),
        # 检查更新是只读版本号查询（user 档）；往外发可执行文件的下载仍是 operator。
        ("GET", "/api/update-check", USER),
        ("GET", "/api/audit", OPERATOR),
        # 探活与静态、文档
        ("GET", "/api/health", PUBLIC),
        ("GET", "/", PUBLIC),
        ("GET", "/assets/index-abc123.js", PUBLIC),
        ("GET", "/openapi.json", OPERATOR),
    ]
    for method, path, want in cases:
        assert classify(path, method) == want, f"{method} {path} 应该是 {want}"
    assert all(classify(p) is OPERATOR for p in DOC_PATHS), "文档路由不该跟着静态一起豁免"


# ------------------------------------------------------------------ 放行判定


def test_allowed_truth_table() -> None:
    runtime_put = ("/api/settings/runtime", "PUT")

    def ok(ip: str, authed: bool, enforce: bool = True) -> bool:
        return allowed(runtime_put[0], runtime_put[1], ip=ip, authenticated=authed, enforce=enforce)

    # off 档：本机单人使用的语义，不启用分级（非回环绑定已被启动护栏拒绝）
    assert ok("203.0.113.9", authed=False, enforce=False)
    # on/auto 档：操作员面要么本机、要么已认证
    assert ok("127.0.0.1", authed=False)
    assert ok("203.0.113.9", authed=True)
    assert not ok("203.0.113.9", authed=False)
    # 使用者面不受这条收紧（它由认证本身按 AUTH_MODE 管），远端匿名也照样能对话
    assert allowed("/api/chat", "POST", ip="203.0.113.9", authenticated=False, enforce=True)
    # 探活永远可达（容器 healthcheck / 反代不带凭据）
    assert allowed("/api/health", "GET", ip="203.0.113.9", authenticated=False, enforce=True)


def test_xff_cannot_bypass_the_operator_tier() -> None:
    """来源判定只认 TCP 对端（`auth.client_ip` 的老规矩在这里同样成立）。"""
    from rolecard_agent.api.auth import client_ip

    headers = {"x-forwarded-for": "127.0.0.1"}
    origin = client_ip(headers, peer="203.0.113.9", trusted=())
    assert origin == "203.0.113.9"
    assert not allowed("/api/audit", "GET", ip=origin, authenticated=False, enforce=True)


# ------------------------------------------------------------------ 中间件真跑


def _client(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    mode: str,
    creds: str = "",
    exempt: str = "",
    peer: str = "203.0.113.9",
) -> TestClient:
    """按 env 装一个 app（`create_app` 自己 `Settings.from_env()`），并**指定 TCP 对端**。

    对端可注入是这条用例成立的前提：分级判的是"是不是本机来的"，靠 TestClient 默认的
    "testclient" 那个假对端什么也证明不了。
    """
    monkeypatch.setenv("AUTH_MODE", mode)
    monkeypatch.setenv("AUTH_CREDENTIALS", creds)
    monkeypatch.setenv("AUTH_EXEMPT_PATHS", exempt)
    app = create_app(sqlite_path=tmp_path / "access.db")
    return TestClient(app, client=(peer, 51234))


def test_exempt_path_cannot_make_an_admin_endpoint_credential_free(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`AUTH_EXEMPT_PATHS` 配宽了也不会把管理端点变成免凭据可达。

    认证那一步因豁免放过 → 分级这层补上 403；同一个配置下使用者端点照常可用，
    证明我们没有顺手把整站拦死。
    """
    client = _client(
        monkeypatch,
        tmp_path,
        mode="on",
        creds="op:pw",
        exempt="/api/settings/runtime,/api/sessions",
    )
    assert client.get("/api/settings/runtime").status_code == 403
    assert client.get("/api/sessions").status_code == 200  # 使用者面不受这条收紧
    # 同一条端点，带上凭据就放行 —— 不是永久锁死
    assert client.get("/api/settings/runtime", auth=("op", "pw")).status_code == 200


def test_loopback_peer_reaches_the_operator_tier_without_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """本机来源不需要凭据（单机形态的全部意义）。"""
    client = _client(
        monkeypatch,
        tmp_path,
        mode="on",
        creds="op:pw",
        exempt="/api/settings/runtime",
        peer="127.0.0.1",
    )
    assert client.get("/api/settings/runtime").status_code == 200


def test_exempt_matching_is_exact_not_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """豁免按**精确路径**判：`/api/session` 不再顺带豁免 `/api/sessions`。

    前缀匹配的放大面：一条"就豁免开会话"的配置把整个会话清单端点也变成匿名可达。
    收紧后同一条配置只对写下的那一条生效 —— 别的路径回到"必须带凭据"（401）。
    """
    client = _client(monkeypatch, tmp_path, mode="on", creds="op:pw", exempt="/api/session")
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions", auth=("op", "pw")).status_code == 200


def test_method_scoped_exempt_entry_only_frees_that_method(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`GET /api/settings/memory` 形态只豁免这一个方法：别的动词照旧要凭据。"""
    client = _client(
        monkeypatch, tmp_path, mode="on", creds="op:pw", exempt="GET /api/settings/memory"
    )
    assert client.get("/api/settings/memory").status_code == 200
    assert client.post("/api/settings/memory", json={}).status_code == 401


def test_operator_level_exempt_entry_warns_at_startup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """豁免名单命中操作员级端点时启动**大声说**，默认名单（探活）不吵。

    豁免是"匿名可达"的显式让步 —— 让到管理面上必须无法悄悄发生。报警不拦：
    分级那层还有 403 兜着，这里只负责让配置者在自己 stderr 里看见。
    """
    import rolecard_agent.api.main as main_module

    calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(main_module, "logline", lambda *a: calls.append(a))

    monkeypatch.setenv("AUTH_MODE", "on")
    monkeypatch.setenv("AUTH_CREDENTIALS", "op:pw")
    monkeypatch.setenv("AUTH_EXEMPT_PATHS", "/api/settings/runtime,/api/health")
    create_app(sqlite_path=tmp_path / "warn.db")
    assert any(c[0] == "warning" and "/api/settings/runtime" in c[2] for c in calls)
    assert not any("/api/health" in c[2] for c in calls)  # 探活是 public 档，不告警

    calls.clear()
    monkeypatch.setenv("AUTH_EXEMPT_PATHS", "/api/health")
    create_app(sqlite_path=tmp_path / "quiet.db")
    assert calls == []


# ------------------------------------------------------------------ 凭证分族（c）


def test_operator_tier_requires_an_operator_credential(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """远端"带了某条凭据"不再自动等于操作员 —— 这正是 b/a 之后剩下的那半个洞。

    `AUTH_MODE=on` 下配两条凭据：`alice`（使用者）与 `operator:bob`（操作员）。
    alice 能用自己的界面，但管理端点对她是 403；而且**文案要说清是角色不够**，
    不是"忘了带凭据" —— 她已经带对了凭据，另一种说法会让人对着密码框发愣。
    """
    client = _client(monkeypatch, tmp_path, mode="on", creds="alice:pw,operator:bob:pw")
    assert client.get("/api/sessions", auth=("alice", "pw")).status_code == 200
    denied = client.get("/api/settings/runtime", auth=("alice", "pw"))
    assert denied.status_code == 403
    assert "使用者角色" in denied.text
    assert client.get("/api/settings/runtime", auth=("bob", "pw")).status_code == 200


def test_roles_stay_dormant_until_an_operator_credential_is_declared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """一条 operator 凭据都没配 = 不分族：老配置不能被这次改动锁在自己的设置页外。"""
    client = _client(monkeypatch, tmp_path, mode="on", creds="alice:pw")
    assert client.get("/api/settings/runtime", auth=("alice", "pw")).status_code == 200


def test_loopback_owner_is_not_asked_for_a_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """本机来源不看角色 —— 收紧针对的是"远端里任何带凭证的人"，不是坐在键盘前的主人。

    两档各测一格，因为它们的语义不同：`auto` 下回环**免凭据**（单机形态的全部意义），
    `on` 下凭据仍然要带、但带了使用者凭据也进得来（本机来源这一条不被角色判定推翻）。
    """
    auto = _client(
        monkeypatch, tmp_path, mode="auto", creds="alice:pw,operator:bob:pw", peer="127.0.0.1"
    )
    assert auto.get("/api/settings/runtime").status_code == 200
    on = _client(
        monkeypatch, tmp_path, mode="on", creds="alice:pw,operator:bob:pw", peer="127.0.0.1"
    )
    assert on.get("/api/settings/runtime", auth=("alice", "pw")).status_code == 200
    # 同一个配置从远端来就是另一回事（上一条用例钉的就是这个）
    far = _client(monkeypatch, tmp_path, mode="on", creds="alice:pw,operator:bob:pw")
    assert far.get("/api/settings/runtime", auth=("alice", "pw")).status_code == 403


def test_allowed_truth_table_with_roles() -> None:
    """`allowed()` 的角色维度单独钉：四格都不可省。"""
    operator_put = ("/api/settings/runtime", "PUT")

    def verdict(*, role: str, roles_in_effect: bool, authenticated: bool, ip: str) -> bool:
        return allowed(
            operator_put[0],
            operator_put[1],
            ip=ip,
            authenticated=authenticated,
            enforce=True,
            role=role,
            roles_in_effect=roles_in_effect,
        )

    assert verdict(role="operator", roles_in_effect=True, authenticated=True, ip="203.0.113.9")
    assert not verdict(role="user", roles_in_effect=True, authenticated=True, ip="203.0.113.9")
    # 分族未生效：任何已认证身份都算操作员（兼容规则）
    assert verdict(role="user", roles_in_effect=False, authenticated=True, ip="203.0.113.9")
    # 本机来源永远放行，且与"带没带凭据"无关
    assert verdict(role="user", roles_in_effect=True, authenticated=False, ip="127.0.0.1")
