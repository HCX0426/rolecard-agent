"""同步写端点的幂等记录（`sync_request` 表）—— 按 `request_id` 记下首次那次的响应。

为什么单开一个模块而不是塞进 `sync_rows.py`：那个模块的纪律是"本模块不 commit 也不
rollback"（清空与导入共一个事务）。幂等记录**不是那笔事务的一部分**：它在整次写入成功
之后单独落一行，重放时在动任何东西之前先查它。所以 `remember_result` 自己收口（末尾
commit），不属于 `WRITE_TXN_HELPERS` 那一族"留给调用方收口"的写点。

口径：

  * 主键 `(user_id, request_id)`：别的身份拿同一个 id 读不到这行，重放也只回放自己那次的。
  * 只存响应摘要（各表计数与错误明细），**不存请求载荷** —— 载荷是对话原文与记忆文本，
    响应里本来就没有它。
  * 只记成功的响应（含 `partial: true` 的部分成功）。400 / 502 这类异常不记，同一个 id
    可以重试 —— 失败的请求重跑一遍不会多写出什么。
  * 顺序是"查 → 做 → 记"，**不防并发**：同一个 id 两个请求同时进来可能都执行一遍。
    真正会撞的只有网络层重试这种串行重放（首个请求完成后才发第二个），那一种在这里是
    确定的。
"""

from __future__ import annotations

import json
from typing import Any

from rolecard_agent.storage.db import SqlConnection


def saved_result(conn: SqlConnection, *, user_id: str, request_id: str) -> dict[str, Any] | None:
    """这个身份用这个 `request_id` 记下的首次响应；没有（或空 id）回 None。"""
    if not request_id:
        return None
    row = conn.execute(
        "SELECT result_json FROM sync_request WHERE user_id = ? AND request_id = ?",
        (user_id, request_id),
    ).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(str(row["result_json"]))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def remember_result(
    conn: SqlConnection, *, user_id: str, request_id: str, result: dict[str, Any]
) -> None:
    """记下这个身份的首次响应并当场提交。空 id 什么都不做；同一个 id 先到的那条为准。"""
    if not request_id:
        return
    conn.execute(
        "INSERT OR IGNORE INTO sync_request (user_id, request_id, result_json) VALUES (?, ?, ?)",
        (user_id, request_id, json.dumps(result, ensure_ascii=False)),
    )
    conn.commit()
