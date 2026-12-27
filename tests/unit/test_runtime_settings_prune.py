"""`prune_dangling_model_overrides`（core/runtime_settings.py）的单元测试。

钉住「模型页删行 → 运行环境覆盖跟着清」这条联动。它比幽灵行更坏的地方是**静默**：
悬空覆盖不会报错，`resolve_role_model` 悄悄回落默认模型，界面上却还显示「记忆用
siliconflow」。所以这里的断言一律读 `kernel_meta` 的**实际行**，不看「函数没抛」。

判据由注册表的 `choices_from` 派生（`backends` / `models` 两类），因此本文件也按注册表
派生地断言：不属于这两类的字段，值里就算写着已消失的名字，也必须一字不动 —— 新增一条
「选项来自模型页」的字段时，它会自动落进这道清扫，不需要记得改这里。

临时脚本的边界读数（写测试前实测）：`'a, mem'` 整条删；`' mem'` 返回 0；`'mem ,'` 只
重写成 `'mem'`。
"""

from __future__ import annotations

import sqlite3

import pytest

from rolecard_agent.config import ModelBackend, Settings
from rolecard_agent.core import runtime_settings as rs
from rolecard_agent.storage.db import bootstrap, connect

_OWNER_PROVIDER = "https://api.siliconflow.cn/v1"


@pytest.fixture
def conn(tmp_path) -> sqlite3.Connection:
    """沿用既有 runtime_settings 测试的建库方式；库落在 `tmp_path`，不碰真实数据根。"""
    c = connect(tmp_path / "prune.db")
    bootstrap(c, enabled_domains=())
    yield c
    c.close()


def _seed_model(c: sqlite3.Connection, name: str = "sf", model: str = "Qwen3-8B") -> None:
    """插一条模型页的行（`name` = 后端名 / `model` = 模型列，两者刻意不同）。"""
    c.execute(
        "INSERT INTO model_provider (id, provider, base_url, api_key, sort_order) "
        "VALUES (?, 'siliconflow', ?, 'sk-x', 0)",
        (name, _OWNER_PROVIDER),
    )
    c.execute(
        "INSERT INTO model_backend (name, provider_id, model, sort_order) VALUES (?, ?, ?, 0)",
        (name, name, model),
    )
    c.commit()


def _delete_model(c: sqlite3.Connection, name: str) -> None:
    """模拟模型页删行（prune 的调用方在 `remove_model` 里删完行再清扫）。"""
    c.execute("DELETE FROM model_backend WHERE name = ?", (name,))
    c.commit()


def _key(field: str) -> str:
    return rs._PREFIX + field


def _raw(c: sqlite3.Connection, field: str) -> str | None:
    row = c.execute("SELECT value FROM kernel_meta WHERE key = ?", (_key(field),)).fetchone()
    return None if row is None else str(row["value"])


def _write_raw(c: sqlite3.Connection, field: str, value: str) -> None:
    """绕过 save_overrides 直接落一行：模拟历史库 / 手工 SQL 留下的覆盖。"""
    c.execute(
        "INSERT INTO kernel_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (_key(field), value),
    )
    c.commit()


def _env() -> Settings:
    """这台实例的 env 基线：只有 local，默认也是 local。"""
    return Settings(
        model_backends={
            "local": ModelBackend(
                provider="ollama", model="qwen2.5:7b", base_url="http://localhost:11434"
            )
        },
        model_default="local",
        model_fallbacks=[],
    )


# --------------------------------------------------------------------------- #
# 静默：悬空覆盖不报错，只在删掉之后才不再显示
# --------------------------------------------------------------------------- #


def test_dangling_backend_override_row_is_really_deleted(conn) -> None:
    """现场那起事故：模型页删了 siliconflow，运行环境仍显示「记忆用 siliconflow」。"""
    _seed_model(conn, name="sf")
    rs.save_overrides(conn, {"memory_extract_backend": "sf"})
    assert _raw(conn, "memory_extract_backend") == "sf"

    # 删行之前：覆盖生效。
    eff = rs.apply_overrides(_env(), rs.load_overrides(conn))
    assert eff.memory_extract_backend == "sf"

    _delete_model(conn, "sf")
    # **静默**的证据：指向已消失的后端时不报错，`backend_name` 悄悄落回默认。
    assert eff.backend_name("sf") == "local"

    assert rs.prune_dangling_model_overrides(conn) == 1
    # 断言的是"那行没了"，不是"函数没抛"。
    assert _raw(conn, "memory_extract_backend") is None
    assert "memory_extract_backend" not in rs.load_overrides(conn)
    assert rs.apply_overrides(_env(), rs.load_overrides(conn)).memory_extract_backend == ""


