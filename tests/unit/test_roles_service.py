"""Role card CRUD, built-in protection, and whitelist semantics.  Traceability: US-1, US-2, US-8."""

from __future__ import annotations

import sqlite3

import pytest

from rolecard_agent.base.identity import DEFAULT_USER_ID
from rolecard_agent.domains.registry import domain_seed_roles
from rolecard_agent.roles.models import (
    RoleCardCreate,
    RoleCardUpdate,
)
from rolecard_agent.roles.service import (
    BuiltinRoleProtected,
    RoleAlreadyExists,
    RoleCards,
    RoleCardService,
    RoleNotFound,
)

ME = DEFAULT_USER_ID  # 这台实例的主人在测试里的名字（M2b 之后每次读写都要说清为谁）


def cards(store: RoleCardService) -> RoleCards:
    """测试里"本机主人眼里的那些卡"的简写（M2a 之后每次读写都得说清为谁）。"""
    return store.scoped(DEFAULT_USER_ID)


def _new(role_id: str = "custom", **overrides: object) -> RoleCardCreate:
    payload = {
        "role_id": role_id,
        "role_name": "自定义角色",
        "system_prompt": "只做一件事。",
        "temperature": 0.5,
        "tool_whitelist": ["list_roles"],
    }
    payload.update(overrides)
    return RoleCardCreate(**payload)


def test_seeded_roles_are_listed_builtin_first(roles: RoleCardService) -> None:
    listed = cards(roles).list_roles()
    # 通用助手（内置）恒在首位；`note_keeper` 是本 fixture 自建的自定义卡（is_builtin=0）。
    # 出厂**不再带任何域角色**（2026-11-07 域包物理删除），所以"非内置"那份只能是夹具建的。
    assert listed[0].role_id == "general_assistant" and listed[0].is_builtin
    assert any(r.role_id == "note_keeper" and not r.is_builtin for r in listed)
    keeper = cards(roles).get("note_keeper")
    assert keeper.temperature == 0.7


def test_seeding_is_idempotent(roles: RoleCardService) -> None:
    before = len(cards(roles).list_roles())
    roles.seed_builtins(user_id=ME)
    roles.seed_builtins(user_id=ME)
    assert len(cards(roles).list_roles()) == before


def test_create_and_get(roles: RoleCardService) -> None:
    created = cards(roles).create(_new("analyst"))
    assert created.role_id == "analyst"
    assert created.is_builtin is False
    assert cards(roles).get("analyst").role_name == "自定义角色"


def test_duplicate_create_is_rejected(roles: RoleCardService) -> None:
    cards(roles).create(_new("analyst"))
    with pytest.raises(RoleAlreadyExists):
        cards(roles).create(_new("analyst"))


def test_missing_role_raises(roles: RoleCardService) -> None:
    with pytest.raises(RoleNotFound):
        cards(roles).get("nope")


def test_update_touches_only_the_provided_fields(roles: RoleCardService) -> None:
    cards(roles).create(_new("analyst", description="原始说明"))
    updated = cards(roles).update("analyst", RoleCardUpdate(temperature=0.9))
    assert updated.temperature == 0.9
    assert updated.description == "原始说明"  # untouched
    assert updated.system_prompt == "只做一件事。"


def test_update_with_nothing_to_do_is_a_noop(roles: RoleCardService) -> None:
    cards(roles).create(_new("analyst"))
    assert cards(roles).update("analyst", RoleCardUpdate()).role_id == "analyst"


def test_update_missing_role_raises(roles: RoleCardService) -> None:
    with pytest.raises(RoleNotFound):
        cards(roles).update("nope", RoleCardUpdate(role_name="x"))


def test_whitelist_none_and_empty_round_trip_distinctly(roles: RoleCardService) -> None:
    """`None` = every enabled tool, `[]` = none. Confusing the two is a silent privilege
    escalation, so both directions are asserted."""
    cards(roles).create(_new("all_tools", tool_whitelist=None))
    cards(roles).create(_new("no_tools", tool_whitelist=[]))
    assert cards(roles).get("all_tools").tool_whitelist is None
    assert cards(roles).get("no_tools").tool_whitelist == []


