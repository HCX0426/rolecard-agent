# core/agent（对话图）

两节点循环（`model -> tools -> model`）的图接线、节点本体、轮次事件、系统提示拼装、输出侧守卫。

## 入口

- 对外：`__init__.py` **只有 docstring、无 `__all__`**，一律按文件导入，例如
  `from rolecard_agent.core.agent.turn import run_turn`。
- 图接线：`graph.py` 的 `build_kernel(...)`（编译并 `compile(checkpointer=...)`）；运行配置 `build_graph_config`。
- 一轮对话：`turn.py` 的 `run_turn(graph, *, graph_input, config, role_summary, ...) -> Iterator[TurnEvent]`
  —— 被 `api/chat.py:32`、`features/channels/qq.py:51` 调用。
- 节点函数由 LangGraph 按名字调：`nodes.py` 的 `call_model` / `execute_tools` / `route_after_model`。
- 历史序列逻辑（纯函数）：`history.py` 的 `trim_history` / `depth_insert_at` —— 按字符预算裁剪、
  并把深度注入落在不拆散工具消息组的位置。`nodes.py` 仍 re-export 旧名字，旧导入面不变。
- 消息形状判定（纯函数）：`message_shape.py` 的 `message_has_image` / `history_has_image` /
  `latest_image_data_url` / `has_output` / `empty_stream_detail` / `plain_message` —— 只读消息对象上的
  字段，给消息进来、给判词或字符串出去。`nodes.py` 仍 re-export 旧名字（`_has_output` 等）。
- 工具循环计数（纯函数）：`tool_repeat.py` 的 `consecutive_same_calls` 与熔断常量
  （`MAX_REPEATED_TOOL_CALLS` / `TOOL_LOOP_BREAK`）—— 只沿消息序列往回数，不碰 ctx。`nodes.py` re-export。
- 模型构造：`graph.py` 的 `build_model(settings, backend_name=None, temperature=None)`，被 `core/bootstrap.py:39` 调用。

## 职责

管：图的形状与步数上限、节点逻辑（拼 prompt → `bind_tools` → 调模型 → 过守卫 → 跑工具 → 路由）、
轮次事件的结构化产出、系统提示的分层拼装、输出侧硬闸、思考内容捕获（`ReasoningAwareChatOpenAI`）。

不管：**HTTP、SSE 成帧、鉴权 —— 在 `api/`**；工具对象的构造与注册、两段过滤的数据结构 —— 在 `core/tools`；
装配顺序与热重建 —— 在 `core/assembler.py` / `core/bootstrap.py`；审批状态机、线程锁、线程池、记忆读取器
的实现 —— 在 `core/common`、`core/memory`；模型配置的读写与合成 —— 在 `core/model_settings`。

## 依赖

实测 `rg -n "from \.\.|from rolecard_agent" src/rolecard_agent/core/agent`：

- 子包内（**单向，无环**）：`graph` → `nodes` / `state` / `openai_reasoning`（`graph.py:266` 延迟导入避环）；
  `nodes` → `guard` / `prompts` / `state` / `history` / `message_shape` / `tool_repeat`；
  `turn` → `graph`（`MODEL_NODE` / `TOOLS_NODE`）/ `guard` / `nodes`。
  `guard.py`、`prompts.py`、`state.py`、`message_shape.py`、`tool_repeat.py` 不 import 同包任何模块。
- 依赖 `core.tools`：`graph.py` 与 `nodes.py` 各取 `registry.ToolRegistry`，`nodes.py` 另取 `errors.ToolExecutionError`。
- 依赖 `core.common`：`clock.utc_now`、`anti_repeat.clean_repeated_spans`、`pools`（`make_pool` / `submit_with_context`）、
  `thread_locks`（`stop_requested` 及锁）、`usage`（`TokenUsage` / `usage_from_metadata`）。
- 依赖 `core.memory.current_role_id_ctx`、`core.model_settings.client_style`、`core.plugins.PluginService`、`roles.service.RoleCardService`。
- 依赖 `base`：`identity`（`bound_user` / `resolve_instance_identity`）、`observability`（`Tracer` / `TraceEvent` / `timer` / `scrub_endpoints`）、
  `scopes`（`role_knowledge_scopes_ctx` / `turn_image_ctx`）、`text.text_of`；依赖 `config`（`Settings` / `ChatModelNotSet`）。
- 外部：`langgraph`（`StateGraph` / `START` / `END` / `BaseCheckpointSaver` / `add_messages`）、
  `langchain_core`（`RunnableConfig`、`AnyMessage` 等消息类型）、`langchain_openai.ChatOpenAI`、`typing_extensions.TypedDict`。
- 被依赖：`api.chat`、`api.main`、`api.routers.sessions`、`core.assembler`、`core.bootstrap`、
  `features.proactive`、`features.channels.qq`、`features.reachout.triggers`。
- 方向契约在 `pyproject.toml` 的 `[tool.importlinter]`（第二条 `acyclic_siblings` 覆盖「包内无环」）。

## 接口

只有 `openai_reasoning.py` 声明了 `__all__`，其余以定义处签名为准：

- `graph`：`MODEL_NODE = "model"`、`TOOLS_NODE = "tools"`、`DEFAULT_AGENT_MAX_STEPS = 25`、
  `build_graph_config(thread_id, settings=None, *, agent_mode=False) -> dict`、
  `build_kernel(*, model, registry, roles, tracer=None, settings=None, checkpointer=None, plugins=None,
  model_resolver=None, memory_provider=None, vision_probe=None, settings_resolver=None) -> Any`、
  `build_model(settings, backend_name=None, temperature=None) -> ChatLike`
