"""`storage/db.py` 里那四台"删数据前后"的机械 + 一格标识符引用（2026-12-27 补）。

为什么单开一份：这四台机械在 `tests/` 里**一条直接用例都没有**（AST 实测：
`dump_rows_to_jsonl` / `trim_backups` / `quote_ident` / `ThreadLocalConnection.cursor`
零引用；`dump_before_delete` 只有 `test_session_delete_backup.py:99` 那次
`threads.dump_before_delete` 的同名属性读取 —— 它取的是模块属性去包一层 spy，判的是
"哪几张表被备过"，不是这台机械自己的契约）。而它们全是"写错了没人当场发现"的类型：

  * `dump_rows_to_jsonl` 是**删数据前的导出**：写错了，备份是个空壳而人以为有备份；
  * `trim_backups` 是**备份轮转**：写错了要么永不清理，要么把唯一那份备份删掉；
  * `quote_ident` 是标识符引用，也是 SQL 注入面；
  * `cursor` 是连接上的游标工厂，错拿了别人的连接就会看见另一个事务的世界。

判据一律钉"拿回来能不能还原"与"删之前那一行到底在不在文件里"，不钉"函数没抛异常"。
"""

from __future__ import annotations

import base64
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from rolecard_agent.storage.db import (
    RETENTION_BACKUP_KEEP,
    ThreadLocalConnection,
    bootstrap,
    connect,
    dump_before_delete,
    dump_rows_to_jsonl,
    quote_ident,
    table_columns,
    trim_backups,
)


def _db(tmp_path: Path) -> sqlite3.Connection:
    """一个真 bootstrap 过的临时库（与 `test_retention_backup.py` 同一套夹具口径）。"""
    conn = connect(tmp_path / "app.db")
    bootstrap(conn, enabled_domains=())
    return conn


def _audit(conn: sqlite3.Connection, *, days_old: int) -> int:
    cur = conn.execute(
        "INSERT INTO audit_log (ts, actor, action, target, detail_json) "
        "VALUES (datetime('now', ?), 'user', 'tool.call', ?, ?)",
        (f"-{days_old} days", "目标/一", '{"note": "中文载荷"}'),
    )
    conn.commit()
    assert cur.lastrowid is not None
    return int(cur.lastrowid)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _unpack(record: dict[str, Any]) -> dict[str, Any]:
    """把 JSONL 里的一格还原成库里的值（blob 走 `__base64__` 包，其余原样）。"""
    return {
        key: base64.b64decode(value["__base64__"])
        if isinstance(value, dict) and set(value) == {"__base64__"}
        else value
        for key, value in record.items()
    }


# -- dump_rows_to_jsonl：备份必须真的读得回来 ------------------------------------------


def test_dump_rows_to_jsonl_writes_every_column_and_reads_back(tmp_path: Path) -> None:
    """逐列无损往返：数字/中文/NULL/blob 四类格子拿回来必须与库里**逐值相等**。

    为什么不是"文件存在且非空"：备份的全部意义是"删错了还能拿回原样"。blob 若按
    `str()` 落盘，拿回来的是一段 `"b'\\x00...'"` 文本 —— 文件在、行数对、内容不可用，
    正是这一格要挡的形状。
    """
    conn = _db(tmp_path)
    conn.execute(
        "CREATE TABLE probe (id INTEGER PRIMARY KEY, name TEXT, blob BLOB, flag INTEGER, note TEXT)"
    )
    blob = bytes(range(256))
    conn.execute(
        "INSERT INTO probe (id, name, blob, flag, note) VALUES (?, ?, ?, ?, ?)",
        (1, "中文名字", blob, 7, None),
    )
    conn.commit()
    rows = conn.execute("SELECT * FROM probe").fetchall()
    out = tmp_path / "backups" / "probe-20260101-000000.jsonl"

    written = dump_rows_to_jsonl(out, rows)

    assert written == 1
    raw = out.read_text(encoding="utf-8")
    assert "中文名字" in raw, "ensure_ascii=False 掉了：备份里成了转义码，人眼读不出是谁"
    assert raw.endswith("\n") and len(raw.splitlines()) == 1, "一行一条记录，不是一整段 JSON"
    back = _unpack(_read_jsonl(out)[0])
    assert back == dict(rows[0]), f"往返不一致：{back}"
    assert back["blob"] == blob and back["note"] is None
    conn.close()