def test_surviving_backend_override_is_untouched(conn) -> None:
    _seed_model(conn, name="sf")
    rs.save_overrides(conn, {"memory_extract_backend": "sf"})
    assert rs.prune_dangling_model_overrides(conn) == 0
    assert _raw(conn, "memory_extract_backend") == "sf"


def test_padded_survivor_keeps_its_bytes_and_still_resolves(conn) -> None:
    """「一字不动」是字面意思：残留空白也照旧留着（load 那一侧本来就会 strip）。"""
    _seed_model(conn, name="sf")
    _write_raw(conn, "memory_extract_backend", " sf ")
    assert rs.prune_dangling_model_overrides(conn) == 0
    assert _raw(conn, "memory_extract_backend") == " sf "
    # 空白不影响解析：读回来是干净的键，`resolve` 不会因为空格而静默回落。
    assert rs.load_overrides(conn)["memory_extract_backend"] == "sf"


# --------------------------------------------------------------------------- #
# 名单类：只剔悬空成分，剔空了才整条删
# --------------------------------------------------------------------------- #


def test_models_list_drops_only_the_dangling_entries(conn) -> None:
    _seed_model(conn, name="vl", model="Qwen3-VL")
    _seed_model(conn, name="qwen", model="qwen2.5:7b")
    rs.save_overrides(conn, {"model_thinking_models": "Qwen3-VL,gone-model,qwen2.5:7b"})

    assert rs.prune_dangling_model_overrides(conn) == 1
    assert _raw(conn, "model_thinking_models") == "Qwen3-VL,qwen2.5:7b"


def test_models_list_pruned_to_nothing_deletes_the_row(conn) -> None:
    """剔空 ⇒ 整条删（回落 env），不是留一个空串覆盖。"""
    _seed_model(conn, name="vl", model="Qwen3-VL")
    rs.save_overrides(conn, {"model_thinking_models": "Qwen3-VL"})
    _delete_model(conn, "vl")

    assert rs.prune_dangling_model_overrides(conn) == 1
    assert _raw(conn, "model_thinking_models") is None
    assert "model_thinking_models" not in rs.load_overrides(conn)


def test_models_judgement_uses_the_model_column_not_the_row_name(conn) -> None:
    """判据是「模型名」，不是 `model_backend.name`：名单里写行名同样是悬空。"""
    _seed_model(conn, name="vl", model="Qwen3-VL")
    rs.save_overrides(conn, {"model_thinking_models": "Qwen3-VL,vl"})

    assert rs.prune_dangling_model_overrides(conn) == 1
    assert _raw(conn, "model_thinking_models") == "Qwen3-VL"


# --------------------------------------------------------------------------- #
# 不越界：没有这条覆盖 / 不属于这两类字段
# --------------------------------------------------------------------------- #


def test_missing_override_row_is_skipped_without_error(conn) -> None:
    """库里根本没有这条覆盖 ⇒ 跳过，不报错（也不写回任何行）。"""
    _seed_model(conn, name="sf")
    before = {
        str(r["key"]): str(r["value"]) for r in conn.execute("SELECT key, value FROM kernel_meta")
    }

    assert rs.prune_dangling_model_overrides(conn) == 0
    after = {
        str(r["key"]): str(r["value"]) for r in conn.execute("SELECT key, value FROM kernel_meta")
    }
    assert after == before
    assert "tool_epoch" in after  # 建库自带的行也照旧


