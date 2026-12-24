# core.proactive（主动开口的机制件）

角色主动找用户说话所依赖的**机制**：会话身份、per-role 状态、未收尾话题、事件簿。

## 入口

- 会话身份：`proactive_thread.proactive_thread_id(role_id, *, user_id)`、
  `proactive_thread_title(role_name)`、`ensure_proactive_thread(...)`。所有需要「这条主动
  消息属于哪个会话」的地方都调它，`api/routers/sessions.py` 与 `features/reachout/inbox.py` 是主要调用方。
- 状态：`proactive_state.get_state` / `save_state` / `save_open_threads` / `record_recall_open` /
  `record_interaction`，值对象 `ProactiveState`。`features/reachout/scheduler.py`、
  `triggers.py`、`__init__.py` 用它记「上次主动开口是什么时候、开了哪些话题」。
- 未收尾话题：`open_threads.find_open_threads(turns, model)`（要模型，异步且可失败）与
  `open_threads.parse_open_threads(reply, *, limit=MAX_OPEN_THREADS)`（纯解析，可单测）。
- 事件簿：`timeline.build(...)`，`api/routers/roles.py` 调它出一个角色的只读时间轴。

## 职责

管：主动会话的**确定性身份**（同一 role+user 永远同一个 thread_id）、per-role 主动状态的读写与
时间戳口径、未收尾话题的解析与截断上限、把三张已有表并成一条只读时间轴。

不管：**是否该开口**（触发策略在 `features/reachout`）、**发什么内容**（文案生成在
`features/proactive.py`）、**推送通道**（`features/reachout` 的投递侧）、**UI 文案**——
时间轴只给 `kind` + `verb`，中文动词归界面（后端替界面造句，改措辞时就得改两处）。

## 依赖

- 依赖：`storage.db.SqlConnection`（全部 SQL）、`core.proactive.proactive_thread`（`timeline`
  内部复用它算 thread_id）。**子包内部无环**。
- 被依赖：`features.proactive`、`features.reachout`（`__init__` / `triggers` / `scheduler` /
  `quiet` / `inbox`）、`api.routers.roles`、`api.routers.sessions`。

## 接口

从定义处抄：

- `proactive_thread.proactive_thread_id(role_id: str, *, user_id: str) -> str`
- `proactive_thread.proactive_thread_title(role_name: str)`
- `proactive_thread.ensure_proactive_thread(...)`
- `proactive_state.ProactiveState`、`get_state(conn, role_id, *, user_id) -> ProactiveState`、
  `save_state(conn, state, *, user_id) -> None`、`save_open_threads(...)`、
  `record_recall_open(...)`、`record_interaction(...)`
- `open_threads.parse_open_threads(reply, *, limit=MAX_OPEN_THREADS) -> list[str]`
- `open_threads.find_open_threads(turns: str, model: Any) -> list[str] | None`
- `timeline.build(...)`；常量 `timeline.KINDS`、`timeline.KIND_ORDER`

两条口径写在 `timeline.py` 顶部，改动前先读：记忆条目的 `created_at` 是**被记下的时间**，
动词只能是「记下 / 更正」；只有主动会话真的存在才给跳转目标。

## 测试

- 单子包：`pytest tests/unit -q -k "proactive or open_threads or timeline"`
- 具体文件：`tests/unit/test_open_threads.py`、`test_timeline.py`、`test_reachout.py`、
  `test_reachout_ownership.py`、`test_bootstrap.py`
- 接口层：`tests/test_proactive_echo.py`、`tests/test_api.py`、`tests/unit/test_roles_service.py`
- 断言口径：thread_id 对同一 role+user 稳定、时间轴 `truncated` 如实上报、没有会话时不给跳转 id。
