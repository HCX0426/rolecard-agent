"""`api/auth.py` 六条鉴权判据的**直接**单测（此前只有端到端覆盖，判据本体零直调）。

为什么单独一份：`tests/test_auth.py` 测的是"经 `create_app()` 发一个真请求会怎样" ——
它能证明某个组合下 401/200，但证明不了**判据本身**。`is_trusted_peer` 判错只在"局域网里
有人直连进来"那一刻才看得见；`split_exempt_entry` 判错只在"豁免多开或漏开"时看得见。
这里把六条纯函数逐臂钉死，让它们各自的边界条件有一条独立的红/绿信号。

判据一律以实现为准（`src/rolecard_agent/api/auth.py`），不猜。
"""

from __future__ import annotations

import ipaddress

import pytest

from rolecard_agent.api.auth import (
    _WWW_AUTHENTICATE,
    auth_required,
    hostname_of_netloc,
    is_loopback,
    is_trusted_peer,
    parse_trusted_proxies,
    split_exempt_entry,
    unauthorized_response,
)

# -- is_loopback -------------------------------------------------------------------


@pytest.mark.parametrize("ip", ["127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.1"])
def test_is_loopback_accepts_loopback_addresses(ip: str) -> None:
    """`auto` 档的"本机"判定：v4 整段回环 + v6 的 `::1`（含 v4-mapped 形态）为真。"""
    assert is_loopback(ip) is True


def test_is_loopback_rejects_the_hostname_localhost() -> None:
    """`localhost` **不是**回环地址 —— 这个函数只认地址字面量。

    钉住它是因为它容易被"想当然"写反：`auto` 档拿到的 `client.host` 是 TCP 对端的
    **地址**，主机名那一侧由 `LOOPBACK_HOSTS` 在 `origin_guard_violation` 里单独判。
    两处各自守一层，合在一起才是"本机"。
    """
    assert is_loopback("localhost") is False


@pytest.mark.parametrize(
    "ip",
    [
        "10.0.0.5",  # 私网 != 本机：`auto` 档必须要求凭据
        "",
        None,
        "127.0.0.1:8000",  # 带端口的 netloc 不是地址
        "999.1.1.1",
        "not-an-ip",
        " 127.0.0.1 ",  # 畸形串按"解析不出"处理，不做宽容裁剪
        "127.1",  # 缩写形态不被 `ipaddress` 接受
    ],
)
def test_is_loopback_rejects_everything_else(ip: object) -> None:
    """解析不出就是"不是本机" —— fail-closed 的方向只能是"要凭据"。"""
    assert is_loopback(ip) is False  # type: ignore[arg-type]


def test_is_loopback_returns_a_real_bool() -> None:
    """返回类型是真 bool（不是 `ipaddress` 的对象、不是 None）—— 调用方拿它做取反。"""
    assert isinstance(is_loopback("::1"), bool)
    assert isinstance(is_loopback("10.0.0.5"), bool)


# -- hostname_of_netloc ------------------------------------------------------------


@pytest.mark.parametrize(
    ("netloc", "expected"),
    [
        ("127.0.0.1:8000", "127.0.0.1"),  # 带端口
        ("[::1]:8000", "::1"),  # IPv6 方括号 + 端口
        ("[::1]", "::1"),  # IPv6 方括号、无端口
        ("example.com", "example.com"),  # 无端口
        ("localhost:1", "localhost"),
        ("", ""),  # 空串
    ],
)
def test_hostname_of_netloc_strips_port_and_brackets(netloc: str, expected: str) -> None:
    """`Host`/`Origin` 比对前的归一化：端口与 IPv6 方括号一律剥掉。"""
    assert hostname_of_netloc(netloc) == expected


def test_hostname_of_netloc_brackets_win_over_colons() -> None:
    """方括号形态按 `]` 切，而不是 `rsplit(":", 1)` —— 否则 `[2001:db8::1]:443` 会切错。"""
    assert hostname_of_netloc("[2001:db8::1]:443") == "2001:db8::1"


def test_hostname_of_netloc_unterminated_bracket_is_tolerated() -> None:
    """少了 `]` 的畸形串不许抛：退化成"去掉开头的方括号"，交给上层比对判不通过。"""
    assert hostname_of_netloc("[::1") == "::1"
    assert hostname_of_netloc("[") == ""


def test_hostname_of_netloc_bare_ipv6_is_not_a_supported_form() -> None:
    """裸 IPv6（无方括号）**不**被正确解析 —— 它按 `rsplit(":", 1)` 切。

    合法 HTTP 的 `Host` 里 IPv6 必须带方括号（RFC 9110 §7.2），所以这是"不支持的
    输入得到某个确定值、而不是抛异常"的边界；钉住它是为了让将来若有人改归一化逻辑
    时会有一条测试明确说"这个形态目前不受支持"。
    """
    assert hostname_of_netloc("::1") == ":"


