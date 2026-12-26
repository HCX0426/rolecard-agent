"""SQLite 台账时间列的解析：**一列一种说法，全仓一处实现**。

为什么要有这个模块（2026-12-27 审计 P2）：`features/reachout/triggers._parse_reachout_ts`
与 `core/proactive/proactive_state._parse_ts` 是**逐字相同**的两条语句，分布在两个互不
相识的层里。两处 docstring 都没写过"与对方同一纪律"，于是下一轮只改一处完全可能：
一边补了 `.strip()`、另一边没补，同一个库列在两个调用点被解释成两种时刻。

**为什么它属 base 层**：它只依赖 stdlib，说的是"sqlite 的 `CURRENT_TIMESTAMP` 是什么形状"
—— 不是某个域、某条流程的事。`features` 在 `core` 之上，`core` 又在 `base` 之上
（见 `pyproject.toml` 的 import-linter 分层），所以放进 `base` 是这两个调用点唯一
**方向正确**的共同落点；放 `core` 会让 `features` 反向依赖内核，放 `features` 则 core 够不着。

**口径（不许各调用点自行放宽）**：`CURRENT_TIMESTAMP` 写的是 UTC naive 串
（`2026-12-27 06:30:00`，空格分隔、无时区后缀），所以解析时**无条件按 UTC 解释**。
这一句是承重的：`proactive_state._fmt_ts` 的注释记着实测事故 —— 写侧传进一个本地
时刻、读侧又按 UTC 解，`recall_at` 静默偏移 8 小时，冷却把回忆档多关了一整天还不报错。

**畸形串让 `ValueError` 冒出去**，不在这里吞掉：`strptime` 抛的那个异常自带"输入是什么
形状"的信息，吞成 `None` 会让调用点分不清"这一列是空的"与"这一列的值读不懂"。
需要"认不出就当没有"的调用点（`core/watch/file_watch.py`、`core/memory/__init__.py`）
自己 `except ValueError` 包一层 —— 它们的降级策略不同（一个跳过该条、一个不参与近因
加权），策略留在调用点，格式与口径留在这里。
"""

from __future__ import annotations

from datetime import UTC, datetime

#: `CURRENT_TIMESTAMP` 的形状。写成常量是为了让"读"与"写"两侧引同一个串 ——
#: `proactive_state._fmt_ts` 与 `core/watch/file_watch._fmt` 都按它格式化。
SQLITE_UTC_FORMAT = "%Y-%m-%d %H:%M:%S"


def parse_sqlite_utc(raw: object) -> datetime | None:
    """库表时间列 → **带时区**的 UTC `datetime`；空值给 `None`，畸形串抛 `ValueError`。

    `raw` 收 `object` 而不是 `str`：调用点直接喂的是 sqlite 行列值（可能是 `None`、
    可能是 `str`），让它在这里统一收口比在五处各写一遍 `str(row["x"])` 少五个出错点。
    """
    if not raw:
        return None
    return datetime.strptime(str(raw), SQLITE_UTC_FORMAT).replace(tzinfo=UTC)


__all__ = ["SQLITE_UTC_FORMAT", "parse_sqlite_utc"]
