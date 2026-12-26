import { useEffect, useRef, useState } from "react";
import { Button, EllipsisText, LoadState, Modal, Notice, PageHeader, Tag } from "../components/ui";
import TimelineDrawer from "../components/TimelineDrawer";
import { WorkspacePanel } from "../components/WorkspacePanel";
import { ReachoutMasterCard } from "../components/ReachoutMasterCard";
import type { PetPackListing } from "../pets/registry";
import {
  api,
  type KnowledgeScopes,
  type ModelSettings,
  type RoleCard,
  type ToolCatalog,
  type ToolEntry,
} from "../api";
import { useConfirm } from "../hooks/useConfirm";
import { accentFor } from "../lib/accent";
import { scopeError } from "../lib/roleScope";
import { describeError } from '../lib/errors';

const EMPTY_FORM = {
  role_id: "",
  role_name: "",
  system_prompt: "",
  temperature: 0.7,
  model_name: "",
  tool_whitelist: [] as string[],
  knowledge_scopes: [] as string[],
  description: "",
  reachout_enabled: false,
  affinity_enabled: true,
  recall_enabled: true,
  time_pattern_enabled: true,
  file_watch_enabled: true,
  greeting_at: "",
  reachout_keep: 0,
  pet_pack: "",
};

/** 一组工具的复选框：工具名 + 一句话说明（title 悬浮给全文） */
function ToolGroup({
  label,
  entries,
  selected,
  onToggle,
}: {
  label: string;
  entries: ToolEntry[];
  selected: string[];
  onToggle: (name: string) => void;
}) {
  return (
    <div>
      <p className="text-xs font-medium text-slate-500">{label}</p>
      <div className="mt-1 grid grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2">
        {entries.map((t) => (
          <label
            key={t.name}
            className="flex cursor-pointer items-start gap-1.5 text-xs"
            title={t.description ?? ""}
          >
            <input
              type="checkbox"
              checked={selected.includes(t.name ?? "")}
              onChange={() => onToggle(t.name ?? "")}
              className="mt-0.5"
            />
            <span className="min-w-0">
              <code className="text-11 text-slate-700">{t.name}</code>
              <span className="block truncate text-slate-400">{t.description}</span>
            </span>
          </label>
        ))}
      </div>
    </div>
  );
}