# -- split_exempt_entry ------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("10.0.0.0/8", (None, "10.0.0.0/8")),  # 只有网段（无方法）
        ("/api/health", (None, "/api/health")),  # 只有路径
        ("GET /api/health", ("GET", "/api/health")),  # 方法 + 路径
        ("GET", (None, "GET")),  # 只有方法记号、没有路径 -> 整串当路径
        ("GET  /api/health", ("GET", "/api/health")),  # 路径侧空格被 strip
        ("GET /api/health extra", ("GET", "/api/health extra")),
        ("", (None, "")),  # 空串
        ("get /api/health", (None, "get /api/health")),  # 小写不是方法记号
        ("GET1 /api/health", (None, "GET1 /api/health")),  # 含数字也不是
        ("/api/a b", (None, "/api/a b")),  # 首段不是方法 -> 整串是路径
        ("  /api/health", (None, "  /api/health")),  # 无方法记号时不做 strip
        ("GET\t/api/health", (None, "GET\t/api/health")),  # 只认空格，不认 tab
    ],
)
def test_split_exempt_entry_forms(entry: str, expected: tuple[str | None, str]) -> None:
    """只有"全大写字母 + 空格 + 路径"才算限方法；其余形态整串当路径。

    写错形态的条目**永远匹配不上**（见 `test_auth_required_exempt_with_a_misspelled_*`），
    等于配了条不存在的豁免 —— fail-closed 的方向是对的。
    """
    assert split_exempt_entry(entry) == expected


# -- is_trusted_peer ---------------------------------------------------------------


def test_is_trusted_peer_trusts_an_explicit_range() -> None:
    """显式信任网段命中 -> 才采信它追加的 XFF。"""
    trusted = parse_trusted_proxies("10.0.0.0/8, 192.168.1.0/24")
    assert is_trusted_peer("10.1.2.3", trusted) is True
    assert is_trusted_peer("192.168.1.9", trusted) is True


def test_is_trusted_peer_rejects_an_address_outside_the_ranges() -> None:
    """配了可信网段 != 谁都可信：网段外的直连方带着 XFF 也要凭证。"""
    trusted = parse_trusted_proxies("10.0.0.0/8")
    assert is_trusted_peer("198.51.100.7", trusted) is False


def test_is_trusted_peer_with_an_empty_trust_table_trusts_nobody() -> None:
    """`AUTH_TRUSTED_PROXIES` 为空 = 谁都不信，XFF 被完全忽略。"""
    assert is_trusted_peer("10.1.2.3", ()) is False
    assert is_trusted_peer("10.1.2.3") is False  # 默认参数同样不信任
    assert is_trusted_peer("10.1.2.3", parse_trusted_proxies("")) is False
    assert is_trusted_peer("10.1.2.3", parse_trusted_proxies(None)) is False


def test_is_trusted_peer_loopback_is_not_trusted_unless_listed() -> None:
    """回环对端**不自动**算可信代理：没写进网段就照样不采信 XFF。"""
    assert is_trusted_peer("127.0.0.1", ()) is False
    assert is_trusted_peer("127.0.0.1", parse_trusted_proxies("127.0.0.0/8")) is True
    assert is_trusted_peer("::1", parse_trusted_proxies("127.0.0.0/8")) is False


@pytest.mark.parametrize("peer", ["", "not-an-ip", "10.1.2.3:5000", None, "localhost"])
def test_is_trusted_peer_unparseable_peer_is_not_trusted(peer: object) -> None:
    """对端地址解析不出 -> 不可信（`localhost` 也不在此列：这里判的是地址，不是主机名）。"""
    assert is_trusted_peer(peer, parse_trusted_proxies("10.0.0.0/8")) is False  # type: ignore[arg-type]


def test_is_trusted_peer_family_mismatch_is_not_trusted() -> None:
    """v4 地址不在 v6 网段里：`in` 会抛 `TypeError`，判据必须把它收成 False 而不是炸掉。"""
    trusted = (ipaddress.ip_network("::1/128"),)
    assert is_trusted_peer("10.1.2.3", trusted) is False
    assert is_trusted_peer("::1", trusted) is True


# -- auth_required -----------------------------------------------------------------


@pytest.mark.parametrize("mode", ["off", "", None, "  OFF  "])
def test_auth_required_off_mode_never_asks_for_credentials(mode: object) -> None:
    """默认档：本地零配置，任何来源都不要求凭据（`None`/空串都归到 off）。"""
    assert auth_required(mode=mode, ip="203.0.113.9", path="/api/roles", exempt=[]) is False  # type: ignore[arg-type]


def test_auth_required_on_mode_demands_credentials_even_without_any_configured() -> None:
    """fail-closed：`on` 档即使一个凭证都没配也照样要求（所有人被拒，而不是静默放行）。"""
    assert auth_required(mode="on", ip="127.0.0.1", path="/api/roles", exempt=[]) is True
    assert auth_required(mode="ON ", ip="127.0.0.1", path="/api/roles", exempt=[]) is True