def test_dump_rows_to_jsonl_appends_and_zero_rows_touches_nothing(tmp_path: Path) -> None:
    """追加语义 + 0 行不落文件：两批同轮备份要并进同一份文件，空批次不许刷出空文件。"""
    conn = _db(tmp_path)
    first = _audit(conn, days_old=500)
    second = _audit(conn, days_old=400)
    out = tmp_path / "backups" / "audit_log-20260101-000000.jsonl"

    rows = conn.execute("SELECT * FROM audit_log ORDER BY id").fetchall()
    assert dump_rows_to_jsonl(out, rows[:1]) == 1
    assert dump_rows_to_jsonl(out, rows[1:]) == 1

    assert [r["id"] for r in _read_jsonl(out)] == [first, second]

    empty = tmp_path / "nowhere" / "audit_log-20260101-000001.jsonl"
    assert dump_rows_to_jsonl(empty, []) == 0
    assert not empty.exists() and not empty.parent.exists(), "0 行却碰了文件系统"
    conn.close()


def test_dump_rows_to_jsonl_notice_reaches_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """给了 `notice` 就要出声：静默写一份没人知道存在的备份，等价于没有备份。"""
    conn = _db(tmp_path)
    _audit(conn, days_old=1)
    rows = conn.execute("SELECT * FROM audit_log").fetchall()

    dump_rows_to_jsonl(tmp_path / "b" / "x.jsonl", rows, notice="[retention] 先落备份")
    assert "[retention] 先落备份" in capsys.readouterr().err

    dump_rows_to_jsonl(tmp_path / "b" / "y.jsonl", rows)
    assert capsys.readouterr().err == "", "没给 notice 就不许自己加话"
    conn.close()


# -- trim_backups：保留策略 -------------------------------------------------------------


def test_trim_backups_keeps_the_newest_n_per_table(tmp_path: Path) -> None:
    """保留策略（以实现为准）：**每张表**各留最近 `keep` 份，多出来的从最旧开始删。

    文件名是 `<表名>-<秒级时刻>.jsonl`，所以"表名"= 第一个 `-` 之前那段，"最近"= 名字
    倒序排完的前 `keep` 个。这里造 7 份 `audit_log-*` + 2 份别的表，判两件事：本表只剩
    最新 3 份，且**别的表一份都没被碰**（分表裁 —— 整目录裁会让审批备份按字典序把审计
    备份饿死）。
    """
    backup_dir = tmp_path / "retention-backups"
    backup_dir.mkdir()
    stamps = [f"2026010{i}-000000" for i in range(1, 8)]  # 01..07，字典序 = 时间序
    for stamp in stamps:
        (backup_dir / f"audit_log-{stamp}.jsonl").write_text("", encoding="utf-8")
    (backup_dir / "command_approval-20260101-000000.jsonl").write_text("", encoding="utf-8")
    (backup_dir / "session_thread-20260101-000000.jsonl").write_text("", encoding="utf-8")

    trim_backups(backup_dir, keep=3)

    left = sorted(f.name for f in backup_dir.glob("audit_log-*.jsonl"))
    assert left == [f"audit_log-{s}.jsonl" for s in stamps[-3:]], f"留错了那几份：{left}"
    assert {f.name for f in backup_dir.glob("command_approval-*.jsonl")} == {
        "command_approval-20260101-000000.jsonl"
    }
    assert {f.name for f in backup_dir.glob("session_thread-*.jsonl")} == {
        "session_thread-20260101-000000.jsonl"
    }


def test_trim_backups_default_keep_is_the_retention_constant(tmp_path: Path) -> None:
    """默认档 = `RETENTION_BACKUP_KEEP`（5）：多一份就裁一份，留下的必须是最新那份。"""
    backup_dir = tmp_path / "retention-backups"
    backup_dir.mkdir()
    for i in range(1, RETENTION_BACKUP_KEEP + 3):  # 比默认档多两份
        (backup_dir / f"audit_log-2026010{i}-000000.jsonl").write_text("", encoding="utf-8")

    trim_backups(backup_dir)

    left = sorted(f.name for f in backup_dir.glob("*.jsonl"))
    assert len(left) == RETENTION_BACKUP_KEEP, left
    assert left[0] != "audit_log-20260101-000000.jsonl", f"最旧那份被留下了：{left}"
    assert left[-1] == f"audit_log-2026010{RETENTION_BACKUP_KEEP + 2}-000000.jsonl"