- `guard`：`BLOCKED_RESPONSE`、`GuardResult(allowed: bool, reasons: tuple[str, ...] = (), rewritten: str | None = None)`、
  `check(text: str) -> GuardResult`（fail-closed：守卫自己抛错 = 拦下）
- `nodes`：`ChatLike`（Protocol，方法 `bind_tools` / `invoke` / `stream`）、`KernelContext`（dataclass，字段见定义处）、
  `call_model(state, ctx, config=None) -> dict`、`execute_tools(state, ctx) -> dict`、`route_after_model(state) -> str`、
  `trim_history(messages, max_chars) -> tuple[list, int]`、`turn_context`、`turn_settings(ctx, owner=None) -> Settings`、
  异常 `ToolTimeout` / `VisionNotSupported` / `TurnStopped` / `EmptyModelStream`、
  常量 `TOOL_OFFLINE` / `TOOL_DENIED` / `TOOL_FAILED` / `TOOL_LOOP_BREAK` / `MAX_REPEATED_TOOL_CALLS = 3` / `MAX_TOOL_RETRIES = 2`
- `state`：`AgentState(TypedDict, total=False)`（`messages` / `thread_id` / `user_id` / `current_role_id` / `model_name` /
  `agent_mode` / `enabled_domains` / `tool_epoch` / `retry_count` / `context_trimmed` / `context_kept`）、
  `now_ts() -> str`、`new_state(*, thread_id, user_id, current_role_id, model_name=None, agent_mode="chat", enabled_domains=None, tool_epoch=1) -> dict`
- `message_shape`：`message_has_image(message) -> bool`、`history_has_image(messages) -> bool`、
  `latest_image_data_url(messages) -> str | None`、`has_output(message) -> bool`、
  `empty_stream_detail(message, blocks) -> str`、`plain_message(chunk: AIMessageChunk) -> AIMessage`
- `tool_repeat`：`MAX_REPEATED_TOOL_CALLS = 3`、`TOOL_LOOP_BREAK`、
  `consecutive_same_calls(messages, call) -> int`（`messages` 末条应是本次调用所在那条）
- `prompts`：`GLOBAL_SAFETY_PROMPT`、`MEMORY_HEADER`、`AGENT_PLAN_HEADER` / `AGENT_PLAN_PROMPT`、
  `IMAGE_GROUNDING_HEADER` / `IMAGE_GROUNDING_PROMPT`、`VOICE_DEPTH_PROMPT`、`DEPTH_INJECT_FROM_END = 4`、
  `render_image_grounding(has_image) -> str`、`render_agent_plan(agent) -> str`、`render_memory(memory) -> str`、
  `build_system_prompt(role_prompt, *, memory=None, agent=False, has_image=False) -> str`
- `turn`：`WINDOW = 32`、`EVENT_TYPES: tuple[str, ...]`、事件类 `Start` / `Thinking` / `Token` / `ToolCall` / `ToolResult` /
  `MessageReplace` / `ContextTrimmed` / `AnsweredBy` / `Error` / `End`、`StreamingGuard`、`model_error_detail(exc) -> str`、
  `VISION_MISMATCH_DETAIL`、`EMPTY_STREAM_DETAIL`、`run_turn(...) -> Iterator[TurnEvent]`（签名见上）
- `openai_reasoning`：`__all__ = ["ReasoningAwareChatOpenAI"]`、`ReasoningAwareChatOpenAI(ChatOpenAI)`

## 测试

实测 25 个测试文件 import 了 `rolecard_agent.core.agent`（`rg -n '^\s*(from|import) rolecard_agent\.core\.agent' tests/`），
其中 `tests/unit/test_rag.py` 是借 `KernelContext` / `execute_tools` 测工具侧，其余 24 个归属本子包。

`pytest tests/unit/test_guard.py tests/unit/test_chat_guard.py tests/unit/test_prompts.py tests/unit/test_openai_reasoning.py -q`
`pytest tests/unit/test_nodes.py tests/unit/test_agent_step_limit.py tests/unit/test_turn_stop.py tests/unit/test_inflight_turn.py -q`
`pytest tests/unit/test_thinking_events.py tests/unit/test_thread_locks.py tests/unit/test_usage.py tests/unit/test_chat_epoch.py -q`
`pytest tests/unit/test_clock.py tests/unit/test_model_kwargs.py tests/unit/test_model_client_timeout.py -q`
`pytest tests/unit/test_frontend_contract.py tests/unit/test_eval_blocked_assertion.py tests/unit/test_bootstrap.py -q`
`pytest tests/unit/test_config.py tests/unit/test_text_of.py -q`
`pytest tests/unit/test_message_shape.py -q`（形状判定：只有图零字算产出、分块必须搬成普通消息）
`pytest tests/unit/test_tool_repeat.py -q`（循环计数：工具结果行不算间隔、用户消息截断、参数顺序不算不同）
`pytest tests/integration/test_graph_routing.py tests/integration/test_cloud_only_shape.py -q`
`pytest tests/integration/test_checkpoint_prune.py tests/integration/test_two_identities.py -q`

断言要点：安全规则永远排在 prompt 最后（`test_safety_rules_come_last`）；守卫 fail-closed
（`test_fails_closed_when_the_guard_itself_breaks`）；system prompt 不进 checkpoint
（`test_system_prompt_never_enters_the_checkpoint`）；白名单在 `bind_tools` 之前生效
（`test_whitelist_is_applied_before_binding`）；工具从注册表消失降级为 offline 而非抛错；
步数上限按 `settings.agent_max_steps` 取值、`agent_mode` 加倍。

全量：`pytest tests/unit -q -n 4 -m "not duplicated"`。
