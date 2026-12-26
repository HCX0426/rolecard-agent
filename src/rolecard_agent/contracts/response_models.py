"""API 响应模型 —— **自动生成，勿手改**。

生成器：`scripts/tools/gen_response_models.py`（从运行时真实返回反推字段集）。
漂移判据：同一个脚本的 `--check`（CI 每次 push 比对现形状 vs 入库模型）。
手改这份文件 = 下一次生成被覆盖；要改字段集，改端点再重跑生成器。

不可建模（形状随数据变化）的端点：（无）

配套：引用这些模型的端点必须带 `response_model_exclude_unset=True` ——
否则模型会把端点**没给**的缺省键补成 null（实测 pets 的 rows 多出
'listening': None，响应与端点真返回不再逐字一致）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, RootModel, model_serializer, model_validator

#: 记录「端点真给了哪些键」的内部键名（序列化时按它裁剪）。
_GIVEN_KEYS = "__given_keys__"


class _Filled(BaseModel):
    """所有生成模型的公共基类：缺键补 None + 序列化只吐端点真给过的键。

    从前这段在两个方法里各写一遍、又被 64 个模型逐字继承（生成物 2774 行里
    1600 行是它）。抽成基类后每个模型只留一行继承 + 自己的字段。

    行为与逐模型复制时**逐字相同**：两个方法都读 `cls.model_fields` /
    `self.__pydantic_extra__`，不依赖具体类名。
    """

    @model_validator(mode="before")
    @classmethod
    def _fill_missing(cls, data: Any) -> Any:
        """缺键补 None —— 必填字段遇到响应里没有的键时不该炸。

        同时记下**端点真给了哪些键**（_GIVEN_KEYS）：序列化时按它裁剪，
        于是响应与端点真返回逐字一致（补出来的键不会被吐出去）。

        为什么不用 exclude_unset：补的键进了 __fields_set__ ⇒ exclude_unset
        挡不住它（实测 pets 的 rows 多出 'listening': None）。
        """
        if isinstance(data, dict):
            known = set(cls.model_fields)
            given = {k: v for k, v in data.items() if k != _GIVEN_KEYS}
            missing = {k: None for k in known if k not in given}
            merged = {**given, **missing}
            merged[_GIVEN_KEYS] = set(given)
            return merged
        return data

    @model_serializer(mode="wrap")
    def _drop_filled(self, handler: Any):
        """把"补出来的键"裁掉 —— 只留端点真给过的。"""
        data = handler(self)
        given = (self.__pydantic_extra__ or {}).get(_GIVEN_KEYS)
        if given is None:
            return data
        return {k: v for k, v in data.items() if k in given}


class RoleListItem(_Filled):
    """自动生成：RoleListItem（Item 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    role_id: str | None
    user_id: str | None
    role_name: str | None
    system_prompt: str | None
    temperature: float | None
    model_name: Any
    tool_whitelist: list[str] | None
    knowledge_scopes: list[str] | None
    description: str | None
    reachout_enabled: bool | None
    recall_enabled: bool | None
    time_pattern_enabled: bool | None
    affinity_enabled: bool | None
    file_watch_enabled: bool | None
    greeting_at: Any
    reachout_keep: int | None
    pet_pack: str | None
    accent: Any
    workspace_dir: Any
    is_builtin: bool | None
    created_at: str | None
    updated_at: str | None


class ServicesViewRoot(_Filled):
    """自动生成：ServicesViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    services: list[ServicesViewServicesItem] | None


class ServicesViewServicesItem(_Filled):
    """自动生成：ServicesViewServicesItem（servicesItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    key: str | None
    title: str | None
    hint: str | None
    effective: str | None
    effective_kind: str | None
    degraded_from: str | None
    readonly: bool | None
    candidates: list[ServicesViewServicesItem_candidatesItem] | None
    default_backend: str | None
    order_only: bool | None


class ServicesViewServicesItem_candidatesItem(_Filled):
    """自动生成：ServicesViewServicesItem_candidatesItem。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    label: str | None
    kind: str | None
    base_url: str | None
    model: str | None
    enabled: bool | None
    builtin: bool | None
    ref_backend: str | None
    stale: bool | None
    key_masked: str | None
    available: bool | None
    reason: str | None
    order: int | None


class PetsViewRoot(_Filled):
    """自动生成：PetsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    packs: list[PetsViewPacksItem] | None
    skipped: list[PetsViewSkippedItem] | None
    user_dir: str | None
    cubism_core: bool | None
    cubism_core_path: str | None


