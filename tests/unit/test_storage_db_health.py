"""`storage/db.py` 里那族"schema 演进路径"的公开函数：直接覆盖（`db.py:329-337/356/384/731`）。

审计实测这 7 个名字在 tests 里**一次都不出现**，而它们全在开机路径上 —— 改错了没有任何
尺子。四条判据各自守的是一类事故：

* `core_schema_path` / `roles_schema_path` / `domain_schema_path`：schema 文件**从哪来**。
  路径错 = `bootstrap` 抛 `FileNotFoundError`，或更糟：静默应用了另一个域的文件。
  `domain_schema_path` 还是唯一**按外部输入拼路径**的那个（域 id 来自 `settings` 与 API），
  它的 `_DOMAIN_ID` 校验就是那条"`../../` 不许穿出去"的判据。
* `migrate_event`：迁移是三类关键路径里唯一没有可追溯事件的一类（`R102-64`）——
  这个函数唯一的存在理由是"有人看得见"：**必须落到 stderr**，落 stdout 就等于没有。
* `repair_stranded_rebuild`：整表重建死在 DROP 与 RENAME 之间（`R102-53`）。
* `db_health`：排障最常问的"库现在什么状态"（`R1031-26`），且必须**只读**打开。

**夹具**：只用 `tmp_path` 造库，`settings.data_root` 一个字节都不碰 —— 这几条函数全都只认
传进来的 `Path`（`db_health` 连目录都不创建，`repair_stranded_rebuild` 只认连接）。真库的
自愈路径已由 `test_schema_generation.py` 的 `test_strand_repair_*` 用真夹具覆盖，这里补的是
函数本身的三条分支。
"""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from rolecard_agent.core.storage.migrations import MIGRATION_PLAN
from rolecard_agent.storage.db import (
    PACKAGE_ROOT,
    bootstrap,
    connect,
    core_schema_path,
    db_health,
    domain_schema_path,
    migrate_event,
    repair_stranded_rebuild,
    roles_schema_path,
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """沿用 `test_schema_generation.py` 的夹具口径：tmp 库里跑一遍真 bootstrap。"""
    path = tmp_path / "app.db"
    conn = connect(path)
    try:
        bootstrap(conn, enabled_domains=(), plan=MIGRATION_PLAN)
    finally:
        conn.close()
    return path


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


# --------------------------------------------------------------- schema 路径三兄弟


def test_core_and_roles_schema_paths_point_inside_the_package() -> None:
    """两个固定 schema 必须在包内、且**真的在磁盘上**（`bootstrap` 缺文件就 FileNotFoundError）。"""
    core = core_schema_path()
    roles = roles_schema_path()
    assert core == PACKAGE_ROOT / "core" / "schema.sql"
    assert roles == PACKAGE_ROOT / "roles" / "schema.sql"
    assert core.is_file() and roles.is_file()
    # 两者不许是同一份：叠在一起等于把域/角色的声明混进 core（层界在这条路径上表达）。
    assert core != roles


def test_domain_schema_path_builds_the_domain_directory() -> None:
    domain = domain_schema_path("demo_domain")
    assert domain == PACKAGE_ROOT / "domains" / "demo_domain" / "schema.sql"
    # 合法 id 但不存在的域：**不抛**，路径照拼 —— 存不存在是调用方（registry）的事，
    # 这个函数的判据只有"id 合法"。写成"顺手检查文件"会让域包的报错变成 FileNotFoundError。
    assert not domain.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "../core",  # 穿目录：能读到包内任意 schema，等于绕过 enabled_domains 的开关
        "..",  # 同上，最直白的那一个
        "/etc/passwd",  # 绝对路径
        "Admin",  # 大写：Windows 上文件名不区分大小写，注册表里的 id 却是小写的
        "a-b",  # 连字符不在 `[a-z0-9_]` 里
        "a b",
        "",
        "1abc",  # 首字符必须是字母
        "x" * 33,  # 超长（`{0,31}`）
    ],
)
def test_domain_schema_path_refuses_anything_but_a_plain_domain_id(bad: str) -> None:
    """这条校验存在的理由：域 id 来自外部（settings / API），拼路径前必须先过白名单。

    少了它，一个 `domain_id="../../core"` 就让"启用了哪些域"那个开关形同虚设。
    """
    with pytest.raises(ValueError, match="invalid domain id"):
        domain_schema_path(bad)


def test_domain_schema_path_accepts_the_documented_length_bound() -> None:
    """边界：`{0,31}` 是**闭区间** —— 32 个字符（首字母 + 31）合法，33 个非法。"""
    ok = "a" + "0" * 31
    assert len(ok) == 32
    assert domain_schema_path(ok).parent.name == ok
    with pytest.raises(ValueError):
        domain_schema_path(ok + "0")