def test_builtin_role_cannot_be_deleted(roles: RoleCardService) -> None:
    # 内置只剩「通用助手」；域种子角色（档案管理员）类型是自定义，可删除。
    # 开机不播种域角色（默认常驻只有通用助手）；本 fixture 的卡是测试自己建的，
    # 显式 seed_domain_roles 只代表"显式调用"的语义：缺失才补插。
    with pytest.raises(BuiltinRoleProtected):
        cards(roles).delete("general_assistant")
    assert cards(roles).exists("general_assistant")
    cards(roles).delete("note_keeper")
    assert not cards(roles).exists("note_keeper")
    # 显式再播种：缺失才补插，且不会复活为内置（这是"显式调用"的语义）。
    roles.seed_domain_roles(domain_seed_roles(), user_id=ME)
    assert not cards(roles).exists("note_keeper"), "出厂域空集 ⇒ 显式播种补不回任何域角色"


def test_custom_role_can_be_deleted(roles: RoleCardService) -> None:
    cards(roles).create(_new("temp"))
    cards(roles).delete("temp")
    assert cards(roles).exists("temp") is False
    with pytest.raises(RoleNotFound):
        cards(roles).delete("temp")


def test_role_id_must_be_lowercase(roles: RoleCardService) -> None:
    with pytest.raises(ValueError):
        _new("BadId")


def test_switch_role_keeps_history_and_audits(
    roles: RoleCardService, conn: sqlite3.Connection
) -> None:
    """Switching changes the pointer only - messages are never touched.  US-1 / US-3.

    The checkpoint table is not even referenced here, which is the point: role switching is a
    one-column update on `session_thread`.

    两边都按 `thread-1` 的**主人**来（conftest 把这条线程种给 "u1"）：M2a 之后
    `set_thread_role` 既要求目标卡在他可见范围内、也只允许改他自己那条线程 —— 用别人的
    身份来换角色现在就是 `RoleNotFound`，那是这条判据在工作，不是用例写坏了。
    """
    roles.scoped("u1").create(_new("analyst"))
    assert roles.current_thread_role("thread-1") == "note_keeper"

    roles.set_thread_role("thread-1", "analyst", user_id="u1", actor="tester")
    assert roles.current_thread_role("thread-1") == "analyst"
    audit = conn.execute("SELECT actor, action, target FROM audit_log").fetchall()
    assert [tuple(r) for r in audit] == [("tester", "switch_role", "thread-1")]


def test_switch_to_unknown_role_leaves_the_thread_alone(roles: RoleCardService) -> None:
    with pytest.raises(RoleNotFound):
        roles.set_thread_role("thread-1", "nope", user_id=ME)
    assert roles.current_thread_role("thread-1") == "note_keeper"


def test_switch_on_unknown_thread_raises(roles: RoleCardService) -> None:
    with pytest.raises(RoleNotFound):
        roles.set_thread_role("ghost-thread", "note_keeper", user_id=ME)


# ------------------------------------------------------------------------ knowledge scopes
#
# 检索授权就是知识作用域 —— 它必须原样穿过 JSON 往返。
# （原左侧还有"范例穿过 JSON 往返"一组判据：范例通道 2026-11-06 整条删除，
# 判据随功能一起退役，不是阈值放水。）


def test_custom_role_ships_with_a_scope(roles: RoleCardService) -> None:
    role = cards(roles).get("note_keeper")
    assert role.knowledge_scopes == ["notes"]


def test_knowledge_scopes_round_trip(roles: RoleCardService) -> None:
    cards(roles).create(_new("reader", knowledge_scopes=["notes", "guidelines"]))
    assert cards(roles).get("reader").knowledge_scopes == ["notes", "guidelines"]


def test_bad_scope_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="invalid knowledge scope"):
        _new("badscope", knowledge_scopes=["Health Reports"])


def test_deleting_a_role_takes_her_own_state_with_it(
    conn: sqlite3.Connection, roles: RoleCardService
) -> None:
    """R26-08：删角色要连**她自己的**记忆与主动状态一起删，但不动用户的会话。

    从前这里只删 `role_card` 一行，于是同名重建一张卡就把旧记忆原样复活 ——
    用户读到的是"我删掉的角色还记得我从没说过的事"。
    """
    from rolecard_agent.core.memory import add_item
    from rolecard_agent.core.proactive.proactive_state import get_state, save_state

    cards(roles).create(_new("ghost"))
    add_item(conn, user_id=ME, bucket="ghost", text="用户下周要体检")
    st = get_state(conn, "ghost", user_id=ME)
    st.affinity = 3.0
    save_state(conn, st, user_id=ME)
    assert get_state(conn, "ghost", user_id=ME).affinity == 3.0

    cards(roles).delete("ghost")

    gone = conn.execute("SELECT COUNT(*) c FROM role_card WHERE role_id='ghost'").fetchone()["c"]
    assert gone == 0
    assert (
        conn.execute("SELECT COUNT(*) c FROM role_memory_item WHERE role_id='ghost'").fetchone()[
            "c"
        ]
        == 0
    ), "记忆跟着角色走"
    assert (
        conn.execute(
            "SELECT COUNT(*) c FROM role_proactive_state WHERE role_id='ghost'"
        ).fetchone()["c"]
        == 0
    ), "关系数值跟着角色走"

    # 同名重建：必须是一张干净的卡，不该继承任何旧状态
    cards(roles).create(_new("ghost", system_prompt="全新设定。"))
    fresh = get_state(conn, "ghost", user_id=ME)
    assert fresh.affinity == 0.0 and fresh.open_threads == ()
    assert (
        conn.execute("SELECT COUNT(*) c FROM role_memory_item WHERE role_id='ghost'").fetchone()[
            "c"
        ]
        == 0
    )