def test_auth_required_auto_mode_only_lets_the_loopback_through() -> None:
    """`auto`：本机直通、外部要求。"""
    assert auth_required(mode="auto", ip="127.0.0.1", path="/api/roles", exempt=[]) is False
    assert auth_required(mode="auto", ip="::1", path="/api/roles", exempt=[]) is False
    assert auth_required(mode="auto", ip="10.0.0.5", path="/api/roles", exempt=[]) is True
    assert auth_required(mode="auto", ip="", path="/api/roles", exempt=[]) is True


@pytest.mark.parametrize("mode", ["auot", "enabled", "1", "true"])
def test_auth_required_unknown_mode_fails_closed(mode: str) -> None:
    """档位写错按最严处理 —— 不退回 off，也不"猜用户大概想要什么"。"""
    assert auth_required(mode=mode, ip="127.0.0.1", path="/api/roles", exempt=[]) is True


@pytest.mark.parametrize("mode", ["on", "auto"])
def test_auth_required_exempt_path_is_reachable_without_credentials(mode: str) -> None:
    """豁免路径在任何要求凭据的档位下都放行 —— 否则容器 healthcheck 会被判死。"""
    assert (
        auth_required(mode=mode, ip="203.0.113.9", path="/api/health", exempt=["/api/health"])
        is False
    )


def test_auth_required_exempt_path_with_the_wrong_method_still_requires_credentials() -> None:
    """`GET /api/health` 只豁免 GET：同路径的 POST 仍要凭据（豁免不许顺带放大方法面）。"""
    exempt = ["GET /api/health"]
    args = {"mode": "on", "ip": "203.0.113.9", "path": "/api/health", "exempt": exempt}
    assert auth_required(**args, method="GET") is False
    assert auth_required(**args, method="POST") is True
    assert auth_required(**args, method="DELETE") is True
    # 方法记号大小写不敏感：比较的是 `method.upper()`
    assert auth_required(**args, method="get") is False


def test_auth_required_exempt_is_an_exact_path_not_a_prefix() -> None:
    """豁免按**精确路径**比：一条 `/api/` 不能把整族端点豁免成匿名可达。"""
    exempt = ["/api/", "/api/health"]
    assert auth_required(mode="on", ip="203.0.113.9", path="/api/roles", exempt=exempt) is True
    assert auth_required(mode="on", ip="203.0.113.9", path="/api/healthz", exempt=exempt) is True
    assert auth_required(mode="on", ip="203.0.113.9", path="/api/health", exempt=exempt) is False


@pytest.mark.parametrize("entry", ["get /api/health", "GET1 /api/health", "Get /api/health"])
def test_auth_required_misspelled_method_marker_exempts_nothing(entry: str) -> None:
    """方法记号写错形态 -> 整串当路径，等于配了条不存在的豁免（fail-closed）。"""
    assert auth_required(mode="on", ip="203.0.113.9", path="/api/health", exempt=[entry]) is True


def test_auth_required_empty_exempt_list_exempts_nothing() -> None:
    """空名单不许被当成"全部豁免"。"""
    assert auth_required(mode="on", ip="127.0.0.1", path="/api/health", exempt=[]) is True


def test_auth_required_default_method_is_get() -> None:
    """不传 `method` 时按 GET 判 —— 这是端点侧最常见的调用形态。"""
    exempt = ["GET /api/health"]
    assert auth_required(mode="on", ip="203.0.113.9", path="/api/health", exempt=exempt) is False


# -- unauthorized_response ---------------------------------------------------------


def test_unauthorized_response_shape_with_challenge() -> None:
    """客户端压根没带凭据 -> 401 + `WWW-Authenticate`（浏览器弹框就是这套形态的登录页）。"""
    status, headers, body = unauthorized_response()
    assert status == 401
    assert headers == {"WWW-Authenticate": _WWW_AUTHENTICATE}
    assert headers["WWW-Authenticate"] == 'Basic realm="rolecard-agent", charset="UTF-8"'
    assert body == "Unauthorized"


def test_unauthorized_response_without_challenge_has_no_authenticate_header() -> None:
    """已经带了凭据（且错了）-> 不许再 challenge：Chrome 会叠原生弹框、headless 下卡死。"""
    status, headers, body = unauthorized_response(challenge=False)
    assert status == 401
    assert headers == {}
    assert body == "Unauthorized"


def test_unauthorized_response_header_name_is_exact_case() -> None:
    """头的名字按实现原样返回（`WWW-Authenticate`），调用方直接塞进响应不用改写。"""
    _, headers, _ = unauthorized_response(challenge=True)
    assert list(headers) == ["WWW-Authenticate"]


def test_unauthorized_response_is_a_fresh_mapping_each_call() -> None:
    """每次调用返回新 dict：调用方改了它不该污染下一次 401 的响应。"""
    _, first, _ = unauthorized_response()
    first["WWW-Authenticate"] = "tampered"
    _, second, _ = unauthorized_response()
    assert second["WWW-Authenticate"] == _WWW_AUTHENTICATE