def test_fields_not_backed_by_model_tables_are_never_touched(conn) -> None:
    """只碰 `choices_from` 为 `backends` / `models` 的两类 —— 按注册表逐条派生。"""
    _seed_model(conn, name="sf", model="Qwen3-VL")
    targets = {
        spec.field
        for spec in rs.RUNTIME_FIELDS
        if spec.choices_from in ("backends", "models") and spec.kind != "ro"
    }
    assert targets == {"memory_extract_backend", "model_thinking_models"}  # 现注册表就这两条

    written: dict[str, str] = {}
    for spec in rs.RUNTIME_FIELDS:
        if spec.field in targets:
            continue
        _write_raw(conn, spec.field, "gone-backend")
        written[spec.field] = "gone-backend"
    # 注册表外的键（字段已下线的老覆盖）同样不归它管。
    _write_raw(conn, "model_default", "gone-backend")

    assert rs.prune_dangling_model_overrides(conn) == 0
    for field, value in written.items():
        assert _raw(conn, field) == value, field
    assert _raw(conn, "model_default") == "gone-backend"


def test_read_only_rows_are_skipped_even_when_choices_come_from_backends(conn, monkeypatch) -> None:
    """`kind == "ro"` 那一臂：只读行不进在线修改，也就不该被清扫写库。"""
    spec = rs.FieldSpec(
        "memory_extract_backend",
        "MEMORY_EXTRACT_BACKEND",
        "ro",
        choices_from="backends",
    )
    monkeypatch.setattr(rs, "RUNTIME_FIELDS", (spec,))
    _write_raw(conn, "memory_extract_backend", "gone")

    assert rs.prune_dangling_model_overrides(conn) == 0
    assert _raw(conn, "memory_extract_backend") == "gone"


def test_choices_from_other_sources_are_skipped(conn, monkeypatch) -> None:
    """判据是 `choices_from` 的**取值**，不是"有没有 choices_from"：别的来源一律不碰。

    注册表眼下只有 `backends` / `models` 两种来源，所以这一臂只能靠替换注册表来钉 ——
    将来加一条「选项来自服务页」的字段，它必须**不**被这道模型页清扫顺手删掉。
    """
    specs = (
        rs.FieldSpec(
            "memory_extract_backend", "MEMORY_EXTRACT_BACKEND", "str", choices_from="services"
        ),
        rs.FieldSpec("model_thinking_models", "MODEL_THINKING_MODELS", "str"),
    )
    monkeypatch.setattr(rs, "RUNTIME_FIELDS", specs)
    _write_raw(conn, "memory_extract_backend", "gone-backend")
    _write_raw(conn, "model_thinking_models", "gone-model")

    assert rs.prune_dangling_model_overrides(conn) == 0
    assert _raw(conn, "memory_extract_backend") == "gone-backend"
    assert _raw(conn, "model_thinking_models") == "gone-model"


# --------------------------------------------------------------------------- #
# 返回值与事务口径
# --------------------------------------------------------------------------- #


def test_return_value_counts_pruned_rows_not_scanned_rows(conn) -> None:
    """返回的是**实际清掉的条数**：扫过但一字未改的行不计。"""
    _seed_model(conn, name="vl", model="Qwen3-VL")
    _write_raw(conn, "memory_extract_backend", "gone-backend")  # 悬空后端 ⇒ 整条删（计 1）
    _write_raw(conn, "model_thinking_models", "Qwen3-VL")  # 还在 ⇒ 扫到了但不动（计 0）
    _write_raw(conn, "web_search_backend", "off")  # 不是模型字段，连扫都不扫

    assert rs.prune_dangling_model_overrides(conn) == 1
    assert _raw(conn, "memory_extract_backend") is None
    assert _raw(conn, "model_thinking_models") == "Qwen3-VL"
    assert _raw(conn, "web_search_backend") == "off"


def test_prune_leaves_the_commit_to_its_caller(conn) -> None:
    """不收口：清扫与调用方的删除共用一个事务，回滚就把覆盖一起还原。"""
    _seed_model(conn, name="sf")
    rs.save_overrides(conn, {"memory_extract_backend": "sf"})
    _delete_model(conn, "sf")

    assert rs.prune_dangling_model_overrides(conn) == 1
    assert _raw(conn, "memory_extract_backend") is None
    conn.rollback()
    assert _raw(conn, "memory_extract_backend") == "sf"