def test_trim_backups_only_counts_jsonl_files(tmp_path: Path) -> None:
    """只认 `*.jsonl`：备份目录里被手工塞进来的说明文件/半成品不许当备份裁掉。"""
    backup_dir = tmp_path / "retention-backups"
    backup_dir.mkdir()
    for i in range(1, 5):
        (backup_dir / f"audit_log-2026010{i}-000000.jsonl").write_text("", encoding="utf-8")
    keep_me = ["README.md", "audit_log-20260101-000000.jsonl.tmp", "audit_log.jsonl.bak"]
    for name in keep_me:
        (backup_dir / name).write_text("", encoding="utf-8")

    trim_backups(backup_dir, keep=1)

    assert sorted(f.name for f in backup_dir.glob("audit_log-*.jsonl")) == [
        "audit_log-20260104-000000.jsonl"
    ]
    assert all((backup_dir / name).is_file() for name in keep_me), "非 jsonl 文件被当备份删了"


# -- quote_ident：注入面 ---------------------------------------------------------------


def test_quote_ident_neutralises_quotes_semicolons_and_chinese(tmp_path: Path) -> None:
    """带引号/分号/中文的标识符不许原样拼进去 —— 拼进去就必须是**一个**标识符。

    判据用行为判，不用字符串判：拿这个标识符建表，隔壁那张表必须还在、行必须还在
    （注入成功的话 `DROP TABLE` 会把它们带走）；反过来把同一串**不引用**直接拼进 SQL，
    SQLite 当场拒收 —— 那说明这个用例里的标识符确实是个真注入载荷，不是无害文本。
    """
    conn = _db(tmp_path)
    conn.execute("CREATE TABLE keep_me (id INTEGER)")
    conn.execute("INSERT INTO keep_me VALUES (1)")
    payload = 'evil"; DROP TABLE keep_me; --中文'

    quoted = quote_ident(payload)

    assert quoted == '"evil""; DROP TABLE keep_me; --中文"', quoted
    assert quoted.count('"') == 4, "内嵌的双引号必须按 SQL 规则翻倍成两对"
    conn.execute(f"CREATE TABLE {quoted} (id INTEGER, note TEXT)")
    assert conn.execute("SELECT COUNT(*) FROM keep_me").fetchone()[0] == 1, "隔壁那张表被带走了"
    assert "note" in table_columns(conn, payload), "建出来的表名与给的标识符对不上"
    with pytest.raises(sqlite3.OperationalError):
        conn.execute(f"CREATE TABLE {payload} (id INTEGER)")  # noqa: S608 - 故意的反例
    conn.close()


def test_quote_ident_takes_any_object_and_never_adds_escapes(tmp_path: Path) -> None:
    """`ident: object` 是契约的一部分，普通名字不许多出转义；含空格/引号的表名照样可读。

    `table_columns` 走的就是这条引用（它的 docstring 点名"不给调用方留一个直接把变量拼进
    PRAGMA 的口子"）—— 所以这里拿一个真带引号与空格的表名过一遍。
    """
    conn = _db(tmp_path)
    assert quote_ident("model_backend") == '"model_backend"'
    assert quote_ident(12) == '"12"'
    odd = 'odd "name" here'
    conn.execute(f"CREATE TABLE {quote_ident(odd)} (id INTEGER, note TEXT)")
    assert table_columns(conn, odd) == ["id", "note"]
    conn.close()


# -- ThreadLocalConnection.cursor ------------------------------------------------------


