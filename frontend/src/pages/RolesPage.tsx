// 角色卡页（列表 + 编辑 + 导入/导出/删除）。
//
// 这个文件只留**页级的东西**：取数、编辑流程（进入/放弃/保存）、导入导出、状态栏，
// 以及把它们拼成一页。三块能独立成立的已经搬进 `./roles/`：
//   - `RoleForm`       编辑表单（15 个受控字段的渲染）
//   - `RoleWall`       角色墙（卡片网格 + 列表三态）
//   - `SampleCardMenu` 示例卡下拉
//   - `ToolGroup`      一组工具复选框（RoleForm 的子件）
//
// 为什么该拆：改一个表单字段时，同一文件里还放着 EMPTY_FORM、SAMPLE_CARDS 常量和
// ToolGroup 子组件、四十多行 JSX 注释 —— 真的得通读。判据是"改一处要不要通读全文件"，
// 不是行数本身。**状态仍全在本文件**：子组件只拿值 + 回调，不持有任何 state
// （父组件还要读这些值算 staleModels / 翻 payload / 比快照，搬进去就是两份真相）。
//
// 关于回调的稳定性（硬约束 3 的实测）：`load` / `save` / `remove` / `doExport` /
// `exitEditing` / `toggleTool` / `toggleScope` / `addScope` 全是**函数声明**，每次渲染
// 重建、引用每次都变 —— 原样传下去即可（子组件没 memo，引用变化不触发额外渲染，行为与
// 拆之前一致）。这里不顺手加 `useCallback`：那会改动依赖数组的语义，属于改行为。

import { useEffect, useRef, useState } from "react";
import { Button, EllipsisText, Modal, Notice, PageHeader } from "../components/ui";
import TimelineDrawer from "../components/TimelineDrawer";
import { ReachoutMasterCard } from "../components/ReachoutMasterCard";
import type { PetPackListing } from "../pets/registry";
import {
  api,
  type KnowledgeScopes,
  type ModelSettings,
  type RoleCard,
  type ToolCatalog,
} from "../api";
import { useConfirm } from "../hooks/useConfirm";
import { scopeError } from "../lib/roleScope";
import { describeError, failureStatus } from "../lib/errors";
import RoleForm from "./roles/RoleForm";
import RoleWall from "./roles/RoleWall";
import SampleCardMenu from "./roles/SampleCardMenu";
import type { RoleFormValues } from "./roles/types";

const EMPTY_FORM: RoleFormValues = {
  role_id: "",
  role_name: "",
  system_prompt: "",
  temperature: 0.7,
  model_name: "",
  tool_whitelist: [],
  knowledge_scopes: [],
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
  // ST 官方仓库本身不带成品卡，所以"示例"是我们按 V2/V1 规范写的 —— 文件名与清单跟着
  // `SampleCardMenu` 走，卡片实体在 `public/st-cards/`（构建时进 dist，后端静态托管）。
  const [showSamples, setShowSamples] = useState(false);

  async function importSample(file: string) {
    try {
      // 走 api 层而不是裸 fetch：状态码与失败文案归一在 transport 一处（同 lib/limits.ts 那条收口）。
      const blob = await api.fetchSampleCard(file);
      await importCard(new File([blob], file, { type: "application/json" }));
      setShowSamples(false);
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("示例卡导入", e) });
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
      setStatus({ ok: false, msg: failureStatus("导入", e) });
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
    load().catch((e) => setStatus({ ok: false, msg: failureStatus("加载", e) }));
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
      setStatus({ ok: false, msg: failureStatus("保存", e) });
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
      setStatus({ ok: false, msg: failureStatus("删除", e) });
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
      setStatus({ ok: false, msg: failureStatus("导出", e) });
    }
  }

  /** 删除的二次确认（文案与结构从 RoleWall 原样搬来）：确认才真的 DELETE。 */
  async function confirmDelete(roleId: string) {
    if (
      await confirm({
        title: "删除这个角色卡？",
        body: "将删除该角色卡（内置角色不可删）。",
        confirmText: "确认删除",
        danger: true,
      })
    )
      remove(roleId);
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
              <SampleCardMenu
                open={showSamples}
                onOpenChange={setShowSamples}
                importing={importing}
                onPick={importSample}
              />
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
          <RoleForm
            form={form}
            setForm={setForm}
            editing={editing}
            wlMode={wlMode}
            setWlMode={setWlMode}
            catalog={catalog}
            backends={backends}
            packs={packs}
            staleModels={staleModels}
            availableScopes={availableScopes}
            newScope={newScope}
            setNewScope={setNewScope}
            onToggleTool={toggleTool}
            onToggleScope={toggleScope}
            onAddScope={addScope}
            onSubmit={save}
            onCancel={exitEditing}
          />
        )}

        {/* 角色墙（2026-10-25 玻璃重设计）：表格改卡片。角色是产品主角 —— 表格把它
            压成了一行行数据（"role_id / 白名单 / 类型"），卡片才给得起"这是个人"的
            感觉。每张卡：accent 圆点 + 名字 + 一句人设摘要 + 归属标签。 */}
        <RoleWall
          roles={roles}
          editing={editing}
          loading={rolesLoading}
          loadErr={rolesLoadErr}
          onRetry={() => void load()}
          onEdit={openEdit}
          onTimeline={(r) => setTimelineFor({ role_id: r.role_id, role_name: r.role_name })}
          onExport={setExportFor}
          onDelete={confirmDelete}
        />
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
