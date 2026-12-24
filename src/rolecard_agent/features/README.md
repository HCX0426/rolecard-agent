# features

装在内核之上的**产品功能族**：主动开口（reachout / proactive）、上行同步（sync）、桌宠形象包、
外部聊天渠道（QQ）、角色卡导入、数据备份。方向单向向下：`api → domains → features → core`。

## 入口

- `features/__init__.py` 的 docstring 是这一层的总纲（依赖方向与两条纪律，必读）。
- `proactive.py:218` 的 `build_gateway` / `ProactiveGateway`：主动开口的投递与会话上下文网关。
  内核经 `ProactiveGatewayLike` 那个**形状**（不是名字）用它，实例由宿主经
  `build_runtime(proactive_factory=…)` 交进去。
- `reachout/__init__.py`：主动开口的四子模块对外门面（`scheduler.py` 调度、`quiet.py` 静默、
  `triggers.py` 触发评估、`inbox.py` 信箱）。
- `sync.py` + `sync_service.py`：上行同步的数据层（计划）与事务性写入侧（`run_import`）。
- `channels/qq.py` + `channels/binding.py`：QQ 官方机器人「消息进门」。
- `pet_packs.py`、`card_import.py`、`data_backup.py`：三个独立小功能，各一个入口。

## 职责

管：由宿主接线的一族能力——什么时候主动开口、把本地数据打包上送/合并回来、桌宠形象包怎么发现、
外部消息怎么变成一次 `run_turn`、SillyTavern 卡怎么解析、数据目录怎么备份/恢复。

不管：
- 这些功能被内核调用的**那几条缝**（线程 id 算法、会话行切 prompt 素材等纯函数）→ 已下沉 `../core/`，
  因为「跨功能共用的约定不住在这里」。
- 业务表 SQL → `../storage/README.md`；HTTP 协议 → `../api/README.md`。

**两条硬纪律**（写在 `__init__.py`，违反会被 `[tool.importlinter]` 拦）：
1. `features` 可以 import `core`，**`core` 绝不可以 import `features`**。内核要「认识」某功能只能走注册表
   （`Runtime.register_background`：只认 start/stop，不认功能名）或形状协议。
2. 一件功能被内核与接入层共用的「事实面」要**下沉到 `core/`**，否则内核只能反向 import 功能。

## 依赖

- 依赖：`core`、`roles`、`base`、`storage`、`config`。
- 被依赖：`api`（`main.py` 与 `routers/console.py`、`pets.py`、`reachouts.py`、`roles.py`、`sync.py`）。
  **`core` 不依赖本层**——反向那条边构造不出来。
- 新增功能时先问：它需要内核知道它吗？需要就加形状协议到 `core`，不要反向 import。

## 接口

`features/__init__.py` 无 `__all__`，按子模块导入：

- `proactive.__all__ = ["ProactiveGateway", "build_gateway"]`
- `sync.__all__`（`sync.py:452`，17 名）：`HEAD_MESSAGES` `KIND_CARD` `KIND_MEMORY` `KIND_REACHOUT`
  `KIND_THREAD` `SKIP_HAS_IMAGE` `SYNC_KINDS` `Conflict` `SyncItem` `SyncPlan` `auto_moves`
  `collect` `collect_cards` `collect_memories` `collect_reachouts` `collect_threads` `plan`
- `sync_service`：`run_import(conn, *, user_id, graph, settings, items, clear_kinds) -> ImportOutcome`、
  `dump_before_clear`、`clear_rows_for_replace`、`replay_result`、`remember_result`、`ReplaceAborted`
- `reachout.__all__`（`reachout/__init__.py:118`，51 名）分四组：调度（`TICK_SECONDS` `ReachoutScheduler`）、
  静默（`Gate` `quiet_gate` `quiet_status` 与阈值常量）、触发（`trigger_affection` `trigger_recall`
  `trigger_time_pattern` `generate_reachout_text` `format_*`）、信箱（`record_reachout` `list_reachouts`
  `mark_read` `prune_inbox` `proactive_thread_id` `ensure_proactive_thread` 等）
- `pet_packs`：`scan() -> PackScan`、`pack_dir`、`pack_file`、`sheet_path`
- `card_import`：`load_card_bytes`（`:90`）、`parse_sillytavern_card -> CardImportResult`（`:127`）、
  `build_st_v2_card`（`:190`）
- `data_backup`：`backup(dest_dir, *, root=None) -> Path`（`:80`）、`restore(zip_path, into) -> Path`（`:132`）
- `channels.qq`：`QQInbound` `QQTokenManager` `QQCredentials` `QQApi` `QQGatewayLoop` `QQChannelSource`、
  `parse_event`、`send_path`、`outbound_body`；`channels.binding`：`bound_thread(conn, *, channel, peer) -> str | None`（`:20`）、
  `ensure_channel_session`（`:29`）

## 测试

归属（5 个文件）：

`pytest tests/unit/test_backup_data_root.py tests/unit/test_backup_ordering.py tests/unit/test_channel_qq.py -q`
`pytest tests/unit/test_pet_packs.py tests/unit/test_sync_service.py -q`

旁证（覆盖本层的其他测试）：`test_reachout.py`、`test_reachout_scheduled.py`、`test_reachout_ownership.py`、
`test_sync_plan.py`、`test_sync_restore.py`、`test_card_import.py`。

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`