class PetsViewPacksItem(_Filled):
    """自动生成：PetsViewPacksItem（packsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    label: str | None
    kind: str | None
    rows: PetsViewPacksItem_rows | None
    motions: PetsViewPacksItem_motions | None
    source: str | None
    entry: str | None
    sheet_url: str | None


class PetsViewPacksItem_rows(_Filled):
    """自动生成：PetsViewPacksItem_rows（packsItem_rows 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    listening: int | None
    thinking: int | None


class PetsViewPacksItem_motions(_Filled):
    """自动生成：PetsViewPacksItem_motions（packsItem_motions 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    pass


class PetsViewSkippedItem(_Filled):
    """自动生成：PetsViewSkippedItem（skippedItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    reason: str | None


class ToolsCatalogRoot(_Filled):
    """自动生成：ToolsCatalogRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    kernel: list[ToolsCatalogKernelItem] | None
    domains: ToolsCatalogDomains | None


class ToolsCatalogKernelItem(_Filled):
    """自动生成：ToolsCatalogKernelItem（kernelItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    name: str | None
    description: str | None


class ToolsCatalogDomains(_Filled):
    """自动生成：ToolsCatalogDomains（domains 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    pass


class KnowledgeViewItem(_Filled):
    """自动生成：KnowledgeViewItem（Item 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    scope: str | None
    chunks: int | None
    bytes: int | None
    sources: list[str] | None
    embedder: str | None


class KnowledgeScopesViewRoot(_Filled):
    """自动生成：KnowledgeScopesViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    scopes: list[str] | None


class LocalServiceViewRoot(_Filled):
    """自动生成：LocalServiceViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    base_url: str | None
    running: bool | None
    resident: list[dict[str, Any]] | None
    resident_bytes: int | None
    pinned: bool | None
    is_local: bool | None
    model: str | None


class McpServersViewRoot(_Filled):
    """自动生成：McpServersViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    servers: list[McpServersViewServersItem] | None
    effective_count: int | None


class McpServersViewServersItem(_Filled):
    """自动生成：McpServersViewServersItem（serversItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    display_name: str | None
    transport: str | None
    url: str | None
    headers: McpServersViewServersItem_headers | None
    enabled: bool | None


class McpServersViewServersItem_headers(_Filled):
    """自动生成：McpServersViewServersItem_headers（serversItem_headers 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    Authorization: str | None


class RagMetricsViewRoot(_Filled):
    """自动生成：RagMetricsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    samples: int | None
    rerank_enabled: bool | None
    embedder: str | None
    p50: RagMetricsViewP50 | None
    p95: RagMetricsViewP95 | None
    p99: RagMetricsViewP99 | None


class RagMetricsViewP50(_Filled):
    """自动生成：RagMetricsViewP50（p50 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    embed_ms: Any
    vector_ms: Any
    rerank_ms: Any
    total_ms: Any


class RagMetricsViewP95(_Filled):
    """自动生成：RagMetricsViewP95（p95 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    embed_ms: Any
    vector_ms: Any
    rerank_ms: Any
    total_ms: Any


class RagMetricsViewP99(_Filled):
    """自动生成：RagMetricsViewP99（p99 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    embed_ms: Any
    vector_ms: Any
    rerank_ms: Any
    total_ms: Any


class ReachoutsViewRoot(_Filled):
    """自动生成：ReachoutsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    items: list[ReachoutsViewItemsItem] | None
    unread: int | None
    unread_by_role: ReachoutsViewUnread_by_role | None
    file_watch_pending: int | None
    merge_days: int | None
    quiet: list[ReachoutsViewQuietItem] | None


class ReachoutsViewItemsItem(_Filled):
    """自动生成：ReachoutsViewItemsItem（itemsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: int | None
    role_id: str | None
    role_name: str | None
    text: str | None
    state: str | None
    created_at: str | None
    read_at: Any
    seen_at: Any
    dismissed_at: Any
    thread_id: str | None


class ReachoutsViewUnread_by_role(_Filled):
    """自动生成：ReachoutsViewUnread_by_role（unread_by_role 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    sample_reachable: int | None


class ReachoutsViewQuietItem(_Filled):
    """自动生成：ReachoutsViewQuietItem（quietItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    role_id: str | None
    role_name: str | None
    why: str | None
    next_ok_at: str | None
    streak: int | None
    unread: int | None


class SessionsViewItem(_Filled):
    """自动生成：SessionsViewItem（Item 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    thread_id: str | None
    title: str | None
    role_id: str | None
    role_name: str | None
    role_gone: bool | None
    agent_mode: str | None
    updated_at: str | None
    is_proactive: bool | None
    is_blank: bool | None