def test_cursor_is_bound_to_this_threads_connection(tmp_path: Path) -> None:
    """游标必须长在本线程那条连接上：同一事务里写得进、读得出，且继承 `row_factory`。

    另起一条连接（哪怕指向同一个文件）就看不见未提交的写入 —— 那正是"游标工厂转发错了
    对象"的症状，也是这一格要钉的东西。
    """
    path = tmp_path / "app.db"
    plain = connect(path)
    bootstrap(plain, enabled_domains=())
    plain.close()
    tl = ThreadLocalConnection(path)

    cur = tl.cursor()

    assert isinstance(cur, sqlite3.Cursor)
    assert cur.connection is tl._current(), "游标没长在本线程的连接上"
    cur.execute("INSERT INTO kernel_meta (key, value) VALUES ('k_cursor', 'v')")
    seen = tl.execute("SELECT value FROM kernel_meta WHERE key = 'k_cursor'").fetchone()
    assert seen["value"] == "v", "同一条连接看不见自己未提交的写 ⇒ 拿的是别人的连接"
    assert cur.row_factory is sqlite3.Row, "游标没继承连接的 row_factory"
    tl.close()


# -- dump_before_delete：先备份、不删 ---------------------------------------------------


def test_dump_before_delete_backs_up_exactly_the_doomed_rows(tmp_path: Path) -> None:
    """备份里 = `where`/`params` 选中的那几行，**逐列可还原**；它自己一行都不删。

    三件事一起判：① 只备将删的（全表倒出来会让"备份"变成噪音，也让审计看不出删了谁）；
    ② 文件读回来与库里的值逐值相等（不是"有个文件就行"）；③ 函数返回后行还在库里 ——
    删除是调用方下一步的事，这台机械只负责"先落盘"。
    """
    conn = _db(tmp_path)
    doomed = [_audit(conn, days_old=500), _audit(conn, days_old=400)]
    survivor = _audit(conn, days_old=1)
    backup_dir = tmp_path / "retention-backups"
    where, params = "WHERE ts < datetime('now', ?)", ("-100 days",)
    expected = {
        int(r["id"]): dict(r) for r in conn.execute(f"SELECT * FROM audit_log {where}", params)
    }
    assert sorted(expected) == sorted(doomed), "前提：判据命中的正是那两行旧行"

    written = dump_before_delete(
        conn,
        table="audit_log",
        where=where,
        params=params,
        backup_dir=backup_dir,
        stamp="20260101-000000",
    )

    assert written == len(doomed)
    out = backup_dir / "audit_log-20260101-000000.jsonl"
    assert [int(r["id"]) for r in _read_jsonl(out)] == doomed, "备份里混进了不该删的行"
    for record in _read_jsonl(out):
        assert _unpack(record) == expected[int(record["id"])], "备份拿回来的值与原行不等"
    assert [int(r["id"]) for r in conn.execute("SELECT id FROM audit_log ORDER BY id")] == [
        *doomed,
        survivor,
    ], "这台机械自己把行删了 —— 删除属于调用方"
    conn.close()


def test_dump_before_delete_zero_rows_writes_no_file(tmp_path: Path) -> None:
    """没命中任何行就不许落文件：空备份文件会让"有备份"这个信号失去含义。"""
    conn = _db(tmp_path)
    _audit(conn, days_old=1)
    backup_dir = tmp_path / "retention-backups"

    written = dump_before_delete(
        conn,
        table="audit_log",
        where="WHERE ts < datetime('now', ?)",
        params=("-9999 days",),
        backup_dir=backup_dir,
        stamp="20260101-000000",
    )

    assert written == 0
    assert not backup_dir.exists()
    conn.close()


def test_dump_before_delete_names_its_source_in_the_notice(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """那一声必须说对是谁触发的：`retention` 删的与"用户删了会话"是两件事，排障方向相反。"""
    conn = _db(tmp_path)
    _audit(conn, days_old=500)
    backup_dir = tmp_path / "retention-backups"
    where, params = "WHERE ts < datetime('now', ?)", ("-100 days",)

    dump_before_delete(
        conn,
        table="audit_log",
        where=where,
        params=params,
        backup_dir=backup_dir,
        stamp="20260101-000000",
        source="session-delete",
    )

    err = capsys.readouterr().err
    assert "[session-delete]" in err and "audit_log-20260101-000000.jsonl" in err, err
    assert "[retention]" not in err, "默认前缀漏出来了：谁触发的会查错方向"
    conn.close()
