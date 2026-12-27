"""关系驱动主动开口的 per-role 状态（架构总览 §5）。

所有状态按 role_id 隔离：关系数值（affinity）、最近交互时间、主动度校准。
不依赖任何域概念；core 层内不出现具体域专名（受一致性脚本约束）。
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from rolecard_agent.base.timestamps import SQLITE_UTC_FORMAT, parse_sqlite_utc
from rolecard_agent.storage.db import SqlConnection

# 关系数值到"想聊"阈值的默认；达到即性格·关系数值触发。
DEFAULT_AFFINITY_THRESHOLD = 1.0
# 每轮主动开口成功后关系数值的增量（互动积累的成长值，封顶 5.0）。
AFFINITY_GAIN_PER_OPEN = 0.2
AFFINITY_MAX = 5.0
# 自然衰减：每过去一天 affinity 衰减的比例（让久不互动的角色慢慢"冷下来"）。
AFFINITY_DECAY_PER_DAY = 0.05


@dataclass
class ProactiveState:
    role_id: str
    affinity: float = 0.0
    last_interaction_utc: datetime | None = None
    calibration: dict[str, Any] = field(default_factory=dict)
    #: 第五个由头「未收尾话题」的缓存。`open_threads_scan_at is None` = **从没扫过**，
    #: 与"扫了但一条都没有"（元组为空、时刻非空）是两回事 —— 后者在过期之前不该再花调用。
    open_threads: tuple[str, ...] = ()
    open_threads_scan_at: datetime | None = None
    #: 上一次**以回忆为由**主动开口的时刻（R26-23 的冷却锚点）。None = 从没以这一档开过。
    recall_at: datetime | None = None

    def decayed_affinity(self, *, now: datetime) -> float:
        """叠加时间衰减后的关系数值（久不互动则回落）。"""
        if self.last_interaction_utc is None:
            return self.affinity
        days = max(0.0, (now - self.last_interaction_utc).total_seconds() / 86400.0)
        return max(0.0, self.affinity - AFFINITY_DECAY_PER_DAY * days)


def _parse_ts(raw: object) -> datetime | None:
    """库表时间列 → 带时区的 UTC 时刻（口径见 `base.timestamps`，那里是唯一实现）。

    从前这里是一份与 `features/reachout/triggers._parse_reachout_ts` 逐字相同的副本
    （2026-12-27 审计 P2）。留薄壳是因为本文件有三处调用（`_row_to_state`），
    并且 `_fmt_ts` 是它的**写侧对偶**（同一列的格式化），两个名字并排读更清楚。
    """
    return parse_sqlite_utc(raw)


def _fmt_ts(value: datetime) -> str:
    """落库一律先转 UTC 再剥掉 tzinfo。

    为什么必须在写这一侧统一：读回来的 `_parse_ts` 是无条件按 UTC 解释的，所以调用方
    传进来一个本地时刻（`datetime.now()` 的常见形状）就会让这一列**静默偏移一个时区**
    —— 实测过：`recall_at` 因此跑到 8 小时之后，冷却把回忆档多关了一整天还不报错。
    """
    return value.astimezone(UTC).strftime(SQLITE_UTC_FORMAT)


def _row_to_state(row: dict[str, Any]) -> ProactiveState:
    calibration: dict[str, Any] = {}
    if row["calibration_json"]:
        with contextlib.suppress(Exception):
            calibration = json.loads(row["calibration_json"])
    # 缓存的话题：认不出的一律当"没扫过"（None / 坏 JSON / 不是列表）—— 这一源宁可漏报，
    # 而"扫过但没结果"由 open_threads_at 那一列单独记着，两者不靠一个空值混在一起。
    topics: tuple[str, ...] = ()
    if row["open_threads"]:
        with contextlib.suppress(Exception):
            loaded = json.loads(row["open_threads"])
            if isinstance(loaded, list):
                topics = tuple(str(t).strip() for t in loaded if str(t).strip())
    return ProactiveState(
        role_id=row["role_id"],
        affinity=float(row["affinity"] or 0.0),
        last_interaction_utc=_parse_ts(row["last_interaction_utc"]),
        calibration=calibration,
        open_threads=topics,
        open_threads_scan_at=_parse_ts(row["open_threads_at"]),
        recall_at=_parse_ts(row["recall_at"]),
    )


def get_state(conn: SqlConnection, role_id: str, *, user_id: str) -> ProactiveState:
    """读某个人的某角色主动状态；无记录 = 全新状态（affinity 0）。

    归属（多租户 B2）：状态表主键是 (user_id, role_id)，谁读就 WHERE 谁 —— 第二个身份
    的同名角色状态在这里是**不存在**，不是"还搭着第一个人的那份"。调用方必须显式交主人。
    """
    row = conn.execute(
        "SELECT role_id, affinity, last_interaction_utc, calibration_json, "
        "open_threads, open_threads_at, recall_at "
        "FROM role_proactive_state WHERE user_id = ? AND role_id = ?",
        (user_id, role_id),
    ).fetchone()
    if row is None:
        return ProactiveState(role_id=role_id)
    return _row_to_state(row)


def save_state(conn: SqlConnection, state: ProactiveState, *, user_id: str) -> None:
    conn.execute(
        "INSERT INTO role_proactive_state "
        "(user_id, role_id, affinity, last_interaction_utc, calibration_json, "
        " open_threads, open_threads_at, recall_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
        "ON CONFLICT(user_id, role_id) DO UPDATE SET "
        "affinity = excluded.affinity, last_interaction_utc = excluded.last_interaction_utc, "
        "calibration_json = excluded.calibration_json, "
        "open_threads = excluded.open_threads, open_threads_at = excluded.open_threads_at, "
        "recall_at = excluded.recall_at, "
        "updated_at = CURRENT_TIMESTAMP",
        (
            user_id,
            state.role_id,
            state.affinity,
            _fmt_ts(state.last_interaction_utc) if state.last_interaction_utc else None,
            json.dumps(state.calibration, ensure_ascii=False),
            json.dumps(list(state.open_threads), ensure_ascii=False),
            _fmt_ts(state.open_threads_scan_at) if state.open_threads_scan_at else None,
            _fmt_ts(state.recall_at) if state.recall_at else None,
        ),
    )
    conn.commit()


def save_open_threads(
    conn: SqlConnection, role_id: str, topics: list[str], *, user_id: str, now: datetime
) -> ProactiveState:
    """只写「未收尾话题」那两列（其余状态原样留着）。扫到什么写什么，**空也要写**——
    写了"扫过、没有"才不会下一个 tick 又去问一遍。"""
    state = get_state(conn, role_id, user_id=user_id)
    state.open_threads = tuple(t for t in topics if t)
    state.open_threads_scan_at = now
    save_state(conn, state, user_id=user_id)
    return state


#: 随卡走的关系数值那几列（角色卡导出/导入用）。**不含** `open_threads` / `recall_at`：
#: 那是"这台机器上她上次什么时候想开口"的调度缓存，换台机器带过去没有意义，
#: 带着反而会让新机器一上来就被旧的冷却/话题缓存压住。
EXPORTABLE_FIELDS: tuple[str, ...] = ("affinity", "last_interaction_utc", "calibration_json")


def exportable(conn: SqlConnection, role_id: str, *, user_id: str) -> dict[str, Any] | None:
    """关系数值 → 可随卡走的形状；**没有这一行就回 None**（不是空字典）。

    `None` 与 `{}` 必须分开：前者是"这份卡没带关系数值、调用方不该动目标库"，
    后者会被当成"带了、但每一项都空"而去覆盖 —— 导一张别家卡时把本机好感度抹掉。
    """
    row = conn.execute(
        "SELECT affinity, last_interaction_utc, calibration_json"
        " FROM role_proactive_state WHERE user_id = ? AND role_id = ?",
        (user_id, role_id),
    ).fetchone()
    if row is None:
        return None
    return {name: row[name] for name in EXPORTABLE_FIELDS}


def restore_exportable(
    conn: SqlConnection, role_id: str, values: dict[str, Any], *, user_id: str
) -> bool:
    """把随卡带来的关系数值写回去；返回是否动了库。

    **只写带来的那几列**：目标库里可能已经有这一行（同机重导同一张卡），
    而 `open_threads` 这些不该随卡走的列要原样留着 —— 所以是 UPDATE 指定列，
    不是整行覆盖。
    """
    cols = [name for name in EXPORTABLE_FIELDS if name in values]
    if not cols:
        return False
    exists = conn.execute(
        "SELECT 1 FROM role_proactive_state WHERE user_id = ? AND role_id = ?",
        (user_id, role_id),
    ).fetchone()
    if exists is None:
        conn.execute(
            f"INSERT INTO role_proactive_state (user_id, role_id, {', '.join(cols)})"
            f" VALUES (?, ?, {', '.join('?' * len(cols))})",
            (user_id, role_id, *(values[c] for c in cols)),
        )
    else:
        assignments = ", ".join(f"{c} = ?" for c in cols)
        conn.execute(
            f"UPDATE role_proactive_state SET {assignments}, updated_at = CURRENT_TIMESTAMP"
            " WHERE user_id = ? AND role_id = ?",
            (*(values[c] for c in cols), user_id, role_id),
        )
    conn.commit()
    return True


def record_recall_open(
    conn: SqlConnection, role_id: str, *, user_id: str, now: datetime
) -> ProactiveState:
    """记一笔"这次开口是以回忆为由"——`trigger_recall` 的冷却锚点（R26-23）。

    只写 `recall_at` 这一列，别的状态原样留着（与 `save_open_threads` 同一个道理：
    一处职责一个写点，别让"记时刻"顺手把 affinity 也算一遍）。
    """
    state = get_state(conn, role_id, user_id=user_id)
    state.recall_at = now
    save_state(conn, state, user_id=user_id)
    return state


def record_interaction(
    conn: SqlConnection, role_id: str, *, user_id: str, now: datetime
) -> ProactiveState:
    """主动开口成功后调用：关系数值 +增量、刷新交互时间、写回。返回最新状态。"""
    state = get_state(conn, role_id, user_id=user_id)
    state.affinity = min(AFFINITY_MAX, state.affinity + AFFINITY_GAIN_PER_OPEN)
    state.last_interaction_utc = now
    save_state(conn, state, user_id=user_id)
    return state


__all__ = [
    "AFFINITY_GAIN_PER_OPEN",
    "AFFINITY_MAX",
    "DEFAULT_AFFINITY_THRESHOLD",
    "EXPORTABLE_FIELDS",
    "ProactiveState",
    "exportable",
    "get_state",
    "record_interaction",
    "record_recall_open",
    "restore_exportable",
    "save_open_threads",
    "save_state",
]
