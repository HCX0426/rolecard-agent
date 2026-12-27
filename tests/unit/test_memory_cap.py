"""记忆的容量判据、合并正文与命中记账：直接调函数的用例。

`test_memory.py` 覆盖的是**走写入路径**时的行为（`add_item` 顺手淘汰、注入顺手记账），
那几处只断言了"桶没越过上限""命中的那几条涨了"，没钉住判据本身：等于上限删不删、
删的是哪一条、删完计数是不是真降了。这三件事都住在 `enforce_cap` / `merged_text` /
`mark_hits` 里，而它们决定"存进去的东西还在不在" —— 写错了是**静默删数据**，用户看不见。

夹具直接复用 `test_memory.py` 那套（`conn` 来自 `tests/conftest.py`：`tmp_path` 里拷一份
模板库），不另造第二套建库方式。
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

import pytest

from rolecard_agent.core.memory import (
    GLOBAL_BUCKET,
    MAX_ITEM_CHARS,
    enforce_cap,
    get_item,
    list_items,
    mark_hits,
    merged_text,
    set_importance,
    set_pinned,
)
from rolecard_agent.storage import db as storage_db
from tests.unit.test_memory import ME, _backdate

# 容量用例要摆 201 条，走一次真实写入路径太慢；上限本身是模块常量（模块文档明说
# "写死不做成配置：多一个旋钮就多一条要测、会被误配的路径"），所以这里**临时压低上限**
# 来摆边界 —— 被测的仍是 `enforce_cap` 里那几行判据，只是数小一点。
CAP = 5


def _seed(conn, *facts: str, bucket: str = GLOBAL_BUCKET) -> list[int]:
    """直接 INSERT 摆出**超限**的局面，绕过 `add_item`。

    为什么不复用 `test_memory.py` 的 `_seed`：那条走 `add_item`，而 `add_item` 结尾就会
    `enforce_cap`（写入路径上顺手淘汰，正是 `test_cap_retires_the_weakest_without_deleting`
    覆盖的行为）—— 于是每插一条桶就被压回上限，**永远摆不出"超了 N 条"的初始状态**，
    被测函数拿到的永远是"已经合规"的桶。直接写库只是"摆出这个局面"，不是给生产代码开
    测试后门：uid 是 NOT NULL，这里照 `add_item` 的写法补一个 uuid4。

    其余字段（importance / pinned / category / created_at）走库默认值，与 `add_item` 一致。
    """
    ids: list[int] = []
    for text in facts:
        cur = conn.execute(
            "INSERT INTO role_memory_item"
            " (role_id, user_id, uid, text, source, importance, category)"
            " VALUES (?, ?, ?, ?, 'manual', 1, 'longterm')",
            (bucket, ME, uuid.uuid4().hex, text),
        )
        ids.append(int(cur.lastrowid))
    conn.commit()
    return ids


@pytest.fixture
def cap(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr("rolecard_agent.core.memory.MAX_ITEMS_PER_BUCKET", CAP)
    return CAP


def _active_ids(conn, bucket: str = GLOBAL_BUCKET) -> set[int]:
    return {int(i["id"]) for i in list_items(conn, user_id=ME, bucket=bucket)}


def _count_rows(conn, bucket: str = GLOBAL_BUCKET) -> int:
    """表里还剩几行 —— "退役只写标记不删行"的直接读数（`list_items` 的两种口径都不够）。"""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM role_memory_item WHERE role_id = ? AND user_id = ?",
        (bucket, ME),
    ).fetchone()
    return int(row["n"])


def _hit_rows(conn, ids: list[int]) -> list[tuple[int, object]]:
    rows = [
        conn.execute(
            "SELECT hit_count, last_hit_at FROM role_memory_item WHERE id = ?", (i,)
        ).fetchone()
        for i in ids
    ]
    return [(int(r["hit_count"]), r["last_hit_at"]) for r in rows]


# ------------------------------------------------------------------ enforce_cap


def test_cap_under_limit_retires_nothing(conn, cap: int) -> None:
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap - 1)))
    assert enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET) == []
    assert _active_ids(conn) == set(ids), "没超上限却删了条目"
    assert _count_rows(conn) == cap - 1, "行被物理删了（退役 ≠ 删除）"
    # 边界改成 `<` 时这里返回 `[0:-1]`（负切片）—— 退役条数变成 0 而不是炸，所以
    # 上面三条断言都还是绿的；把"不许有任何行被写 invalidated_at"单列一条才抓得住。
    stamped = conn.execute(
        "SELECT COUNT(*) AS n FROM role_memory_item WHERE invalidated_at IS NOT NULL"
    ).fetchone()["n"]
    assert stamped == 0, f"没超上限却退役了 {stamped} 条"


def test_cap_exactly_at_limit_retires_nothing(conn, cap: int) -> None:
    """边界：**等于**上限不是超过 —— 判据是 `len(active) <= MAX`，写成 `<` 就会
    在刚好装满时白删一条（用户什么都没做，最旧的那条就没了）。
    """
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap)))
    assert len(_active_ids(conn)) == cap
    assert enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET) == []
    assert _active_ids(conn) == set(ids)


def test_cap_over_by_one_retires_exactly_one(conn, cap: int) -> None:
    """超 1 条只删 1 条：退役条数 = `len(active) - MAX`，多删一条就是数据丢失。"""
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)
    assert len(retired) == 1
    assert len(_active_ids(conn)) == cap
    assert set(retired) <= set(ids)


def test_cap_retires_the_weakest_by_score_not_the_oldest(conn, cap: int) -> None:
    """删哪一条：**打分最低的**，不是最旧的。

    实现是 `sorted(active, key=(_score, id))` 取前 N（`_score` = 近因 0.35 + 频次 0.30
    + 显著性 0.35，见 `core/memory/__init__.py:_score`）。

    摆法：六条**同龄**（都挪到 10 天前，近因与显著性因此全打平），只让 **id 最小的那条**
    频次拉满（24 次 = `HIT_CEIL` 饱和）。这时分数只差在频次上：最旧的那条最不该走，
    真正的弱者是同分的其余几条里 id 最小的那个。
    若判据退化成 `ORDER BY created_at` / `ORDER BY id`，走的就会是最旧的这条 —— 红。
    """
    (oldest_but_hot, weak, third, fourth, fifth, sixth) = _seed(
        conn, *(f"事实 {i}" for i in range(cap + 1))
    )
    for item_id in (oldest_but_hot, weak, third, fourth, fifth, sixth):
        _backdate(conn, item_id, days=10)
    _backdate(conn, oldest_but_hot, days=10, hits=24)  # 最旧 + 频次饱和，分数最高

    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)

    assert oldest_but_hot not in retired, "把最旧但最常用的那条淘汰了 —— 判据退化成了纯 FIFO"
    assert retired == [weak], "同分时应按 id 升序（最早写入的先走）"
    assert _active_ids(conn) == {oldest_but_hot, third, fourth, fifth, sixth}


def test_cap_retires_the_stalest_when_ages_differ(conn, cap: int) -> None:
    """反向那一半：年龄真的拉开时，最旧的那条就该走 —— 证明近因权重确实在起作用，
    不是"永远删 id 最小的"。
    """
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    _backdate(conn, ids[2], days=500)
    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)
    assert retired == [ids[2]]


def test_cap_importance_outranks_age(conn, cap: int) -> None:
    """显著性那一维也真的参与：一条老 20 天但标成要紧的（importance=2，权重 0.35）
    不该输给今天写的常规档 —— 若判据只看 `created_at`，这条会反过来。
    """
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    _backdate(conn, ids[0], days=20)  # 近因掉到 0.5^0.67≈0.63，显著性补到 1.0 反超
    set_importance(conn, user_id=ME, item_id=ids[0], importance=2)
    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)
    assert retired == [ids[1]], "同分时按 id 升序，最该走的是紧接着的那条"


def test_cap_on_empty_bucket_is_a_noop(conn, cap: int) -> None:
    assert enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET) == []
    assert _count_rows(conn) == 0


def test_cap_retirement_actually_lowers_the_count(conn, cap: int) -> None:
    """返回了退役 id、桶里条数却没降，等于容量判据空转 ——
    这时桶会一直涨，直到某天撑爆。这里同时钉住**行还在**（退役 ≠ 物理删，不变式 15）。
    """
    _seed(conn, *(f"事实 {i}" for i in range(cap + 2)))
    assert len(_active_ids(conn)) == cap + 2

    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)

    assert len(retired) == 2
    assert len(_active_ids(conn)) == cap, "返回了退役 id，active 计数却没降"
    assert _count_rows(conn) == cap + 2, "退役变成了物理删除，整理错了就回不来"
    for item_id in retired:
        row = get_item(conn, item_id, user_id=ME)
        assert row is not None and row["invalidated_at"]


def test_cap_leaves_pinned_items_out_of_the_budget(conn, cap: int) -> None:
    """钉住的不进淘汰池，也**不占配额**：判据在过滤掉 pinned 之后比 —— 所以 1 条钉住
    + 正好上限条普通条目时，一条都不该走。
    """
    ids = _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    set_pinned(conn, user_id=ME, item_id=ids[0], pinned=True)
    assert enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET) == []
    assert _active_ids(conn) == set(ids)


def test_cap_only_touches_the_named_bucket(conn, cap: int) -> None:
    """淘汰按桶算：另一个桶就算塞满也不受影响（全局桶与角色桶互不串）。"""
    other = "elsie"
    _seed(conn, *(f"别的桶 {i}" for i in range(cap + 1)), bucket=other)
    _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    retired = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)
    assert len(retired) == 1
    assert len(list_items(conn, user_id=ME, bucket=other)) == cap + 1


def test_cap_is_idempotent_on_a_second_call(conn, cap: int) -> None:
    """压回上限后再跑一次不该再删 —— 否则每次读都顺手多删一条。"""
    _seed(conn, *(f"事实 {i}" for i in range(cap + 1)))
    first = enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET)
    assert len(first) == 1
    assert enforce_cap(conn, user_id=ME, bucket=GLOBAL_BUCKET) == []
    assert len(_active_ids(conn)) == cap


# ------------------------------------------------------------------ merged_text


def test_merged_text_with_one_side_empty_keeps_the_other() -> None:
    """空的那一侧：兜底是"保持原样"，不是拼出一个分号残句。

    `merged_text` 收的是两个 item 字典，所以"空列表"在这里的形状就是 `text` 为空串。
    两条正文相同时同理（重复插入已经去重，但合并入口是用户手点的）。
    """
    keep = {"text": "用户住在杭州"}
    assert merged_text(keep, {"text": ""}) == "用户住在杭州"
    assert merged_text(keep, {"text": "   "}) == "用户住在杭州"
    assert merged_text({"text": ""}, {"text": ""}) == ""
    assert merged_text(keep, {"text": "用户住在杭州"}) == "用户住在杭州"


def test_merged_text_joins_two_facts_with_a_fullwidth_semicolon() -> None:
    """分隔符是中文分号 `；`（不是空格、不是 `,`）：合并句读起来得是一句话。
    顺序 = (keep, drop)，留下的那条在前。
    """
    assert merged_text({"text": "用户住在杭州"}, {"text": "养了一只猫"}) == (
        "用户住在杭州；养了一只猫"
    )
    assert merged_text({"text": "养了一只猫"}, {"text": "用户住在杭州"}) == (
        "养了一只猫；用户住在杭州"
    )


def test_merged_text_strips_both_sides() -> None:
    """两侧首尾空白要掐掉，否则拼出 `； 养了一只猫`、或者开头多一个空格。"""
    assert merged_text({"text": "  甲  "}, {"text": "  乙\n"}) == "甲；乙"


def test_merged_text_does_not_mangle_inner_newlines_or_punctuation() -> None:
    """内容里有换行/制表/特殊字符时不被破坏：只掐**首尾**空白，句中的换行原样留着。

    （`merge_items` 那边会 `split()` 把整句压成一行 —— 那是写库那一步的口径，
    本函数的契约只是"拼起来、掐掉两侧空白"，两者不该混。）
    """
    merged = merged_text({"text": "第一行\n第二行"}, {"text": '带 "引号" 与 \\ 反斜杠\t'})
    assert merged == '第一行\n第二行；带 "引号" 与 \\ 反斜杠'


def test_merged_text_is_clipped_to_the_item_limit() -> None:
    """合并句受 `MAX_ITEM_CHARS` 约束（存储层一条事实的上限），超了是截断不是报错 ——
    不截的话合并能把一条 200 字的条目顶成 400 字，绕过所有写入口的归一。"""
    long_a = "甲" * (MAX_ITEM_CHARS - 10)
    long_b = "乙" * (MAX_ITEM_CHARS - 10)
    merged = merged_text({"text": long_a}, {"text": long_b})
    assert len(merged) == MAX_ITEM_CHARS
    assert merged.startswith(long_a), "截断该砍尾巴，不该砍掉前半句"


# ------------------------------------------------------------------ mark_hits


def test_mark_hits_on_an_empty_list_is_a_noop(tmp_path: Path, template_db: Path) -> None:
    """空批直接返回：既不记账，也**不提交**。

    只断言"没记账"是不够的 —— `id IN ()` 在 SQLite 里是合法语法，于是"去掉早退"这个
    改法一条账都不会记，却会白落一次盘；`test_mark_hits_is_one_transaction` 已经证了
    有内容时只提交一次，这里补的是**没内容时零次**。

    同样走 `ThreadLocalConnection`：裸 `sqlite3.Connection` 的 commit 是只读属性。
    """
    db_path = tmp_path / "mark-hits-empty.db"
    shutil.copyfile(template_db, db_path)
    conn = storage_db.connect_threadlocal(db_path)
    try:
        ids = _seed(conn, "一条")
        commits: list[int] = []
        real_commit = conn.commit  # 绑定原方法对象：替换后再读 `conn.commit` 是计数器自己

        def counting_commit() -> None:
            commits.append(1)
            real_commit()

        conn.commit = counting_commit  # type: ignore[method-assign]
        mark_hits(conn, user_id=ME, item_ids=[])
        assert commits == [], "空批也提交了一次"
        assert _hit_rows(conn, ids) == [(0, None)]
    finally:
        conn.close()


def test_mark_hits_increments_each_named_id(conn) -> None:
    """一次事务记完一批：点名的每一条 +1，并写上 `last_hit_at`（退役排序的近因锚点）。"""
    (a, b, c) = _seed(conn, "甲", "乙", "丙")
    mark_hits(conn, user_id=ME, item_ids=[a, c])
    hits = dict(zip([a, b, c], _hit_rows(conn, [a, b, c]), strict=True))
    assert hits[a][0] == 1 and hits[a][1] is not None
    assert hits[c][0] == 1 and hits[c][1] is not None
    assert hits[b] == (0, None), "没点名的条目被顺手记账了"


def test_mark_hits_accumulates_across_calls(conn) -> None:
    """**累加**不是幂等：`hit_count + 1` 是"被注入过几次"的计数，同一批调两次就是 +2
    （同一轮里不会重复记账，所以这不会虚高；但把它写成 `= 1` 就会让频次永远停在 1）。
    """
    ids = _seed(conn, "甲")
    for _ in range(3):
        mark_hits(conn, user_id=ME, item_ids=ids)
    assert _hit_rows(conn, ids)[0][0] == 3


def test_mark_hits_ignores_unknown_ids(conn) -> None:
    """不存在的 id 不报错、也不影响同批里存在的那些（注入路径上不该因为一条被删了就 500）。"""
    ids = _seed(conn, "甲")
    mark_hits(conn, user_id=ME, item_ids=[ids[0], 999_999])
    assert _hit_rows(conn, ids)[0][0] == 1
    assert _count_rows(conn) == 1, "传进来的野 id 被当条目插进去了"


def test_mark_hits_will_not_cross_users(conn) -> None:
    """`WHERE ... AND user_id = ?`：别人的 id 混进来不该替别人记一笔命中。"""
    ids = _seed(conn, "甲")
    mark_hits(conn, user_id="somebody-else", item_ids=ids)
    assert _hit_rows(conn, ids)[0][0] == 0
    assert _hit_rows(conn, ids)[0][1] is None, "跨用户时连 last_hit_at 也被写了"


def test_mark_hits_is_one_transaction(tmp_path: Path, template_db: Path) -> None:
    """一批命中**只提交一次**（从前逐条 `mark_hit` = 一轮 8 次 fsync 排在首 token 前）。
    这条是 `mark_hits` 存在的理由本身，不钉住的话它退化成"包了一层 for 循环"。

    走真的 `ThreadLocalConnection` 而不是 `conn` 夹具：裸 `sqlite3.Connection` 的 commit
    是只读属性，替换不进去；而这种连接也正是端点手里那种（与 `test_replace_from_text_is_a
    _single_commit` 同一套理由）。
    """
    db_path = tmp_path / "mark-hits-single-commit.db"
    shutil.copyfile(template_db, db_path)
    conn = storage_db.connect_threadlocal(db_path)
    try:
        ids = _seed(conn, *(f"事实 {i}" for i in range(4)))
        commits: list[int] = []
        real_commit = conn.commit  # 绑定原方法对象：替换后再读 `conn.commit` 是计数器自己

        def counting_commit() -> None:
            commits.append(1)
            real_commit()

        conn.commit = counting_commit  # type: ignore[method-assign]
        mark_hits(conn, user_id=ME, item_ids=ids)
        assert len(commits) == 1, f"一批 {len(ids)} 条提交了 {len(commits)} 次"
    finally:
        conn.close()
