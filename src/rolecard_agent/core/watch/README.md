# core/watch

工作区文件事件：`file_watch.py` 管快照扫描、状态读写与变化汇总；`parent_watch.py`
管父目录监视（新建子目录时及时挂上监视）。

## 入口

- `file_watch.py:70` 的 `FileEvent` / `WatchState`，以及 `scan_snapshot` / `load_state`。
- `parent_watch.py`：父目录循环（入口以定义处为准）。

## 职责

管：文件快照比对、监视状态持久化、父目录追踪。

不管：
- 文件变化触发谁开口 → `features/reachout/triggers.py`。
- 角色的工作区授权边界 → `roles` 与 `core/tools`（目录外一律拒绝）。

## 依赖

- 依赖：`base`、`storage`、`config`。
- 被依赖：`api/main.py`（`register_background` 启停）、`features/reachout/`（读变化）。

## 接口

`FileEvent`、`WatchState`、`scan_snapshot`、`load_state` 及 `parent_watch.py` 的入口
（签名以定义处为准）。

## 测试

```powershell
.venv\Scripts\python.exe -m pytest tests/unit/test_file_watch.py -q
.venv\Scripts\python.exe -m pytest tests/unit/test_parent_watch.py -q
```