# --------------------------------------------------------------- migrate_event


def test_migrate_event_goes_to_stderr_with_a_stamp(capsys: pytest.CaptureFixture[str]) -> None:
    """`R102-64`：backend.log 由壳转发 **stderr** —— 落 stdout 等于这条事件不存在。

    读数两半：① 进 stderr、**不**进 stdout；② 带时间戳前缀（`R102-27` 的"半路死"
    排查靠的就是能把它与别的日志对时）。
    """
    migrate_event("probe: 搬家跑到一半")
    captured = capsys.readouterr()
    assert "[schema-migrate]" in captured.err
    assert "probe: 搬家跑到一半" in captured.err
    assert captured.out == "", "迁移事件跑到 stdout 了（backend.log 收不到）"
    # 时间戳：`[schema-migrate] <iso8601>` —— 逐字钉住形状，别让它退化成一句裸文案。
    first = captured.err.strip().splitlines()[0]
    stamp = first.split()[1]
    assert stamp.startswith("20"), first
    assert "T" in stamp and "+" in stamp, first


def test_migrate_event_is_flushed_immediately(capsys: pytest.CaptureFixture[str]) -> None:
    """`flush=True`：迁移中途崩掉时，最后一句必须在栈之前已经落盘。

    `capsys` 抓的是进程内缓冲，测不出 flush 本身；这里钉的是"每次调用都写出**一行**、
    且不攒批"—— 两次调用必须是两行（攒批就会在崩溃时整批丢掉）。
    """
    migrate_event("probe: 第一行")
    migrate_event("probe: 第二行")
    err = capsys.readouterr().err
    assert err.count("[schema-migrate]") == 2, err
    assert err.endswith("\n"), "最后一行没有换行 = 下一次输出会接在同一行"