export default function RolesPage({
  onOpenThread,
}: {
  /** 事件簿里点某条会话 → 走收件箱那条现成的跳转（App 里它会顺手切到对话页签）。 */
  onOpenThread?: (threadId: string) => void;
} = {}) {
  const [roles, setRoles] = useState<RoleCard[]>([]);
  const [editing, setEditing] = useState<string | null>(null); // null=关闭, ""=新建, 其他=role_id
  // 编辑快照：进入表单那一刻的 form 序列化。返回/取消时脏检查用 —— 全站最大的表单
  // （人设/白名单一大篇）误触一下就全部重填，没有确认说不过去（MemoryPage 同款纪律）。
  const [formSnapshot, setFormSnapshot] = useState("");
  const [form, setForm] = useState(EMPTY_FORM);
  // 事件簿抽屉开在哪个角色上（null=关着）。
  const [timelineFor, setTimelineFor] = useState<{ role_id: string; role_name: string } | null>(
    null,
  );
  // 导出是三选一（带记忆 / 仅卡本体 / 取消）。以前借用 useConfirm 的布尔确认，把
  // 取消/Esc/点遮罩都压成了「只导卡本体」并真的开始下载（三态动作被压成二态）。
  const [exportFor, setExportFor] = useState<RoleCard | null>(null);
  // null=全部工具（后端语义），custom=按勾选的白名单
  const [wlMode, setWlMode] = useState<"all" | "custom">("all");
  const [catalog, setCatalog] = useState<ToolCatalog | null>(null);
  const [backends, setBackends] = useState<string[]>([]);
  /** 全局优先级里排第一那台（= 角色不设时接话的那台）。下拉按设置里那份顺序排，就是为了让
   *  "我在盖过谁"看得见 —— 按供应商标题分组排会让第一档看不出来。 */
  const confirm = useConfirm();
  const [newScope, setNewScope] = useState("");
  const [kbScopes, setKbScopes] = useState<string[]>([]);
  /** 可用的桌宠形象包（`/api/pets`）。读不到 = null，那一格整条不出现（不给死选项）。 */
  const [packs, setPacks] = useState<PetPackListing | null>(null);
  const [status, setStatus] = useState<{ ok: boolean; msg: string } | null>(null);
  const [rolesLoading, setRolesLoading] = useState(true);
  const [rolesLoadErr, setRolesLoadErr] = useState("");
  // ST 卡导入（2026-10-24，2c）：隐藏的 file input 由按钮点开，选完即上传。
  const importInputRef = useRef<HTMLInputElement>(null);
  const [importing, setImporting] = useState(false);
  // 内置示例卡（2026-10-24）：随包发布的规范样例（离线、无许可证雷区），一键导入。
  // ST 官方仓库本身不带成品卡（只有 Seraphina 表情差分与 Eldoria 世界书），所以
  // "示例"是我们按 V2/V1 规范写的——文件名与清单都住在本组件，卡片实体在
  // `public/st-cards/`（构建时进 dist，由后端静态托管，fetch 同源直取）。
  const SAMPLE_CARDS = [
    {
      file: "travel-planner.v2.json",
      label: "凛 · 旅行规划师（V2，含世界书与交替开场白）",
    },
    {
      file: "travel-planner.v2.png",
      label: "凛 · 同一张的 PNG 内嵌卡",
    },
    {
      file: "code-reviewer.v1.json",
      label: "CodeReviewer（V1 平铺老格式）",
    },
  ];
  const [showSamples, setShowSamples] = useState(false);

  async function importSample(file: string) {
    try {
      // 走 api 层而不是裸 fetch：状态码与失败文案归一在 transport 一处（同 lib/limits.ts 那条收口）。
      const blob = await api.fetchSampleCard(file);
      await importCard(new File([blob], file, { type: "application/json" }));
      setShowSamples(false);
    } catch (e) {
      setStatus({ ok: false, msg: `示例卡导入失败：${describeError(e)}` });
      setShowSamples(false);
    }
  }

  async function importCard(file: File) {
    setImporting(true);
    try {
      const form = new FormData();
      form.append("file", file);
      const body = await api.post<{ role: { role_id: string }; report: Record<string, unknown> }>(
        "/api/roles/import",
        form,
      );
      const report = body.report ?? {};
      const dropped = [
        report.mes_example_dropped && `ST 范例段 ${report.mes_example_dropped} 条不导入`,
        report.worldbook_entries_dropped &&
          `世界书 ${report.worldbook_entries_dropped} 条没导（要走知识页）`,
        report.tags_dropped && `标签 ${report.tags_dropped} 个`,
        report.alternate_greetings_dropped && `交替开场白 ${report.alternate_greetings_dropped} 条`,
      ].filter(Boolean);
      const fresh = await load();
      setStatus({
        ok: true,
        msg: `已导入「${body.role.role_id}」${dropped.length ? `（${dropped.join("；")}）` : ""}${
          fresh ? "" : "；列表没刷新出来 —— 点「重试」"
        }`,
      });
    } catch (e) {
      setStatus({ ok: false, msg: `导入失败：${describeError(e)}` });
    } finally {
      setImporting(false);
      if (importInputRef.current) importInputRef.current.value = "";
    }
  }


  /** 读角色表。**返回是否读成功**：写操作之后要据此把"写成功、刷新失败"分开说 ——
   *  从前它自己吞掉错误只写 `rolesLoadErr`，调用方永远看不出刷新失败过。 */
  async function load(): Promise<boolean> {
    setRolesLoading(true);
    setRolesLoadErr("");
    try {
      setRoles(await api.get<RoleCard[]>("/api/roles"));
      return true;
    } catch (e) {
      setRolesLoadErr(describeError(e));
      return false;
    } finally {
      setRolesLoading(false);
    }
  }
  useEffect(() => {
    load().catch((e) => setStatus({ ok: false, msg: `加载失败：${describeError(e)}` }));
    api.get<ToolCatalog>("/api/tools/catalog").then(setCatalog).catch(() => {});
    // 同 PetPage：形状不对就当没读到，那一格整条不出现（不给一个只能选默认的死下拉）。
    api
      .get<PetPackListing>("/api/pets")
      .then((body) => setPacks(Array.isArray(body?.packs) ? body : null))
      .catch(() => setPacks(null));
    api
      .get<ModelSettings>("/api/settings/models")
      // 角色级路由只允许指向**参与对话**的模型（`used_by` 含 chat，派生自服务页的引用行）；
      // 只服务嵌入/重排的行不是推理模型。
      .then((s) => {
        const chat = (s.providers ?? [])
          .flatMap((g) => g.models ?? [])
          .filter((m) => (m.used_by ?? []).includes("chat"))
          .map((m) => m.name ?? "");
        // 下拉按**设置里那份优先级**排（default → fallbacks → 其余没进链的）：这里选的
        // 正是"要不要盖过它"，顺序看不出来就等于盲选。
        const ranked = [s.default, ...(s.fallbacks ?? [])].filter(
          (n): n is string => n !== null && chat.includes(n),
        );
        setBackends([...ranked, ...chat.filter((n) => !ranked.includes(n))]);
      })
      .catch(() => {});
    // 可选作用域的真实来源：已建的知识集合（RAG 真实作用域），让下拉"所见即所得"。
    api
      .get<KnowledgeScopes>("/api/knowledge/scopes")
      .then((s) => setKbScopes(s.scopes ?? []))
      .catch(() => {});
  }, []);

  // 角色卡编辑表单的草稿只活在内存里：页签常驻，但刷新/关页会静默丢。
  // 只有真正脏了才拦，保存成功（快照同步）或卸载即解除。
  useEffect(() => {
    if (editing === null || formSnapshot === JSON.stringify(form)) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [editing, formSnapshot, form]);

  // 失效模型：后端已从对话模型清单里消失、但角色卡仍指向它。下拉不能把它当成
  // 普通选项让用户"重新选一遍"，必须显式标出这份选择已经失效，让人知道是去改还是清空。
  const staleModels =
    form.model_name && !backends.includes(form.model_name) ? [form.model_name] : [];

  // 可选作用域 = 真实已建知识集合 ∪ 现存角色声明过的并集
  const knownScopes = Array.from(
    new Set(roles.flatMap((r) => r.knowledge_scopes || [])),
  );
  const availableScopes = Array.from(
    new Set<string>([...knownScopes, ...kbScopes]),
  )
    .filter((s) => !form.knowledge_scopes.includes(s))
    .sort();

  function toggleTool(name: string) {
    setForm((f) => ({
      ...f,
      tool_whitelist: f.tool_whitelist.includes(name)
        ? f.tool_whitelist.filter((n) => n !== name)
        : [...f.tool_whitelist, name],
    }));
  }

  function toggleScope(name: string) {
    setForm((f) => ({
      ...f,
      knowledge_scopes: f.knowledge_scopes.includes(name)
        ? f.knowledge_scopes.filter((n) => n !== name)
        : [...f.knowledge_scopes, name],
    }));
  }

  function addScope() {
    const name = newScope.trim();
    if (!name) return;
    // 正则与提示语同住 `lib/roleScope.ts`，页面只显示它给的那句话。
    const bad = scopeError(name);
    if (bad) {
      setStatus({ ok: false, msg: bad });
      return;
    }
    setStatus(null);
    setForm((f) => ({
      ...f,
      knowledge_scopes: f.knowledge_scopes.includes(name)
        ? f.knowledge_scopes
        : [...f.knowledge_scopes, name],
    }));
    setNewScope("");
  }

  function openCreate() {
    setEditing("");
    setForm(EMPTY_FORM);
    setFormSnapshot(JSON.stringify(EMPTY_FORM));
    setWlMode("all");
  }

  function openEdit(r: RoleCard) {
    setEditing(r.role_id);
    const next = {
      role_id: r.role_id,
      role_name: r.role_name,
      system_prompt: r.system_prompt,
      temperature: r.temperature,
      model_name: r.model_name || "",
      tool_whitelist: r.tool_whitelist || [],
      knowledge_scopes: r.knowledge_scopes || [],
      description: r.description || "",
      reachout_enabled: !!r.reachout_enabled,
      affinity_enabled: r.affinity_enabled !== false,
      recall_enabled: r.recall_enabled !== false,
      time_pattern_enabled: r.time_pattern_enabled !== false,
      file_watch_enabled: r.file_watch_enabled !== false,
      greeting_at: r.greeting_at ?? "",
      reachout_keep: Number(r.reachout_keep ?? 0),
      pet_pack: r.pet_pack ?? "",
    };
    setForm(next);
    setFormSnapshot(JSON.stringify(next));
    setWlMode(r.tool_whitelist === null ? "all" : "custom");
  }

  /** 放弃编辑的两个出口（返回列表 / 取消）共用：表单脏（与进入时的快照比对不过）
   *  就先确认，点确认才真的丢。 */
  async function exitEditing() {
    if (editing !== null && formSnapshot !== JSON.stringify(form)) {
      const ok = await confirm({
        title: "放弃未保存的修改？",
        body: "这张角色卡改过的内容还没保存，返回会全部丢弃。",
        confirmText: "放弃修改",
        danger: true,
      });
      if (!ok) return;
    }
    setEditing(null);
  }

  async function save() {
    const payload = {
      role_id: form.role_id.trim(),
      role_name: form.role_name.trim(),
      system_prompt: form.system_prompt,
      temperature: Number(form.temperature),
      model_name: form.model_name.trim() || null,
      tool_whitelist: wlMode === "all" ? null : form.tool_whitelist,
      knowledge_scopes: form.knowledge_scopes.length ? form.knowledge_scopes : null,
      description: form.description.trim() || null,
      reachout_enabled: form.reachout_enabled,
      affinity_enabled: form.affinity_enabled,
      recall_enabled: form.recall_enabled,
      time_pattern_enabled: form.time_pattern_enabled,
      file_watch_enabled: form.file_watch_enabled,
      greeting_at: form.greeting_at.trim() || null,
      reachout_keep: form.reachout_keep,
      pet_pack: form.pet_pack,
    };
    try {
      const action = editing ? "已更新" : "已创建";
      if (editing) {
        const { role_id: _omit, ...patch } = payload;
        await api.patch(`/api/roles/${form.role_id}`, patch);
        setStatus({ ok: true, msg: `已更新角色 ${form.role_id}` });
      } else {
        await api.post("/api/roles", payload);
        setStatus({ ok: true, msg: `已创建角色 ${payload.role_id}` });
      }
      setEditing(null);
      // 写成功但刷新失败要分开说：冲进 catch 会让人以为没存上，再存一遍。
      const fresh = await load();
      if (!fresh) {
        const who = editing ? form.role_id : payload.role_id;
        setStatus({ ok: true, msg: `${action}角色 ${who}，但列表没刷新出来 —— 点「重试」` });
      }
    } catch (e) {
      setStatus({ ok: false, msg: `保存失败：${describeError(e)}` });
    }
  }

  async function remove(roleId: string) {
    try {
      await api.del(`/api/roles/${roleId}`);
      const fresh = await load();
      setStatus({
        ok: true,
        msg: fresh ? `已删除 ${roleId}` : `已删除 ${roleId}，但列表没刷新出来 —— 点「重试」`,
      });
    } catch (e) {
      setStatus({ ok: false, msg: `删除失败：${describeError(e)}` });
    }
  }

  async function doExport(role: RoleCard, withMemory: boolean) {
    setExportFor(null);
    try {
      const { blob, filename } = await api.exportRoleCard(
        role.role_id,
        withMemory ? "pinned_active" : undefined,
      );
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      setStatus({
        ok: true,
        msg: `已导出 ${role.role_id}${withMemory ? "（含置顶记忆）" : ""}`,
      });
    } catch (e) {
      setStatus({ ok: false, msg: `导出失败：${describeError(e)}` });
    }
  }

  return (
    <div className="h-full overflow-y-auto p-4 md:p-6">
      <div className="mx-auto max-w-4xl">
        <PageHeader
          title="角色卡"
          subtitle="人设、温度、工具白名单、知识作用域与工作区；内置角色不可删除"
          actions={
            <>
              {/* ST 卡导入（2c）：report 里的对账（ST 范例段不导入、世界书没导）直接进状态栏，
                  对应"卡里有什么东西没跟着来"必须看得见的口径。 */}
              <input
                ref={importInputRef}
                type="file"
                accept=".png,.json"
                className="hidden"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void importCard(file);
                }}
              />
              <Button variant="outline" disabled={importing} onClick={() => importInputRef.current?.click()}>
                {importing ? "导入中…" : "导入 ST 卡"}
              </Button>
              {/* 内置示例卡：一键导入随包样例（不用自己找文件）。重名会 409，状态栏说人话。 */}
              <div className="relative">
                <Button
                  variant="outline"
                  disabled={importing}
                  onClick={() => setShowSamples((v) => !v)}
                  aria-expanded={showSamples}
                  aria-haspopup="menu"
                >
                  示例卡 ▾
                </Button>
                {showSamples && (
                  <div className="absolute right-0 z-20 mt-1 w-72 rounded-lg border border-slate-200 bg-surface p-1.5 shadow-lg">
                    <p className="px-2 pb-1 pt-0.5 text-11 text-slate-400">
                      随包样例，一键导入。
                    </p>
                    {SAMPLE_CARDS.map((sc) => (
                      <button
                        key={sc.file}
                        type="button"
                        disabled={importing}
                        onClick={() => void importSample(sc.file)}
                        className="block w-full rounded px-2 py-1.5 text-left text-xs text-slate-600 hover:bg-slate-200 hover:text-slate-700 disabled:opacity-50"
                      >
                        {sc.label}
                      </button>
                    ))}
                    <button
                      type="button"
                      onClick={() => setShowSamples(false)}
                      className="mt-1 block w-full rounded px-2 py-1 text-left text-11 text-slate-400 hover:bg-slate-100"
                    >
                      关闭示例列表
                    </button>
                  </div>
                )}
              </div>
              <Button onClick={openCreate}>＋ 新建角色</Button>
            </>
          }
        />

        {/* 主动开口总闸（2026-10-30 从记忆页签搬来）：per-role 的开口开关就在下面每张
            角色卡里，全局总闸自然该在它们家门口 —— 记忆页签不该管这件事。 */}
        <div className="mt-3">
          <ReachoutMasterCard />
        </div>

        {status && (
          <Notice className="mt-3" tone={status.ok ? "ok" : "error"}>
            {status.msg}
          </Notice>
        )}

        {/* 编辑态（2026-10-25 用户拍板）：占满注意力 —— 上方给返回条，下方角色列表
            整体隐藏。保存/取消/返回都回列表。 */}
        {editing !== null && (
          <div className="mt-4 flex items-center justify-between">
            <Button
              variant="ghost"
              type="button"
              onClick={() => void exitEditing()}
              title="放弃修改并回到角色列表"
            >
              ← 返回列表
            </Button>
            <span className="text-xs text-slate-400">
              正在编辑：
              <EllipsisText maxClass="max-w-60 inline-block align-bottom" detect className="mx-1 inline font-semibold text-slate-600">
                {form.role_name || form.role_id || "新角色"}
              </EllipsisText>
            </span>
          </div>
        )}
        {editing !== null && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
            className="mt-2 rounded-xl border border-slate-200 bg-surface p-5"
          >
            <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2">
              <label className="block">
                <span className="text-xs text-slate-500">role_id</span>
                <input
                  required
                  disabled={!!editing}
                  value={form.role_id}
                  onChange={(e) => setForm({ ...form, role_id: e.target.value })}
                  pattern="[a-z][a-z0-9_]*"
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm disabled:bg-slate-50"
                />
                {/* 说明降级到输入框下面独占一行：嵌在 label 文字里会把 label 撑成两行，
                    把同排的 role_name 输入框顶歪（用户 2026-10-29：多余注释导致没对齐）。 */}
                <span className="mt-1 block text-11 leading-relaxed text-slate-400">
                  小写字母开头，可用数字/下划线{editing ? "；编辑时不可改" : ""}
                </span>
              </label>
              <label className="block">
                <span className="text-xs text-slate-500">角色名</span>
                <input
                  required
                  value={form.role_name}
                  onChange={(e) => setForm({ ...form, role_name: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </label>
            </div>
            {/* 描述紧跟角色名之后（用户 2026-10-29："描述应该放角色名下面"）：
                它和名字同属"这个角色是谁"，原先沉在表单最底部（第 8 格）。 */}
            <label className="mt-3 block">
              <span className="text-xs text-slate-500">描述</span>
              <input
                value={form.description}
                onChange={(e) => setForm({ ...form, description: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </label>
            <label className="mt-3 block">
              <span className="text-xs text-slate-500">人设规则</span>
              <textarea
                required
                rows={3}
                value={form.system_prompt}
                onChange={(e) => setForm({ ...form, system_prompt: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
              />
            </label>
            <div className="mt-3 grid grid-cols-1 items-start gap-4 sm:grid-cols-2">
              <label className="block">
                <span className="text-xs text-slate-500">temperature（0–1）</span>
                <input
                  type="number"
                  step="0.1"
                  min="0"
                  max="1"
                  value={form.temperature}
                  onChange={(e) => setForm({ ...form, temperature: Number(e.target.value) })}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                />
              </label>
              <label className="block">
                <span className="text-xs text-slate-500">模型</span>
                <select
                  value={form.model_name}
                  onChange={(e) => setForm({ ...form, model_name: e.target.value })}
                  className="mt-1 w-full rounded-lg border border-slate-200 px-3 py-2 text-sm"
                >
                  <option value="">跟随全局优先级</option>
                  {staleModels.map((name) => (
                    <option key={name} value={name}>
                      已失效：{name}
                    </option>
                  ))}
                  {/* 选项不带括号注释（2026-10-31）："哪个是全局第一档"看顺序即可——
                      下拉本身就是按全局优先级排的，第一档就是第二个选项。 */}
                  {backends.map((b) => (
                    <option key={b} value={b}>
                      {b}
                    </option>
                  ))}
                </select>
                {/* 同 role_id 那一格：说明出 label、独占输入框下面一行，两列的输入框才齐。 */}
                <span className="mt-1 block text-11 leading-relaxed text-slate-400">
                  角色级 —— 留空 = 跟「服务」页那份优先级走
                </span>
              </label>
            </div>
            <label className="mt-3 flex cursor-pointer items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={form.reachout_enabled}
                onChange={(e) => setForm({ ...form, reachout_enabled: e.target.checked })}
              />
              <span className="text-slate-600">角色会主动找你（需全局「主动开口」总闸开着）</span>
            </label>
            <div className="mt-2 ml-5 flex flex-col gap-1.5 text-xs">
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.affinity_enabled}
                  disabled={!form.reachout_enabled}
                  onChange={(e) => setForm({ ...form, affinity_enabled: e.target.checked })}
                />
                <span className="text-slate-600">关系驱动·关系数值：聊得够近就主动找你（关掉它下面几档才轮得到）</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.recall_enabled}
                  disabled={!form.reachout_enabled}
                  onChange={(e) => setForm({ ...form, recall_enabled: e.target.checked })}
                />
                <span className="text-slate-600">关系驱动·回忆：记得的事会主动提起（按角色记忆隔离，一天最多一次）</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.time_pattern_enabled}
                  disabled={!form.reachout_enabled}
                  onChange={(e) => setForm({ ...form, time_pattern_enabled: e.target.checked })}
                />
                <span className="text-slate-600">关系驱动·时段规律：按你常互动的时段主动找你</span>
              </label>
              <label className="flex cursor-pointer items-center gap-2">
                <input
                  type="checkbox"
                  checked={form.file_watch_enabled}
                  disabled={!form.reachout_enabled}
                  onChange={(e) => setForm({ ...form, file_watch_enabled: e.target.checked })}
                />
                <span className="text-slate-600">文件事件：任务目录有变化时主动说（需全局「文件事件触发」开着）</span>
              </label>
              {/* 固定时刻问候（2026-10-24，2a）：每天这一时刻主动开口一次，当日只发一次；
                  仍要过静默闸 —— 基线间隔没到就照旧被压，排好的问候不越过"别太吵"纪律。 */}
              <label className="flex items-center gap-2">
                <span className="text-slate-600">固定时刻问候</span>
                <input
                  type="time"
                  value={form.greeting_at}
                  disabled={!form.reachout_enabled}
                  onChange={(e) => setForm({ ...form, greeting_at: e.target.value })}
                  className="rounded border border-slate-200 bg-surface px-2 py-1 text-xs"
                />
                <span className="text-slate-600">
                  每天这个时刻主动找你一次（清空 = 不排）
                </span>
              </label>
              {/* 抽屉"只增不减"的自动侧配套（用户 2026-09-23）：手动侧是抽屉里的 ✕ 与「清空」。
                  删的都是**投递记录**，她说出口的那句话留在对话里 —— 那是她下次开口的依据。 */}
              <label className="flex items-center gap-2">
                <input
                  type="number"
                  min={0}
                  max={1000}
                  value={form.reachout_keep}
                  disabled={!form.reachout_enabled}
                  onChange={(e) =>
                    setForm({ ...form, reachout_keep: Math.max(0, Number(e.target.value) || 0) })
                  }
                  className="w-20 rounded border border-slate-200 bg-surface px-2 py-1 text-xs"
                />
                <span className="text-slate-600">
                  主动消息只留最近 N 条（0 = 不自动删，只手动清）
                </span>
              </label>
              {/* 桌宠形象：选项只来自 `/api/pets` 那份清单（真能渲染的才进来），所以一个包都没有
                  时这一整条不出现 —— 只能选"默认"的下拉是死控件。空值 = 跟随默认包。 */}
              {packs && packs.packs.length > 0 && (
                <label className="flex items-center gap-2">
                  <span className="text-slate-600">桌宠形象</span>
                  <select
                    value={form.pet_pack}
                    onChange={(e) => setForm({ ...form, pet_pack: e.target.value })}
                    className="rounded border border-slate-200 bg-surface px-2 py-1 text-xs"
                  >
                    <option value="">跟随默认包</option>
                    {packs.packs.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.label}
                        {p.source === "user" ? "（本机外挂）" : ""}
                      </option>
                    ))}
                  </select>
                  <span className="text-10 text-slate-400">
                    自己放的素材放 {packs.user_dir}
                    {packs.skipped.length
                      ? ` · ${packs.skipped.length} 个目录没被认（缺图或渲染器不支持）`
                      : ""}
                  </span>
                </label>
              )}
            </div>
            <div className="mt-3">
              <span className="text-xs text-slate-500">工具权限</span>
              <fieldset className="mt-1 flex gap-5 text-sm">
                <legend className="sr-only">工具权限模式</legend>
                <label className="flex cursor-pointer items-center gap-1.5">
                  <input
                    type="radio"
                    name="tool_whitelist_mode"
                    checked={wlMode === "all"}
                    onChange={() => setWlMode("all")}
                  />
                  使用全部工具（含各域工具——白名单为空即全权）
                </label>
                <label className="flex cursor-pointer items-center gap-1.5">
                  <input
                    type="radio"
                    checked={wlMode === "custom"}
                    onChange={() => setWlMode("custom")}
                  />
                  自定义白名单
                </label>
              </fieldset>
            </div>
            {wlMode === "custom" && catalog && (
              <div className="mt-2 space-y-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
                <ToolGroup
                  label="内核工具（所有领域通用）"
                  entries={catalog.kernel ?? []}
                  selected={form.tool_whitelist}
                  onToggle={toggleTool}
                />
                {Object.entries(catalog.domains ?? {}).map(([domain, entries]) => (
                  <ToolGroup
                    key={domain}
                    label={`领域插件：${domain}`}
                    entries={entries as ToolEntry[]}
                    selected={form.tool_whitelist}
                    onToggle={toggleTool}
                  />
                ))}
                {form.tool_whitelist.length === 0 && (
                  <p className="text-xs text-amber-600 dark:text-amber-400">
                    未勾选任何工具 = 该角色没有任何工具可用
                  </p>
                )}
              </div>
            )}
            {/* 工作区（2026-10-30 从角色卡页底部搬进每张卡内部）：**每个角色一份**，
                授权边界跟着角色走 —— 从前是"全局一张卡、所有角色共用同一片目录"，
                那形状下角色之间根本没有边界可言。放在"工具权限"旁边是因为两者回答
                同一个问题："这个角色能碰什么" —— 白名单管**哪些工具**，工作区管**哪些文件**。
                新建态不显示：role_id 还不存在，这一列还没有主人。 */}
            {editing && (
              <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3">
                <WorkspacePanel roleId={form.role_id} />
              </div>
            )}
            {/* 这一块的标题不是 `<label>` 而是 `<div>`（2026-10-29 修误删）：整块曾被一个
                label 包住，浏览器把"点这里任何非控件处"转发给 label 里第一个可标注元素 ——
                正好是第一个作用域 chip 的 ✕。于是点行空白 = 删一个作用域，每点一个。
                一块里装着多个独立控件（chips/下拉/输入框/按钮）时，label 只能包住它的标题文字。 */}
            <div className="mt-3">
              <span className="text-xs text-slate-500">
                知识作用域（声明可检索的范围；不选 = 不可检索）
              </span>
              <div className="mt-1.5 rounded-lg border border-slate-200 bg-slate-50 p-3">
                {/* 已选：可移除的 chips */}
                {form.knowledge_scopes.length > 0 && (
                  <div className="mb-2 flex flex-wrap gap-1.5">
                    {form.knowledge_scopes.map((s) => (
                      <span
                        key={s}
                        className="flex items-center gap-1 rounded-full bg-slate-200 px-2.5 py-1 text-xs text-slate-600"
                      >
                        {s}
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            toggleScope(s);
                          }}
                          title={`移除作用域 ${s}`}
                          aria-label={`移除作用域 ${s}`}
                          className="text-blue-300 hover:text-blue-600 dark:text-blue-400"
                        >
                          ✕
                        </button>
                      </span>
                    ))}
                  </div>
                )}
                {/* 可选作用域下拉：来自真实已建知识集合 + 现存角色声明；选中即加入 */}
                {availableScopes.length > 0 && (
                  <div className="mb-2 flex flex-wrap items-center gap-2">
                    <span className="text-11 text-slate-400">从已有作用域添加：</span>
                    <select
                      value=""
                      onChange={(e) => {
                        if (e.target.value) toggleScope(e.target.value);
                      }}
                      className="rounded-lg border border-slate-200 bg-surface px-2 py-1.5 text-xs text-slate-600"
                    >
                      <option value="">＋ 选择作用域…</option>
                      {availableScopes.map((s) => (
                        <option key={s} value={s}>
                          {s}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
                {/* 仍允许声明一个新作用域（库里还没有的） */}
                <div className="flex gap-2">
                  <input
                    value={newScope}
                    onChange={(e) => setNewScope(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") {
                        e.preventDefault();
                        addScope();
                      }
                    }}
                    placeholder="或新建作用域（如 notes）"
                    className="flex-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
                  />
                  <Button variant="outline" size="sm" type="button" onClick={addScope}>
                    新建
                  </Button>
                </div>
              </div>
              {/* 说明段整段删（2026-10-31 冗余清理）：块标题已写明"声明可检索的范围；
                  不选 = 不可检索"，剩下的"库归内核 / 避免 N×M"是实现侧的事，不进界面。 */}
            </div>
            <div className="mt-4 flex gap-2">
              <Button type="submit">保存</Button>
              <Button variant="ghost" type="button" onClick={() => void exitEditing()}>
                取消
              </Button>
            </div>
          </form>
        )}

        {/* 角色墙（2026-10-25 玻璃重设计）：表格改卡片。角色是产品主角 —— 表格把它
            压成了一行行数据（"role_id / 白名单 / 类型"），卡片才给得起"这是个人"的
            感觉。每张卡：accent 圆点 + 名字 + 一句人设摘要 + 归属标签。 */}
        <div
          className={`mt-4 grid gap-3 sm:grid-cols-2 ${
            editing !== null ? "hidden" : ""
          }`}
        >
          <div className="col-span-full">
            <LoadState
              loading={rolesLoading}
              error={rolesLoadErr}
              onRetry={() => void load()}
              loadingText="正在加载角色卡…"
              empty={roles.length === 0}
              emptyHint="还没有角色卡：点右上角「＋ 新建角色」创建一张，或「导入 ST 卡」。"
            />
          </div>
          {roles.map((r) => {
            const accent = accentFor(r.role_id, r.accent);
            const summary = (r.system_prompt || "").replace(/\s+/g, " ").trim().slice(0, 90);
            return (
              <div
                key={r.role_id}
                className="glass rounded-xl p-4 transition-transform hover:-translate-y-0.5"
                style={{ boxShadow: "inset 3px 0 0 " + accent }}
              >
                <div className="flex items-start gap-2.5">
                  <span
                    className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full"
                    style={{ background: accent }}
                    aria-hidden="true"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-slate-900">
                        {r.role_name}
                      </span>
                      {r.is_builtin ? (
                        <Tag tone="green">内置</Tag>
                      ) : (
                        <Tag tone="slate">自定义</Tag>
                      )}
                    </div>
                    <code className="mt-0.5 block truncate font-mono text-11 text-slate-400">
                      {r.role_id}
                    </code>
                  </div>
                </div>
                {summary && (
                  <p className="mt-2 line-clamp-2 text-xs leading-relaxed text-slate-500">
                    {summary}
                  </p>
                )}
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-11 text-slate-400">
                  <span>模型：{r.model_name || "跟随默认"}</span>
                  <span>
                    工具：
                    {/* `== null` 而非 `=== null`（P1 接上生成类型后 tsc 指出来的）：生成类型
                        如实标出 tool_whitelist 可能**缺失**（后端缺省 = null = 全部），
                        原来的 `=== null` 分支在"键缺失"时会掉进 .length 那条 —— 那是崩溃路径。*/}
                    {r.tool_whitelist == null
                      ? "全部"
                      : r.tool_whitelist.length
                        ? `${r.tool_whitelist.length} 项`
                        : "无"}
                  </span>
                </div>
                <div className="mt-3 flex items-center gap-1.5">
                  <Button
                    variant="ghost"
                    size="sm"
                    type="button"
                    className="text-xs"
                    onClick={() => {
                      openEdit(r);
                    }}
                  >
                    编辑
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    type="button"
                    className="text-xs"
                    onClick={() => setTimelineFor({ role_id: r.role_id, role_name: r.role_name })}
                    title="它主动说过什么、记下/更正过哪些事实、你们哪天开聊（只读）"
                  >
                    事件簿
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    type="button"
                    className="text-xs"
                    onClick={() => setExportFor(r)}
                  >
                    导出
                  </Button>
                  {!r.is_builtin && (
                    <Button
                      variant="ghost"
                      size="sm"
                      type="button"
                      className="text-xs text-red-500 hover:bg-red-50 dark:bg-red-900/30"
                      onClick={async () => {
                        if (await confirm({ title: "删除这个角色卡？", body: "将删除该角色卡（内置角色不可删）。", confirmText: "确认删除", danger: true })) remove(r.role_id);
                      }}
                    >
                      删除
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
        {/* 工作区不再在这里单独成卡（2026-10-30）：用户「应该放到角色卡的每个角色里，
            每个角色可以单独设置工作区」—— 一张全局卡管所有角色，授权边界就没有了归属。
            现在每张角色卡的编辑区里各有一个工作区字段（见上面）。 */}
      </div>
      <TimelineDrawer
        open={timelineFor !== null}
        role={timelineFor}
        onClose={() => setTimelineFor(null)}
        onOpenThread={onOpenThread}
      />
      <Modal
        open={exportFor !== null}
        onClose={() => setExportFor(null)}
        title={exportFor ? `导出「${exportFor.role_name}」为角色卡文件？` : ""}
        footer={
          <>
            <Button variant="outline" type="button" onClick={() => setExportFor(null)}>
              取消
            </Button>
            <Button
              variant="outline"
              type="button"
              onClick={() => exportFor && void doExport(exportFor, false)}
            >
              只导卡本体
            </Button>
            <Button type="button" onClick={() => exportFor && void doExport(exportFor, true)}>
              带记忆导出
            </Button>
          </>
        }
      >
        <p className="text-xs leading-relaxed text-slate-500">
          导出（R1031-13）：记忆永不默认随卡走。「带记忆导出」只带置顶且未失效的记忆行；
          其余记忆永不出门。取消（含 Esc / 点遮罩）不会下载任何文件。
        </p>
      </Modal>
    </div>
  );
}