def test_deleting_a_role_keeps_the_users_conversation(
    conn: sqlite3.Connection, roles: RoleCardService
) -> None:
    """删角色销毁的是那个角色，**不是用户聊过的历史**（与"卸载不删数据"同一条理由）。"""
    cards(roles).create(_new("todelete"))
    # 用 conftest 已经种好的 tenant/user（'t1'/'u1'）—— 外键是真开的，自己拼一份
    # 假租户只会先撞 FK。
    conn.execute(
        "INSERT INTO session_thread (thread_id, user_id, current_role_id, title)"
        " VALUES ('s_x', 'u1', 'todelete', '和她要聊的事')"
    )
    conn.commit()

    cards(roles).delete("todelete")

    row = conn.execute(
        "SELECT current_role_id FROM session_thread WHERE thread_id='s_x'"
    ).fetchone()
    assert row is not None, "会话与历史必须原样留着"
    assert row["current_role_id"] == "todelete"


def test_pet_pack_round_trips_and_empty_means_follow_default(roles: RoleCardService) -> None:
    """桌宠形象包：新建时是**空串**（不是 None），改了读得回，传空串是"回到跟随默认"。

    为什么单独钉空串这一格：`RoleCardUpdate` 的语义是"没提供的键不动"，所以
    "清空回默认"必须能靠显式传 `""` 表达出来 —— 少这一条，界面上那个"跟随默认包"
    的选项就是个按下去没反应的按钮。
    """
    created = cards(roles).create(_new("analyst"))
    assert created.pet_pack == ""
    assert cards(roles).update("analyst", RoleCardUpdate(pet_pack="mint")).pet_pack == "mint"
    assert cards(roles).get("analyst").pet_pack == "mint"
    assert cards(roles).update("analyst", RoleCardUpdate(pet_pack="")).pet_pack == ""
    # 没提这个键 ⇒ 不动（与上面那条成对，缺一半就说明语义被写歪了）。
    cards(roles).update("analyst", RoleCardUpdate(pet_pack="rose"))
    assert cards(roles).update("analyst", RoleCardUpdate(role_name="改名")).pet_pack == "rose"


@pytest.mark.parametrize("bad", ["../sqlite", "Mint", "a/b", "x" * 70])
def test_pet_pack_rejects_path_shaped_names(roles: RoleCardService, bad: str) -> None:
    """包名不许变成一条路径 —— 素材扫描那一边也各校验一次（两处都要，少一处另一边就是装饰）。"""
    with pytest.raises(ValueError):
        _new("analyst", pet_pack=bad)


def test_role_card_field_checks_reject_bad_shapes() -> None:
    """角色卡那几个带形状校验的字段：坏值必须当场拒绝，而不是存进去以后再炸。

    这几条是**用户手打**的输入（资料页那几格），校验在模型层：
      * `workspace_dir` 只收绝对路径 —— 相对路径按启动目录解析，"这个角色能用哪个目录"
        会取决于它从哪儿起来，那不是授权边界是巧合（见 `_check_workspace_dir`）；
      * `accent` 只收 hex（界面给的是取色器，粘贴错值要当场说清）；
      * `greeting_at` 只收 `HH:MM`。
    """
    with pytest.raises(ValueError, match="绝对路径"):
        _new("analyst", workspace_dir="relative/dir")
    with pytest.raises(ValueError, match="hex"):
        _new("analyst", accent="blue")
    with pytest.raises(ValueError, match="HH:MM"):
        _new("analyst", greeting_at="9点")
    # 合法的归一：hex 存小写；空白工作区与空串同义（跟随全局），不报错。
    assert _new("analyst", accent="#4F6BED").accent == "#4f6bed"
    assert _new("analyst", workspace_dir="   ").workspace_dir is None