class SettingsMemoryViewRoot(_Filled):
    """自动生成：SettingsMemoryViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    enabled: bool | None
    role_id: Any
    category: Any
    content: str | None
    items: list[SettingsMemoryViewItemsItem] | None
    counts: SettingsMemoryViewCounts | None
    active_count: int | None
    limit: int | None
    over_limit: bool | None
    extract_turns: int | None


class SettingsMemoryViewItemsItem(_Filled):
    """自动生成：SettingsMemoryViewItemsItem（itemsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: int | None
    user_id: str | None
    uid: str | None
    role_id: str | None
    text: str | None
    source: str | None
    pinned: bool | None
    hit_count: int | None
    importance: int | None
    category: str | None
    last_hit_at: Any
    invalidated_at: Any
    superseded_by: Any
    created_at: str | None


class SettingsMemoryViewCounts(_Filled):
    """自动生成：SettingsMemoryViewCounts（counts 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    longterm: int | None
    session: int | None
    project: int | None
    self: int | None


class ModelProvidersViewRoot(_Filled):
    """自动生成：ModelProvidersViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    providers: list[ModelProvidersViewProvidersItem] | None


class ModelProvidersViewProvidersItem(_Filled):
    """自动生成：ModelProvidersViewProvidersItem（providersItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    label: str | None
    needs_key: bool | None
    base_url_hint: str | None
    style: str | None
    default_base_url: str | None
    api_key_hint: str | None


class ModelSettingsViewRoot(_Filled):
    """自动生成：ModelSettingsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    default: str | None
    providers: list[ModelSettingsViewProvidersItem] | None
    fallbacks: list[str] | None


class ModelSettingsViewProvidersItem(_Filled):
    """自动生成：ModelSettingsViewProvidersItem（providersItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    provider: str | None
    label: str | None
    base_url: str | None
    style: str | None
    needs_key: bool | None
    has_key: bool | None
    key_masked: str | None
    models: list[ModelSettingsViewProvidersItem_modelsItem] | None


class ModelSettingsViewProvidersItem_modelsItem(_Filled):
    """自动生成：ModelSettingsViewProvidersItem_modelsItem。"""

    model_config = ConfigDict(extra="allow")
    name: str | None
    model: str | None
    num_ctx: int | None
    supports_vision: bool | None
    supports_tools: bool | None
    repeat_penalty: float | None
    frequency_penalty: float | None
    presence_penalty: float | None
    used_by: list[str] | None
    is_default: bool | None


class RuntimeSettingsViewRoot(_Filled):
    """自动生成：RuntimeSettingsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    note: str | None
    groups: list[RuntimeSettingsViewGroupsItem] | None


class RuntimeSettingsViewGroupsItem(_Filled):
    """自动生成：RuntimeSettingsViewGroupsItem（groupsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    key: str | None
    label: str | None
    items: list[RuntimeSettingsViewGroupsItem_itemsItem] | None


class RuntimeSettingsViewGroupsItem_itemsItem(_Filled):
    """自动生成：RuntimeSettingsViewGroupsItem_itemsItem（groupsItem_itemsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    key: str | None
    field: str | None
    label: str | None
    value: str | None
    default: str | None
    changed: bool | None
    overridden: bool | None
    override_value: str | None
    kind: str | None
    choices: list[str] | None
    note: str | None


class ShellReleaseViewRoot(_Filled):
    """自动生成：ShellReleaseViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    available: bool | None
    configured: bool | None


class UpdateCheckViewRoot(_Filled):
    """自动生成：UpdateCheckViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    current: str | None
    latest: Any
    has_update: bool | None
    source: str | None
    url: Any
    file_name: Any
    size_bytes: Any
    error: Any
    notes: Any


class OrphanUploadsViewRoot(_Filled):
    """自动生成：OrphanUploadsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    orphans: list[OrphanUploadsViewOrphansItem] | None
    total_bytes: int | None
    scanned: int | None
    referenced: int | None
    dangling: list[str] | None


class OrphanUploadsViewOrphansItem(_Filled):
    """自动生成：OrphanUploadsViewOrphansItem（orphansItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    name: str | None
    size: int | None
    companion: bool | None


class WorkspaceDirViewRoot(_Filled):
    """自动生成：WorkspaceDirViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    path: str | None
    overridden: bool | None


class WorkspaceTreeViewRoot(_Filled):
    """自动生成：WorkspaceTreeViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    path: str | None
    parent: str | None
    entries: list[WorkspaceTreeViewEntriesItem] | None
    truncated: bool | None


