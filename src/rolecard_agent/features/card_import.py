"""SillyTavern 角色卡导入器（2026-10-24，2c）—— 站在协议上借 ST 的卡生态。

**为什么是"解析成自家的卡"而不是"跑 ST"**：ST 的卡格式（PNG 内嵌 JSON 的 chara 规范）
是公开的事实标准，而 ST 本体是给人用的扮演前端 —— 导入**数据格式**零上游依赖
（AGPL 也不沾），这是 2026-10-24 架构对话里定下的边界："依赖协议，不依赖框架"。

**字段映射表**（改映射前先读；`report` 里逐项留痕，绝不静默丢）：

  ST 字段                    → RoleCard            说明
  name                       → role_name + role_id   role_id 是 slug 化的（见 `_slugify_role_id`）
  description                → system_prompt 【人设】
  personality                → system_prompt 【性格】
  scenario                   → system_prompt 【场景】
  system_prompt (v2)         → system_prompt 开头     ST 的显式覆盖段，有就放在最前
  first_mes                  → system_prompt 【开场白】  内核没有"第一句话"概念，作为参考段落保留
  mes_example                → **不导入**，report 计数   行为范例这条通道已整条删除（2026-11-06）：
                                                        卡只带人设，范例不进提示词也不进库
  creator_notes              → description
  character_book（世界书）    → **不导入**，report 计数  知识要走本仓的 RAG（知识页上传建作用域），
                                                       卡导入不该悄悄建向量库
  tags / extensions / 其它    → report 计数，不导入

**例外：`extensions.rolecard_agent` 是自家信封，读**（2026-12-27）。上面那条"extensions 不导入"
说的是 ST 生态里各家自定的扩展字段 —— 那些没有对应物，只能计数。但本仓自己写的
`extensions.rolecard_agent` 不是第三方扩展，它是**导出侧为往返保留的那半张卡**：光靠 ST 的七个
正文字段，`role_id` / `temperature` / `model_name` / 工具白名单 / 知识作用域 / 桌宠包 / 主动消息
这一批参数全落在路上 —— 实测导出再导入，`elysia` 变 `st_27c11479`、0.8 变 0.7、桌宠与主动消息
直接消失。所以信封**只读不认的字段仍然计数**，认的字段按下面的表恢复：

  extensions.rolecard_agent.role_id          → role_id（形状不合 `ROLE_ID_PATTERN` 就退回 slug）
  extensions.rolecard_agent.system_prompt    → system_prompt（逐字，不再套【人设】段落标签）
  extensions.rolecard_agent.temperature      → temperature（0..1 之外退回默认）
  extensions.rolecard_agent.model_name       → model_name
  extensions.rolecard_agent.tool_whitelist   → tool_whitelist（None = 全开，与库里的语义一致）
  extensions.rolecard_agent.knowledge_scopes → knowledge_scopes
  extensions.rolecard_agent.pet_pack         → pet_pack
  extensions.rolecard_agent.accent           → accent
  extensions.rolecard_agent.workspace_dir    → workspace_dir
  extensions.rolecard_agent.greeting_at      → greeting_at
  extensions.rolecard_agent.reachout_* 等五个开关 → 同名字段

信封里**没有**的键一律走原来的默认值 —— 别家产的 ST 卡不带这个信封，那条老路一个字没变。

PNG 卡：tEXt 块 keyword `chara`（V1/V2）或 `ccv3`（V3）+ base64(JSON)。**ccv3 优先**
（ST 规范要求读取方在两块并存时优先 ccv3，且 ccv3 的 `data` 与 V2 同构，落同一张
映射表；report 的 `spec` 字段如实记来路）。
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from typing import Any

from rolecard_agent.roles.models import RoleCardCreate

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class CardImportError(ValueError):
    """卡数据读不进来（不是 PNG / 不是 JSON / PNG 里没有卡块 / 缺 name）。"""


@dataclass(frozen=True, slots=True)
class CardImportResult:
    """解析产物：可创建的卡 + 一份"哪些东西去了哪 / 哪些被丢了"的对账单。

    `memory` 是**随卡带来的记忆条目**（只有自家信封带得出它），解析器只负责把它原样
    交出来、不碰数据库 —— 落库由路由层用 `memory.add_item` 做，那是记忆模块的唯一
    写入入口（它自带"完全相同文本不重复插入"）。空列表 = 这份卡没带记忆，是默认形状。
    """

    card: RoleCardCreate
    report: dict[str, Any] = field(default_factory=dict)
    memory: list[dict[str, Any]] = field(default_factory=list)
    #: 关系数值（好感度等）。`None` = 这份卡没带，调用方不该动目标库里已有的那一行。
    relationship: dict[str, Any] | None = None
    #: 会话与消息。空列表 = 这份卡没带历史。
    sessions: list[dict[str, Any]] = field(default_factory=list)
    #: 她主动说过的话（收件箱）。空列表 = 这份卡没带。
    inbox: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------- 载体层（PNG / JSON）


def _chara_json_from_png(raw: bytes) -> dict[str, Any]:
    """PNG 的 tEXt 块里找角色卡 JSON：**ccv3 优先，`chara` 兜底**（R1031-14）。

    ST 规范（character-card-spec-v3）写明 PNG 可以同时带 `ccv3` 与 `chara` 两块、
    读取方应当优先 ccv3 —— 新版 ST 导出的卡大多两块都有；从前只认 `chara`，
    撞上"只有 ccv3 块"的新卡会报"没有卡数据块（它可能只是一张普通图片）"，
    对用户是双重误导。ccv3 的 JSON 与 V2 同构（`{spec, data}`），落进同一张映射表。
    """
    chara_text: bytes | None = None
    ccv3_text: bytes | None = None
    pos = 8  # 跳过 PNG 签名
    while pos + 8 <= len(raw):
        length = int.from_bytes(raw[pos : pos + 4], "big")
        chunk_type = raw[pos + 4 : pos + 8]
        chunk_data = raw[pos + 8 : pos + 8 + length]
        if chunk_type == b"tEXt":
            keyword, _, text = chunk_data.partition(b"\x00")
            if keyword == b"chara":
                chara_text = text
            elif keyword == b"ccv3":
                ccv3_text = text
        pos += 12 + length  # 4 长度 + 4 类型 + 数据 + 4 CRC
    chosen = ccv3_text if ccv3_text is not None else chara_text
    if chosen is None:
        raise CardImportError("PNG 里没有角色卡数据块（chara/ccv3 都不在，它可能只是一张普通图片）")
    try:
        decoded = json.loads(base64.b64decode(chosen).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CardImportError(f"PNG 卡数据块解不开（base64/JSON 损坏）：{exc}") from exc
    if not isinstance(decoded, dict):
        raise CardImportError("PNG 卡数据块不是 JSON 对象")
    return decoded


def load_card_bytes(raw: bytes) -> dict[str, Any]:
    """PNG 或裸 JSON → 卡数据 dict。两条载体一个入口，路由层不关心区别。"""
    if raw[:8] == _PNG_SIGNATURE:
        return _chara_json_from_png(raw)
    try:
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise CardImportError("不是 PNG 角色卡，也不是能解析的 JSON") from exc
    if not isinstance(decoded, dict):
        raise CardImportError("卡文件顶层必须是 JSON 对象")
    return decoded


# ---------------------------------------------------------------- 映射层（ST → 本仓）


def _slugify_role_id(name: str) -> str:
    """角色名 → 合法 role_id（`ROLE_ID_PATTERN`：小写字母开头，a-z0-9_，≤64）。

    纯中文名 slug 出来是空串、数字开头也不合法 —— 那就 `st_` + 名字哈希前 8 位：
    确定性（同名同 id，重导撞 409 是对的），不掷骰子。
    """
    import hashlib  # noqa: PLC0415 - 只在中文纯名这一条支路上用

    slug = re.sub(r"[^a-z0-9_]+", "_", name.lower())
    slug = re.sub(r"_+", "_", slug).strip("_")[:63].strip("_")
    if slug and not slug[0].isalpha():
        slug = f"st_{slug}"[:63]
    if not slug:
        slug = f"st_{hashlib.md5(name.encode('utf-8')).hexdigest()[:8]}"
    return slug


def _section(label: str, body: str) -> str:
    return f"【{label}】\n{body.strip()}" if body.strip() else ""


#: 自家信封里认的键 → `RoleCardCreate` 上的同名字段。**这张表就是全部例外**：
#: 不在这张表里的信封键（含第三方写进 `rolecard_agent` 的私货）照旧只计数、不导入。
_ENVELOPE_FIELDS = (
    "temperature",
    "model_name",
    "tool_whitelist",
    "knowledge_scopes",
    "pet_pack",
    "accent",
    "workspace_dir",
    "greeting_at",
    "reachout_enabled",
    "recall_enabled",
    "time_pattern_enabled",
    "affinity_enabled",
    "file_watch_enabled",
    "reachout_keep",
)


def _own_envelope(inner: dict[str, Any]) -> dict[str, Any]:
    """取 `extensions.rolecard_agent` 这个信封；没有、或不是个对象，就回空字典。

    为什么不去 `extensions` 顶层找：ST 生态里 `extensions` 是各家扩展的公共地盘（`depth_prompt`、
    `talkativeness`、`fav` 之类），把那里的键当自家的读，等于把别人的语义抢过来。
    """
    extensions = inner.get("extensions")
    if not isinstance(extensions, dict):
        return {}
    envelope = extensions.get("rolecard_agent")
    return envelope if isinstance(envelope, dict) else {}


def _envelope_role_id(envelope: dict[str, Any], name: str, report: dict[str, Any]) -> str:
    """信封里带了 `role_id` 就沿用它，**形状不合就退回 slug 化**并如实记一笔。

    为什么不再校验一遍就写进库里：`RoleCardCreate` 后面还会校验，但那时抛出来的是一句
    形状错误 —— 卡本身是好的，人只是想让同一个角色回到同一个 id。坏 id 退回 slug 化，
    是"这份卡还能用"，而不是"这份卡废了"。
    """
    from rolecard_agent.roles.models import ROLE_ID_PATTERN

    wanted = envelope.get("role_id")
    if isinstance(wanted, str) and re.fullmatch(ROLE_ID_PATTERN, wanted):
        report["role_id_source"] = "extensions"
        return wanted
    if wanted is not None:
        report["role_id_rejected"] = str(wanted)[:64]
    report["role_id_source"] = "slug"
    return _slugify_role_id(name)


def _envelope_kwargs(envelope: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """信封里认的参数字段 → `RoleCardCreate` 的关键字参数，顺带把丢掉的记进对账单。

    单值字段**只收对得上类型的**（`temperature` 要数字、开关要布尔、其余要字符串或 null）；
    对不上的丢回默认值，并在 `report["envelope_rejected"]` 里留下键名 —— 别家手改过的卡
    不该让整张卡导不进来，但也不许悄悄换成另一个值。

    列表字段（`tool_whitelist` / `knowledge_scopes`）单独一格：它们存进库时是 JSON 列，
    这里给的是解开的 Python 列表，由 `RoleCardCreate` 自己的校验器管形状。
    """
    kwargs: dict[str, Any] = {}
    rejected: list[str] = []
    for key in _ENVELOPE_FIELDS:
        if key not in envelope:
            continue
        value = envelope[key]
        if key in ("tool_whitelist", "knowledge_scopes"):
            if value is None or (
                isinstance(value, list) and all(isinstance(item, str) for item in value)
            ):
                kwargs[key] = value
            else:
                rejected.append(key)
        elif key.endswith("_enabled"):
            # 开关只收真布尔。`"yes"` / `1` 一律不收 —— 从前这类宽松解析会把
            # 别人写的 `"false"`（非空字符串，真值）当成"开着"。
            if isinstance(value, bool):
                kwargs[key] = value
            else:
                rejected.append(key)
        elif key == "reachout_keep":
            # bool 是 int 的子类，先排掉，别让 True 被当成"留 1 条"
            if isinstance(value, int) and not isinstance(value, bool):
                kwargs[key] = value
            else:
                rejected.append(key)
        elif key == "temperature":
            # bool 同上：True 不是 1.0 的温度
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                kwargs[key] = float(value)
            else:
                rejected.append(key)
        elif value is None or isinstance(value, str):
            # null 是"没配过"的合法写法（accent / greeting_at / workspace_dir 都以 null 为默认）
            kwargs[key] = value
        else:
            rejected.append(key)
    if rejected:
        report["envelope_rejected"] = sorted(rejected)
    return kwargs


def parse_sillytavern_card(data: dict[str, Any]) -> CardImportResult:
    """ST 卡 JSON（V2 嵌套 / V1 平铺都认）→ 可创建的卡 + 对账单。"""
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    if not isinstance(inner, dict):
        raise CardImportError("卡里既没有 v2 的 data 对象也不是 v1 平铺形状")
    name = str(inner.get("name") or "").strip()
    if not name:
        raise CardImportError("卡里没有 name —— 没有名字的卡没法挂进角色列表")

    report: dict[str, Any] = {"spec": str(data.get("spec") or "v1"), "source_name": name}
    envelope = _own_envelope(inner)
    role_id = _envelope_role_id(envelope, name, report)

    description = str(inner.get("description") or "").strip()
    personality = str(inner.get("personality") or "").strip()
    scenario = str(inner.get("scenario") or "").strip()
    st_system = str(inner.get("system_prompt") or "").strip()
    first_mes = str(inner.get("first_mes") or "").strip()

    sections = [
        _section("人设", description),
        _section("性格", personality),
        _section("场景", scenario),
    ]
    prompt_parts = [st_system] + [s for s in sections if s]
    if first_mes:
        prompt_parts.append(_section("开场白（首次问候可参考）", first_mes))
    system_prompt = "\n\n".join(p for p in prompt_parts if p).strip()
    # 自家信封带着逐字原文时以它为准：那层【人设】标签是为了把 ST 的散字段拼成一整段人设而加的
    # 段落记号，不是人设的一部分。我们自己的卡本来就是一整段正文，再套一层标签就是"往返一次长一点"。
    # 别家产的卡没有这个键，照旧走上面的拼装。
    verbatim = envelope.get("system_prompt")
    if isinstance(verbatim, str) and verbatim.strip():
        system_prompt = verbatim.strip()
        report["system_prompt_source"] = "extensions"
    if not system_prompt:
        raise CardImportError(
            "卡里没有可用的正文（description / personality / scenario / first_mes 全空）"
        )

    # 范例这条通道已整条删除（2026-11-06）：mes_example 只计数、不进卡，绝不静默丢。
    # 计数 = 非空块数，与删除前解析层"split("<START>") 后滤空"的口径逐字一致。
    report["mes_example_dropped"] = len(
        [b for b in str(inner.get("mes_example") or "").split("<START>") if b.strip()]
    )

    creator_notes = str(inner.get("creator_notes") or "").strip()
    book = inner.get("character_book")
    if isinstance(book, dict):
        entries = book.get("entries")
        report["worldbook_entries_dropped"] = len(entries) if isinstance(entries, list) else 0
    tags = inner.get("tags")
    report["tags_dropped"] = len(tags) if isinstance(tags, list) else 0
    report["alternate_greetings_dropped"] = len(inner.get("alternate_greetings") or [])

    try:
        card = RoleCardCreate(
            role_id=role_id,
            role_name=name,
            system_prompt=system_prompt,
            description=creator_notes or None,
            **_envelope_kwargs(envelope, report),
        )
    except Exception as exc:  # noqa: BLE001 - 形状校验失败要给人话，不能 500
        raise CardImportError(f"卡数据过了映射但没过本仓的形状校验：{exc}") from exc
    report["role_id"] = role_id
    return CardImportResult(
        card=card,
        report=report,
        memory=_envelope_memory(envelope, report),
        relationship=_envelope_relationship(envelope, report),
        sessions=_envelope_sessions(envelope, report),
        inbox=_envelope_inbox(envelope, report),
    )


def _envelope_relationship(
    envelope: dict[str, Any], report: dict[str, Any]
) -> dict[str, Any] | None:
    """信封里的 `relationship`；没有或不认识就回 None（**None 与空字典不是一回事**）。

    回 None = "这份卡没带关系数值"，调用方不该去覆盖目标库里已有的那一行 ——
    把"没带"当成"归零"，会让导入别家卡时把本机的好感度抹掉。
    """
    raw = envelope.get("relationship")
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    affinity = raw.get("affinity")
    if isinstance(affinity, (int, float)) and not isinstance(affinity, bool):
        out["affinity"] = float(affinity)
    elif affinity is not None:
        report.setdefault("relationship_rejected", []).append("affinity")
    for key in ("last_interaction_utc", "calibration_json"):
        value = raw.get(key)
        if value is None or isinstance(value, str):
            out[key] = value
        else:
            report.setdefault("relationship_rejected", []).append(key)
    return out or None


#: 收件箱里认的列（与 `features/reachout/inbox._EXPORT_COLUMNS` 同一份口径）。
_INBOX_FIELDS = (
    "role_name",
    "text",
    "state",
    "created_at",
    "read_at",
    "dismissed_at",
    "fired_by",
    "seen_at",
    "delivered_at",
    "repeat_score",
)


def _envelope_inbox(envelope: dict[str, Any], report: dict[str, Any]) -> list[dict[str, Any]]:
    """信封里的 `inbox`：她主动说过的话。形状不对的计数，不硬塞。

    只收有 `text` 的条目 —— 空文本的行在收件箱里没有意义（界面上就是一行空白）。
    `id` 不收：那是本机自增主键，导进另一台机器后与目标库的序列无关。
    """
    raw = envelope.get("inbox")
    if not isinstance(raw, list):
        return []
    kept: list[dict[str, Any]] = []
    dropped = 0
    for entry in raw:
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            dropped += 1
            continue
        kept.append({name: entry[name] for name in _INBOX_FIELDS if name in entry})
    if dropped:
        report["inbox_dropped"] = dropped
    if kept:
        report["inbox_entries"] = len(kept)
    return kept


def _envelope_sessions(envelope: dict[str, Any], report: dict[str, Any]) -> list[dict[str, Any]]:
    """信封里的 `sessions`：只做形状过滤，坏会话计数进对账单、不硬塞。

    一条会话至少要 `thread_id` 与非空的 `messages` —— 空会话导回去只是噪音。
    """
    raw = envelope.get("sessions")
    if not isinstance(raw, list):
        return []
    kept: list[dict[str, Any]] = []
    dropped = 0
    for entry in raw:
        if not isinstance(entry, dict):
            dropped += 1
            continue
        thread_id = str(entry.get("thread_id") or "").strip()
        messages = entry.get("messages")
        if not thread_id or not isinstance(messages, list) or not messages:
            dropped += 1
            continue
        kept.append(
            {
                "thread_id": thread_id,
                "title": entry.get("title"),
                "model_name": entry.get("model_name"),
                "agent_mode": entry.get("agent_mode"),
                "created_at": entry.get("created_at"),
                "updated_at": entry.get("updated_at"),
                "messages": messages,
            }
        )
    if dropped:
        report["sessions_dropped"] = dropped
    if kept:
        report["sessions"] = len(kept)
        report["messages"] = sum(len(s["messages"]) for s in kept)
    return kept


def _envelope_memory(envelope: dict[str, Any], report: dict[str, Any]) -> list[dict[str, Any]]:
    """把信封里的 `memory` 规整成可落库的条目；形状不对的丢进对账单，不硬塞。

    从前这条**根本没有反向路径**：导出能把记忆写进文件（`?include_memory=...`），
    导入却只读正文与参数，于是"带着记忆导出 → 导入"这一步记忆全掉 —— 而"换机"恰恰
    是唯一需要它的场景（2026-12-27 实测：8 条记忆导回 0 条）。

    只收有 `text` 的条目；`importance` 越界、`category` 不认识这类都由
    `memory.add_item` 自己归一（它对未知层名回 longterm），这里不重写那份口径。

    ⚠ `source` 有 CHECK 约束（`manual`/`chat`/`proactive`/`extract`/`seed` 五选一，
    见 `core/schema.sql`）。从前这里给的是 `"import"` —— 那不是合法值，于是**每一条
    都写不进去**（实测报 `CHECK constraint failed`，卡建成了、记忆一条没有）。
    导进来的条目归 `manual`：`source` 的读法是"这条是谁写的"，而导入是用户亲手
    按下的那一下，不是模型抽出来的。
    """
    raw = envelope.get("memory")
    if not isinstance(raw, list):
        return []
    kept: list[dict[str, Any]] = []
    dropped = 0
    for entry in raw:
        if not isinstance(entry, dict):
            dropped += 1
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            dropped += 1
            continue
        kept.append(
            {
                "text": text,
                "importance": entry.get("importance", 1),
                "category": entry.get("category"),
                "pinned": bool(entry.get("pinned", False)),
                # 认白名单里的值，其余一律 manual —— 别家卡里的 `source` 是自由文本，
                # 照抄进来会撞 CHECK 约束（那会让**整条记忆**写不进去）。
                "source": _memory_source(entry.get("source")),
            }
        )
    if dropped:
        report["memory_entries_dropped"] = dropped
    if kept:
        report["memory_entries"] = len(kept)
    return kept


#: `role_memory_item.source` 的 CHECK 约束允许的五个值（`core/schema.sql`）。
_MEMORY_SOURCES = ("manual", "chat", "proactive", "extract", "seed")


def _memory_source(raw: object) -> str:
    """记忆来源归一：白名单外的值一律当 `manual`（导入是用户亲手按下的那一下）。"""
    text = str(raw or "").strip()
    return text if text in _MEMORY_SOURCES else "manual"


# ---------------------------------------------------------------- 反向映射（本仓 → ST V2）


def build_st_v2_card(
    card: Any,
    memory_items: list[dict[str, Any]] | None = None,
    relationship: dict[str, Any] | None = None,
    sessions: list[dict[str, Any]] | None = None,
    inbox: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """本仓的卡 → ST V2 形状（`spec: "chara_card_v2"`），设计稿 §3 那条"隐私出口"的落地。

    反向映射的取舍（与正向映射表对读）：
      * system_prompt 整体放进 `data.description` —— 正向导入时人设/性格/场景已并进
        system_prompt，反向不猜拆（拆错比不拆更糟），ST 侧拿到的就是完整人格载体；
      * `mes_example` 恒为空串：本仓不再持有范例通道（2026-11-06 整条删除），导出时不编造
        ST 侧的对话示例；
      * creator_notes 放回 `data.creator_notes`；description（本仓的备注字段）以
        `extensions.rolecard_agent.description` 随行，不在 ST 侧占位置；
      * **参数随信封走**（2026-12-27）：ST 那七个正文字段装不下 `model_name`、工具白名单、
        知识作用域、桌宠包、主动消息这些参数，而 `extensions.rolecard_agent` 本来就在文件里 ——
        从前的导出只往里写三个键，导入又只认正文字段，于是"导出再导入"会把这些参数整批丢掉
        （实测 `elysia` → `st_27c11479`、0.8 → 0.7、桌宠与主动消息消失）。现在把
        `RoleCardCreate` 那批字段原样写进信封，正向解析按同一张表读回来，往返才是闭环；
      * **记忆默认不随卡走**：调用方显式给了 `memory_items`（pinned+active，见路由层
        `?include_memory=pinned_active`）才写进 `data.extensions.rolecard_agent.memory`。
        这是设计稿 §3 的原话口径 —— 导出/分享是卡文件的出口，不是记忆的出口。
      * **关系状态与对话历史**（2026-12-27）：`relationship`（好感度等关系数值）与
        `sessions`（该角色的会话与消息）同样只在调用方显式给出时才写。两者都是
        "关于你和她的私事"，与记忆同一条隐私口径 —— 默认一个都不带。
        `inbox`（她主动说过的话）同一条口径。
    """
    data: dict[str, Any] = {
        "name": card.role_name,
        "description": card.system_prompt,
        "personality": "",
        "scenario": "",
        "first_mes": "",
        "mes_example": "",
        "creator_notes": card.description or "",
    }
    envelope: dict[str, Any] = {
        "role_id": card.role_id,
        "description": card.description,
        # 正文同时写一份**逐字原文**：正向解析优先读它，往返才不会有【人设】那层段落标签。
        # 保留 `data.description` 里的同一份是为了 ST 侧照样拿得到完整人格载体 —— 两处各一个用途，
        # 不是同一件事写两遍。
        "system_prompt": card.system_prompt,
    }
    # 参数按 `_ENVELOPE_FIELDS` 逐项照抄（同一张表管两侧）：新增一个字段只改那张表，
    # 导出与导入不会各自漂。`temperature` 不在表里（它是必填有默认值，正向单独认）。
    # `temperature` 也在这张表里 —— 它与其余参数一视同仁，导出与导入共用同一份键名清单。
    for key in _ENVELOPE_FIELDS:
        envelope[key] = getattr(card, key, None)
    extensions: dict[str, Any] = {"rolecard_agent": envelope}
    if memory_items:
        envelope["memory"] = memory_items
    if relationship:
        envelope["relationship"] = relationship
    if sessions:
        envelope["sessions"] = sessions
    if inbox:
        envelope["inbox"] = inbox
    data["extensions"] = extensions
    return {"spec": "chara_card_v2", "spec_version": "2.0", "data": data}