def test_migrate_event_flushes_the_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`flush=True` 本身：迁移中途崩掉时最后一句必须在栈之前落盘。

    `capsys` 抓的是进程内缓冲，测不出 flush —— 这里换成一个记录 flush 调用的假 stderr。
    把 `flush=True` 拿掉，这条就必须红。
    """
    flushed: list[str] = []

    class _Recorder:
        def write(self, text: str) -> int:
            flushed.append(text)
            return len(text)

        def flush(self) -> None:
            flushed.append("FLUSH")

    monkeypatch.setattr("sys.stderr", _Recorder())
    migrate_event("probe: 崩在这之前也要看得见")

    assert flushed[-1] == "FLUSH", flushed
    assert flushed[0].startswith("[schema-migrate]"), flushed


# --------------------------------------------------------------- repair_stranded_rebuild


def _legacy_tables(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "legacy.db")
    conn.row_factory = sqlite3.Row
    return conn


def test_repair_renames_a_stranded_temp_table_with_rows(tmp_path: Path) -> None:
    """第三种死法现场（`R102-53`）：原表不在、暂存表有数据 ⇒ 改名回原表，一行不丢。

    为什么是 RENAME 而不是重建：暂存表里的行就是**旧形状的真实数据**，改名之后
    "判老形态 → 重建"会整个重跑一遍，数据从旧形状搬进新形状。
    """
    conn = _legacy_tables(tmp_path)
    try:
        conn.execute("CREATE TABLE probe__tmp (user_id TEXT, role_id TEXT, affinity REAL)")
        conn.execute("INSERT INTO probe__tmp VALUES ('u1', 'r1', 0.5)")
        conn.commit()

        repair_stranded_rebuild(conn, original="probe", temp="probe__tmp")

        assert _tables(conn) == {"probe"}, "暂存表没改名回原表"
        rows = conn.execute("SELECT user_id, role_id, affinity FROM probe").fetchall()
        assert [tuple(r) for r in rows] == [("u1", "r1", 0.5)]
    finally:
        conn.close()


def test_repair_drops_an_empty_stranded_temp_table(tmp_path: Path) -> None:
    """老窗口现场：死在 INSERT 之前 ⇒ 暂存表是空的，直接 DROP（留着就是一本没人读的账）。

    与上一条的分歧只在**有没有数据** —— 空的改名回原表会让新形状建不起来（旧形状的
    空壳挡着 DDL 的 `IF NOT EXISTS`）。
    """
    conn = _legacy_tables(tmp_path)
    try:
        conn.execute("CREATE TABLE probe__tmp (user_id TEXT)")
        conn.commit()

        repair_stranded_rebuild(conn, original="probe", temp="probe__tmp")

        assert _tables(conn) == set(), "空的滞留暂存表没被清掉"
    finally:
        conn.close()


def test_repair_leaves_a_healthy_db_alone(tmp_path: Path) -> None:
    """原表在 = 不是滞留现场（每次开机都会跑，幂等的那一半）。

    暂存表**同时**在的时候尤其要停手：那说明有别的步骤正在用它，抢着改名会撞名。
    """
    conn = _legacy_tables(tmp_path)
    try:
        conn.execute("CREATE TABLE probe (user_id TEXT)")
        conn.execute("CREATE TABLE probe__tmp (user_id TEXT)")
        conn.execute("INSERT INTO probe VALUES ('live')")
        conn.execute("INSERT INTO probe__tmp VALUES ('scratch')")
        conn.commit()

        repair_stranded_rebuild(conn, original="probe", temp="probe__tmp")

        assert _tables(conn) == {"probe", "probe__tmp"}
        kept = conn.execute("SELECT user_id FROM probe").fetchall()
        assert [tuple(r) for r in kept] == [("live",)], "原表被动了"
    finally:
        conn.close()


def test_repair_is_a_no_op_when_neither_table_exists(tmp_path: Path) -> None:
    """新库首建：两张表都不在 ⇒ 什么都不做（不许凭空建表）。"""
    conn = _legacy_tables(tmp_path)
    try:
        repair_stranded_rebuild(conn, original="probe", temp="probe__tmp")
        assert _tables(conn) == set()
    finally:
        conn.close()


# --------------------------------------------------------------- db_health


def test_db_health_reports_version_and_quick_check(db_path: Path) -> None:
    """正常路径两读数：`user_version`（代际）+ `quick_check`（结构自检）。"""
    health = db_health(db_path)
    assert health["present"] is True
    assert isinstance(health["user_version"], int)
    assert health["quick_check"] == "ok"
    assert "error" not in health


def test_db_health_says_absent_for_a_missing_file(tmp_path: Path) -> None:
    """库文件还没有（首启之前）⇒ `present: False`，**并且不许顺手建出一个空库**。

    从前诊断包在首启前导出，读一次库就留下一个 0 字节文件 —— 那份空库会被下一次开机
    当成"已有的库"（`_require_plan_for_existing_db` 因此要计划，迁移照跑一遍）。
    """
    missing = tmp_path / "nope.db"
    assert db_health(missing) == {"present": False}
    assert not missing.exists(), "db_health 把库建出来了"


def test_db_health_accepts_none() -> None:
    """`sqlite_path=None`（没配库的部署）同样只是"不在"，不是异常。"""
    assert db_health(None) == {"present": False}


def test_db_health_reports_an_unreadable_file_as_error(tmp_path: Path) -> None:
    """坏库（被覆盖/截断）⇒ `present: True` + `error`，**不抛**。

    诊断包是排障的最后一份现场，它自己崩掉就等于什么都拿不到；异常文本要交给调用方
    原样带出去（`file is not a database` 是 sqlite 的原话，人手一眼认得出）。
    """
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database at all" * 16)
    health = db_health(broken)
    assert health["present"] is True
    assert "error" in health, health
    assert "not a database" in health["error"]


def test_db_health_is_read_only_on_the_real_file(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只读：**打开方式**必须是 `mode=ro` 的 URI，主库文件一个字节都不该变。

    两半读数，各自对应一句承诺：
    * `mode=ro` 是 docstring 那句"活着的服务不受影响"的**机制** —— 在调用边界上钉住，
      写成 `sqlite3.connect(path)`（可写打开）这条必须红，哪怕它暂时没写出任何字节
      （只读操作在两种打开方式下都"看起来没副作用"，只有开了什么才分得开）；
    * 主文件字节不变 + 不新造 `-journal`：这是"不写库"那个结果的直接证据。

    （实测：`mode=ro` 打开一份 WAL 库时 SQLite 仍会建 `<db>-shm`/`<db>-wal` 边车 ——
    那是它读 WAL 必需的共享内存索引，不是对数据的写入，所以只允许这一对。）
    """
    opened: list[str] = []

    def _spy(target: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        opened.append(str(target))
        return real_connect(target, *args, **kwargs)

    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", _spy)

    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    siblings_before = {p.name for p in db_path.parent.iterdir()}

    health = db_health(db_path)

    assert health["present"] is True
    assert len(opened) == 1, opened
    assert opened[0].startswith("file:") and "mode=ro" in opened[0], opened[0]
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before, "主库文件被写了"
    new_names = {p.name for p in db_path.parent.iterdir()} - siblings_before
    assert new_names <= {db_path.name + "-shm", db_path.name + "-wal"}, new_names
    # `-journal` 是 rollback 模式的边车，只读打开不该创建它。
    assert not any(name.endswith("-journal") for name in new_names), new_names