class WorkspaceTreeViewEntriesItem(_Filled):
    """自动生成：WorkspaceTreeViewEntriesItem（entriesItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    name: str | None
    is_dir: bool | None
    size: int | None


class HealthViewRoot(_Filled):
    """自动生成：HealthViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    status: str | None
    version: str | None
    auth_mode: str | None
    error_count_recent: int | None
    build: HealthViewBuild | None
    data_root: str | None
    max_upload_bytes: int | None
    max_image_bytes: int | None


class HealthViewBuild(_Filled):
    """自动生成：HealthViewBuild（build 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    sha: str | None
    built: str | None
    dirty: bool | None


class HealthDeepViewRoot(_Filled):
    """自动生成：HealthDeepViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    status: str | None
    checks: HealthDeepViewChecks | None


class HealthDeepViewChecks(_Filled):
    """自动生成：HealthDeepViewChecks（checks 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    sqlite: HealthDeepViewChecks_sqlite | None
    chroma: HealthDeepViewChecks_chroma | None
    models: HealthDeepViewChecks_models | None


class HealthDeepViewChecks_sqlite(_Filled):
    """自动生成：HealthDeepViewChecks_sqlite（checks_sqlite 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    ok: bool | None
    detail: str | None


class HealthDeepViewChecks_chroma(_Filled):
    """自动生成：HealthDeepViewChecks_chroma（checks_chroma 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    ok: bool | None
    detail: str | None


class HealthDeepViewChecks_models(_Filled):
    """自动生成：HealthDeepViewChecks_models（checks_models 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    ok: bool | None
    detail: str | None


class ApprovalsViewRoot(_Filled):
    """自动生成：ApprovalsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    items: list[ApprovalsViewItemsItem] | None
    pending: int | None


class ApprovalsViewItemsItem(_Filled):
    """自动生成：ApprovalsViewItemsItem（itemsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: int | None
    command: str | None
    cwd: str | None
    role_id: str | None
    role_name: str | None
    thread_id: str | None
    status: str | None
    result: ApprovalsViewItemsItem_result | None
    has_token: bool | None
    decide_token_ttl_seconds: int | None
    created_at: str | None
    updated_at: str | None
    decide_token: str | None


class ApprovalsViewItemsItem_result(_Filled):
    """自动生成：ApprovalsViewItemsItem_result（itemsItem_result 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    exit_code: int | None
    output: str | None
    output_bytes: int | None
    duration_ms: int | None


class AuditViewItem(_Filled):
    """自动生成：AuditViewItem（Item 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: int | None
    ts: str | None
    actor: str | None
    action: str | None
    target: str | None
    detail_json: str | None


class RoleTimelineViewRoot(_Filled):
    """自动生成：RoleTimelineViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    role_id: str | None
    items: list[RoleTimelineViewItemsItem] | None
    next_cursor: str | None
    truncated: bool | None


class RoleTimelineViewItemsItem(_Filled):
    """自动生成：RoleTimelineViewItemsItem（itemsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    kind: str | None
    at: str | None
    text: str | None
    verb: str | None
    from_text: str | None
    thread_id: str | None
    ref_id: int | None


class ChannelsViewRoot(_Filled):
    """自动生成：ChannelsViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    channels: list[ChannelsViewChannelsItem] | None


class ChannelsViewChannelsItem(_Filled):
    """自动生成：ChannelsViewChannelsItem（channelsItem 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    id: str | None
    label: str | None
    enabled: bool | None
    running: bool | None
    blocked_reason: str | None
    role_id: str | None
    inflight_turns: int | None
    messages_sent: int | None


class SessionThreadViewRoot(_Filled):
    """自动生成：SessionThreadViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    thread_id: str | None
    user_id: str | None
    role_id: str | None
    role_name: str | None
    model_name: Any
    agent_mode: str | None


class SessionTurnViewRoot(_Filled):
    """自动生成：SessionTurnViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    inflight: Any


