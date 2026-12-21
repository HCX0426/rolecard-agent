"""命令执行审批（架构计划 C·§6.2）：run_command 的「先批准后执行」状态机。

## 一句话职责

模型提议跑的命令，是否已经人批准、批准过没、结果是什么 —— 全在这张 `command_approval`
表的状态机上。**执行本身不在本模块**：subprocess 在 `core/tools/run.py`
（`execute_command` / `run_approval_execution`），本模块只负责"审不审、批没批"这件事
的事实面，以及执行完成后的结果回填。

## 状态机（v1）

    pending -> approved（用户批准，后台执行中）-> done（result_json 已回填）
            \\-> rejected（终态：不再自动重提，避免模型换个说法刷屏）

* 同 command（规范化后）**最近一条** ∈ {approved, done} → 工具视为已获准，直接执行；
  pending → 还在等审批（不重复提交）；rejected → 向用户说明"已被拒绝"。
* "同一条命令"按**角色作用域**算（`_same_scope`）：`role_id` 相同的行互相可见，`role_id` 为空
  的行属于"没有角色的提交"（自动档直跑、工具接线没拿到角色）。以前没有这层作用域：
  角色 A 待批的命令，角色 B 重提同一条会被答成"A 那条还在等审批"，A 批了之后 B 直接拿到
  A 的执行结果 —— 白名单边界被一条共享缓存绕过去了。待批唯一性也按
  `(command, role_id)`（见 schema 的 `idx_command_approval_one_pending`），所以两个角色
  同时待批同一条命令各有各的行、各自批准。
* 只有 `pending` 能 decide；对已决定的行再次 decide 是调用方 bug（ValueError）。
* 规范化（_normalise_cmd）：strip + 空白折叠成单空格 —— "python a.py " 和
  "python   a.py" 是同一条命令，不能靠多余空格骗过审批缓存。

## 并发/线程

`conn` 是 ThreadLocalConnection：decide / finish 可能发生在**后台执行线程**里
（run_approval_execution），它按线程分发真实连接，天然安全。
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import sqlite3
from typing import Any

from rolecard_agent.storage.db import SqlConnection

_PENDING = "pending"
_APPROVED = "approved"
_REJECTED = "rejected"
_DONE = "done"

# 同命令比较用的空白折叠：任意连续空白（含换行）替换为单个空格。
_WS_RE = re.compile(r"\s+")

# 决定令牌的有效期（秒）。为什么要有：令牌是"你刚才确实看到过这条待批"的凭据，而审批面板
# 可能开着就去干别的了；不设上限的话一次读取等于买断一条命令的批准权（页面挂一整天，
# 期间任何一次带该令牌的 POST 都能批）。30 分钟是"回来还能批，隔天就得重新看一遍"。
DECIDE_TOKEN_TTL_SECONDS = 30 * 60


class ApprovalNotFound(KeyError):
    """找不到审批记录（按 id / 命令查）。请求语义 = 404。"""


class ApprovalAlreadyDecided(ValueError):
    """对已决定（approved/rejected）的记录再次 decide。请求语义 = 400。"""


class ApprovalUnauthorised(PermissionError):
    """决定令牌缺失 / 不匹配 / 过期。请求语义 = 403。

    与 `ApprovalAlreadyDecided` 分开是有意的：那条说"你已经批过了"，这条说"你没法批" ——
    前者是重复提交，后者是缺凭据，用户看到的两句人话不能混。
    """


def normalise_cmd(command: str) -> str:
    """规范化命令字符串，让"同一命令"的比较不因多余空白漂移。"""
    return _WS_RE.sub(" ", (command or "").strip())


def _new_decide_token() -> str:
    return secrets.token_urlsafe(24)


def _same_scope() -> str:
    """角色作用域的 SQL 片段：`role_id IS ?` 在 SQLite 里 NULL-safe（NULL 配 NULL 为真）。

    单独成函数是为了让两处读（`latest` 与查询）与部分唯一索引
    `idx_command_approval_one_pending` 用**同一个**等价关系。索引列是
    `COALESCE(role_id, '')`：SQLite 的唯一索引把 NULL 视作互不相等，列写成裸 `role_id`
    时"没有角色"的行根本不互斥，无角色的并发 submit 能插出多条 pending（实测 4 条）。
    列值本身仍是 NULL（"没有角色"与"角色 id 是空串"在事实面是两回事），索引侧才归一。
    """
    return "role_id IS ?"


class ApprovalService:
    """命令审批的事实面：提交 / 查询 / 决定 / 回填结果。不执行任何命令。"""

    def __init__(self, conn: SqlConnection) -> None:
        self._conn = conn

    # ---------------------------------------------------------------- 写

    def submit(
        self,
        command: str,
        *,
        cwd: str | None = None,
        role_id: str | None = None,
        role_name: str | None = None,
        thread_id: str | None = None,
    ) -> dict[str, Any]:
        """提交一条待审批命令。返回**本角色作用域内最近一条该命令的记录**。

        幂等语义：同命令已有 pending / approved / done 记录时**不重复插入**，直接返回
        那条记录（模型执着地重提同一命令不会刷审批队列）。rejected 是终态 —— 不自动
        重提（调用方应向用户转述拒绝原因，请模型换一种做法）。幂等只在 `role_id` 相同的
        行之间生效：另一个角色提交同一条命令是**另一条审批**（见模块文档）。
        """
        cmd = normalise_cmd(command)
        latest = self.latest(cmd, role_id=role_id)
        if latest is not None and latest["status"] in (_PENDING, _APPROVED, _DONE, _REJECTED):
            return latest
        conn = self._conn
        try:
            conn.execute(
                "INSERT INTO command_approval (command, cwd, role_id, role_name, thread_id, "
                "decide_token) VALUES (?, ?, ?, ?, ?, ?)",
                (cmd, cwd, role_id, role_name, thread_id, _new_decide_token()),
            )
            conn.commit()
        except sqlite3.IntegrityError:
            # 并发 submit 撞了部分唯一索引（`R102-52`）：同一个角色已经立了一条 pending。
            # 幂等语义就是回读**那一条**返回 —— 两条 pending 会让操作员批两次 = 命令真跑
            # 两遍，`R102-01` 的 CAS 只守单行，守不住两行。
            conn.rollback()
            existing = self.latest(cmd, role_id=role_id)
            assert existing is not None  # 撞索引 = 那条已存在，必然可查
            return existing
        created = self.latest(cmd, role_id=role_id)
        assert created is not None  # 刚插入，必然可查
        return created

    def decide(
        self, approval_id: int, decision: str, *, token: str | None = None
    ) -> dict[str, Any]:
        """pending → approved / rejected。对已决定的行抛 ApprovalAlreadyDecided。

        `decision` 是动词："approve" / "reject"（存进库的是状态值 approved / rejected）。
        只改状态，**不执行**：approve 后的实际执行由调用方（路由）安排到后台线程，
        完成后调 `finish` 把结果写回。这样"批准"这个 HTTP 请求自身永远快。

        `token` 是这条记录的一次性能力凭证（P0-3 第一步）：只有先从读侧看到过这条待批，
        才可能持有它 —— 于是"猜一个自增 id 就批准"与"浏览器里一段跨源 JS 盲 POST"都失效。
        决定之后令牌清空（同一份响应内容不能批第二次），过期同理要重新读一遍。
        """
        target = {"approve": _APPROVED, "reject": _REJECTED}.get((decision or "").strip().lower())
        if target is None:
            raise ValueError(f"decide 只接受 approve/reject，收到：{decision!r}")
        conn = self._conn
        row = conn.execute(
            "SELECT id, status, decide_token, "
            "(julianday('now') - julianday(created_at)) * 86400.0 AS age_s "
            "FROM command_approval WHERE id = ?",
            (approval_id,),
        ).fetchone()
        if row is None:
            raise ApprovalNotFound(f"审批记录不存在：{approval_id}")
        if row["status"] != _PENDING:
            raise ApprovalAlreadyDecided(
                f"审批记录 {approval_id} 已是 {row['status']}，不能再次决定"
            )
        self._check_token(approval_id, row["decide_token"], token, float(row["age_s"] or 0.0))
        # **读—判—写必须在一步里完成**（`R102-01`）：上面那次读只是把 404 / 过期 / 令牌不符
        # 这些看得懂的错误分清楚，它**不是**准入 —— 从它到这条 UPDATE 之间，别人也读到过同一条
        # pending、也持有同一枚令牌。从前这里裸 `WHERE id = ?` 无条件覆盖，于是同一秒里
        # N 个批准全回 200，而路由按"每个 200 提交一次执行"办事 ⇒ 那条命令真跑 N 遍
        # （实测 12 轮 × 4 发并发：11 轮四条全 200，命令跑到 3–4 遍）。
        # `status` 与 `decide_token` 都进守卫：令牌在决定之后清 NULL，所以拿着旧令牌来
        # 二次决定的那一路也在同一句话里被拒掉（不是只防住"同时"那一种）。
        cur = conn.execute(
            "UPDATE command_approval SET status = ?, decide_token = NULL, "
            "updated_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND status = ? AND decide_token = ?",
            (target, approval_id, _PENDING, row["decide_token"]),
        )
        if cur.rowcount != 1:
            # 一行都没改到 = 在我读它和写它之间，已经有人把它决定了。
            # 这一支抛的是与"读出来就不是 pending"**同一个异常**（同一个 400 语义），
            # 界面与审计不必区分两种"来晚了"。
            #
            # **抛之前必须先回滚**：`UPDATE` 哪怕改到 0 行，也已经把这条连接推进了一个
            # 写事务（SQLite 在写语句前隐式 BEGIN），而输家是**不会**走到 `commit()` 的。
            # 留着它的下场是 RESERVED 锁一直握在那条线程上 —— 而线程池的线程不死，
            # 库代际又送不进那条线程（`R102-03`），于是那把锁没有来路可解：本轮修完并发
            # 批准之后，探针正是这么在第 3 轮撞上 `database is locked` 的（同一台机器上
            # 所有写请求一起卡住 5 秒后超时）。
            conn.rollback()
            now = self.get(approval_id)
            raise ApprovalAlreadyDecided(
                f"审批记录 {approval_id} 已是 {now['status']}，不能再次决定（同一秒里有人先了一步）"
            )
        conn.commit()
        return self.get(approval_id)

    @staticmethod
    def _check_token(
        approval_id: int, expected: str | None, given: str | None, age_seconds: float
    ) -> None:
        """令牌的三件事：存在、相等、没过期。比对用常量时间比较（不比对长度）。

        这三句话会**原样出现在审批抽屉里**（面板显示后端 403 的 detail，因为它带着"下一步
        去哪"），所以措辞按"用户看得懂、知道该做什么"写，不按内部字段名写（09-28 轮 A 类）。
        代码里这个字段仍叫 `decide_token`，那是事实面；界面要说的是一件事：**这次批准的凭据
        不成立了，重新打开待批列表就好**。
        """
        if not expected:
            # 老库里补列之前的 pending 行没有令牌 —— 宁可让它重新提交，也不要"缺令牌就放行"。
            raise ApprovalUnauthorised(
                f"这条审批（#{approval_id}）没有随附的批准凭据，比它更早就建立过 —— "
                "请让角色重新提交一次这条命令"
            )
        if age_seconds > DECIDE_TOKEN_TTL_SECONDS:
            raise ApprovalUnauthorised(
                f"这条审批（#{approval_id}）的批准凭据已超时（放了超过 "
                f"{DECIDE_TOKEN_TTL_SECONDS // 60} 分钟）—— 重新打开待批列表再批一次"
            )
        if not given or not hmac.compare_digest(expected, given):
            raise ApprovalUnauthorised(
                f"批准这条审批（#{approval_id}）需要那条待批列表下发的批准凭据，两者必须一致 —— "
                "列表可能已经刷新过，重新打开待批列表再批一次"
            )

    def finish(self, approval_id: int, result: dict[str, Any]) -> None:
        """approved → done 并回填执行结果（后台线程在命令跑完后调用）。"""
        conn = self._conn
        conn.execute(
            "UPDATE command_approval SET status = ?, result_json = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (_DONE, json.dumps(result, ensure_ascii=False), approval_id),
        )
        conn.commit()

    # ---------------------------------------------------------------- 读

    def status_of(self, command: str, *, role_id: str | None = None) -> str | None:
        """该命令最近一条记录的状态（限 `role_id` 作用域）；从没提交过 = None。"""
        latest = self.latest(command, role_id=role_id)
        return None if latest is None else latest["status"]

    def latest(self, command: str, *, role_id: str | None = None) -> dict[str, Any] | None:
        """某命令在本角色作用域内最近一条审批记录（按 id 倒序）。

        作用域 = `role_id` 完全相等（NULL 与 NULL 也算相等，见 `_same_scope`）。
        """
        conn = self._conn
        row = conn.execute(
            "SELECT id, command, cwd, role_id, role_name, thread_id, status, "
            "result_json, decide_token, created_at, updated_at FROM command_approval "
            f"WHERE command = ? AND {_same_scope()} ORDER BY id DESC LIMIT 1",
            (normalise_cmd(command), role_id),
        ).fetchone()
        return None if row is None else self._row(row)

    def get(self, approval_id: int) -> dict[str, Any]:
        conn = self._conn
        row = conn.execute(
            "SELECT id, command, cwd, role_id, role_name, thread_id, status, "
            "result_json, decide_token, created_at, updated_at FROM command_approval WHERE id = ?",
            (approval_id,),
        ).fetchone()
        if row is None:
            raise ApprovalNotFound(f"审批记录不存在：{approval_id}")
        return self._row(row)

    def list_rows(
        self,
        status: str | None = None,
        limit: int = 200,
        *,
        include_token: bool = True,
    ) -> list[dict[str, Any]]:
        """审批记录列表（默认按 id 倒序）。`status` 可按状态过滤（前端 pending / 全部）。"""
        conn = self._conn
        if status is None:
            rows = conn.execute(
                "SELECT id, command, cwd, role_id, role_name, thread_id, status, "
                "result_json, decide_token, created_at, updated_at FROM command_approval "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, command, cwd, role_id, role_name, thread_id, status, "
                "result_json, decide_token, created_at, updated_at FROM command_approval "
                "WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        return [self._row(r, include_token=include_token) for r in rows]

    # ---------------------------------------------------------------- 内部

    @staticmethod
    def _row(row: Any, *, include_token: bool = True) -> dict[str, Any]:
        raw = row["result_json"]
        result: dict[str, Any] = {
            "id": row["id"],
            "command": row["command"],
            "cwd": row["cwd"],
            "role_id": row["role_id"],
            "role_name": row["role_name"],
            "thread_id": row["thread_id"],
            "status": row["status"],
            "result": None if not raw else json.loads(raw),
            # 令牌是否到期的判据留在行里；凭据本身要不要下发由读侧的信任面决定
            # （`R102-46`：off 档本机 UI 照发，on/auto 档只发给 operator —— 使用者
            # 角色拿着它既不能决定也不能读出"批准能力"）。
            "has_token": bool(row["decide_token"]),
            "decide_token_ttl_seconds": DECIDE_TOKEN_TTL_SECONDS,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_token:
            # 持有它 = "刚才确实看到过这条待批"。决定后为 None。
            result["decide_token"] = row["decide_token"]
        return result


def sweep_interrupted(conn: SqlConnection) -> int:
    """开机清扫：把**进程退出时还停在 approved** 的执行落成终态（`R102-47` 的崩溃半边）。

    终态兜底（`run_approval_execution` 的 except）盖的是"异常"路径；"进程在命令执行期间
    被硬杀"（本仓装机路径就是 `taskkill /F`）没有异常可接 —— approved 行会永远挂着，
    `run.py` 对它永远答"已获批准，正在执行…"。开机清扫一次把它收成 done + error，
    模型读到的是"执行结果丢失"而不是永久的谎言。
    """
    cur = conn.execute(
        "UPDATE command_approval SET status = 'done', result_json = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE status = 'approved'",
        (
            json.dumps(
                {"error": "执行结果丢失：进程在命令执行期间退出。请重新提交审批。"},
                ensure_ascii=False,
            ),
        ),
    )
    conn.commit()
    return max(cur.rowcount, 0)


__all__ = [
    "ApprovalAlreadyDecided",
    "ApprovalNotFound",
    "ApprovalService",
    "ApprovalUnauthorised",
    "DECIDE_TOKEN_TTL_SECONDS",
    "normalise_cmd",
    "sweep_interrupted",
]