class SessionMessagesViewRoot(_Filled):
    """自动生成：SessionMessagesViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    messages: list[dict[str, Any]] | None
    total: int | None
    limit: int | None
    truncated: bool | None
    inflight: Any


class SessionContextViewRoot(_Filled):
    """自动生成：SessionContextViewRoot（ 的对象形状）。"""

    model_config = ConfigDict(extra="allow")
    trimmed: int | None
    kept: int | None
    budget: int | None


class RoleList(RootModel[list[RoleListItem]]):
    """/api/roles 的顶层形状（数组包一层只为给它一个名字）。"""


class ServicesView(RootModel[ServicesViewRoot]):
    """/api/services 的顶层形状（数组包一层只为给它一个名字）。"""


class PetsView(RootModel[PetsViewRoot]):
    """/api/pets 的顶层形状（数组包一层只为给它一个名字）。"""


class ToolsCatalog(RootModel[ToolsCatalogRoot]):
    """/api/tools/catalog 的顶层形状（数组包一层只为给它一个名字）。"""


class KnowledgeView(RootModel[list[KnowledgeViewItem]]):
    """/api/knowledge 的顶层形状（数组包一层只为给它一个名字）。"""


class KnowledgeScopesView(RootModel[KnowledgeScopesViewRoot]):
    """/api/knowledge/scopes 的顶层形状（数组包一层只为给它一个名字）。"""


class LocalServiceView(RootModel[LocalServiceViewRoot]):
    """/api/local-service 的顶层形状（数组包一层只为给它一个名字）。"""


class McpServersView(RootModel[McpServersViewRoot]):
    """/api/mcp/servers 的顶层形状（数组包一层只为给它一个名字）。"""


class RagMetricsView(RootModel[RagMetricsViewRoot]):
    """/api/rag/metrics 的顶层形状（数组包一层只为给它一个名字）。"""


class ReachoutsView(RootModel[ReachoutsViewRoot]):
    """/api/reachouts 的顶层形状（数组包一层只为给它一个名字）。"""


class SessionsView(RootModel[list[SessionsViewItem]]):
    """/api/sessions 的顶层形状（数组包一层只为给它一个名字）。"""


class SettingsMemoryView(RootModel[SettingsMemoryViewRoot]):
    """/api/settings/memory 的顶层形状（数组包一层只为给它一个名字）。"""


class ModelProvidersView(RootModel[ModelProvidersViewRoot]):
    """/api/settings/model-providers 的顶层形状（数组包一层只为给它一个名字）。"""


class ModelSettingsView(RootModel[ModelSettingsViewRoot]):
    """/api/settings/models 的顶层形状（数组包一层只为给它一个名字）。"""


class RuntimeSettingsView(RootModel[RuntimeSettingsViewRoot]):
    """/api/settings/runtime 的顶层形状（数组包一层只为给它一个名字）。"""


class ShellReleaseView(RootModel[ShellReleaseViewRoot]):
    """/api/shell-release 的顶层形状（数组包一层只为给它一个名字）。"""


class UpdateCheckView(RootModel[UpdateCheckViewRoot]):
    """/api/update-check 的顶层形状（数组包一层只为给它一个名字）。"""


class OrphanUploadsView(RootModel[OrphanUploadsViewRoot]):
    """/api/uploads/orphans 的顶层形状（数组包一层只为给它一个名字）。"""


class WorkspaceDirView(RootModel[WorkspaceDirViewRoot]):
    """/api/workspace/dir 的顶层形状（数组包一层只为给它一个名字）。"""


class WorkspaceTreeView(RootModel[WorkspaceTreeViewRoot]):
    """/api/workspace/tree 的顶层形状（数组包一层只为给它一个名字）。"""


class HealthView(RootModel[HealthViewRoot]):
    """/api/health 的顶层形状（数组包一层只为给它一个名字）。"""


class HealthDeepView(RootModel[HealthDeepViewRoot]):
    """/api/health/deep 的顶层形状（数组包一层只为给它一个名字）。"""


class ApprovalsView(RootModel[ApprovalsViewRoot]):
    """/api/approvals 的顶层形状（数组包一层只为给它一个名字）。"""


class AuditView(RootModel[list[AuditViewItem]]):
    """/api/audit 的顶层形状（数组包一层只为给它一个名字）。"""


class DomainsView(RootModel[list[dict[str, Any]]]):
    """/api/domains 的顶层形状（数组包一层只为给它一个名字）。"""


class RoleTimelineView(RootModel[RoleTimelineViewRoot]):
    """/api/roles/{role_id}/timeline 的顶层形状（数组包一层只为给它一个名字）。"""


class ChannelsView(RootModel[ChannelsViewRoot]):
    """/api/channels 的顶层形状（数组包一层只为给它一个名字）。"""


class SessionThreadView(RootModel[SessionThreadViewRoot]):
    """/api/session/{thread_id} 的顶层形状（数组包一层只为给它一个名字）。"""


class SessionTurnView(RootModel[SessionTurnViewRoot]):
    """/api/session/{thread_id}/turn 的顶层形状（数组包一层只为给它一个名字）。"""


class SessionMessagesView(RootModel[SessionMessagesViewRoot]):
    """/api/session/{thread_id}/messages 的顶层形状（数组包一层只为给它一个名字）。"""


class SessionContextView(RootModel[SessionContextViewRoot]):
    """/api/session/{thread_id}/context 的顶层形状（数组包一层只为给它一个名字）。"""
