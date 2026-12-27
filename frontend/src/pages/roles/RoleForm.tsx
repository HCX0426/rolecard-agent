// 角色卡编辑表单（人设 / 温度 / 模型 / 主动开口 / 工具白名单 / 工作区 / 知识作用域）。
//
// 拆出来的判据（不是行数）：改一个表单字段时，这个文件就是你要读的全部。原先它夹在
// RolesPage 里，同一屏上还放着 EMPTY_FORM、SAMPLE_CARDS 常量和 ToolGroup 子组件、四十多行
// JSX 注释 —— 改 role_name 那格也得先把整份 1016 行的页面过一遍。判据是"改一处要不要通读
// 全文件"，行数只是它的征兆。
//
// 状态归属（重要）：**15 个受控字段全留在 RolesPage**，这里只拿 `form` + `setForm` 渲染。
// 父组件还要读这些值（`staleModels` 由 model_name 算、`save()` 翻成 payload、`openEdit`
// 写入、脏检查拿它比快照），把 state 搬进来就会变成"两份真相"。所以宁可在接口里多写几个
// prop，也不改状态归属。
//
// 不管什么：不存草稿、不做脏检查、不发保存请求。保存/取消/放弃确认都在页面侧 ——
// 那三件事都要跟 `editing` / `formSnapshot` 一起判断，属于"这一页的编辑流程"。

import { Button, Switch } from "../../components/ui";
import { WorkspacePanel } from "../../components/WorkspacePanel";
import type { PetPackListing } from "../../pets/registry";
import type { ToolCatalog, ToolEntry } from "../../api";
import ToolGroup from "./ToolGroup";
import type { RoleFormValues } from "./types";

export default function RoleForm({
  form,
  setForm,
  editing,
  wlMode,
  setWlMode,
  catalog,
  backends,
  packs,
  staleModels,
  availableScopes,
  newScope,
  setNewScope,
  onToggleTool,
  onToggleScope,
  onAddScope,
  onSubmit,
  onCancel,
}: {
  form: RoleFormValues;
  setForm: (next: RoleFormValues) => void;
  /** null=新建态；非 null=编辑已存在的那张（role_id 不可改、工作区那格才出现）。 */
  editing: string | null;
  /** all=不设白名单（后端语义 = 全部工具）；custom=按勾选的那份。 */
  wlMode: "all" | "custom";
  setWlMode: (next: "all" | "custom") => void;
  catalog: ToolCatalog | null;
  /** 参与对话的模型，按设置里那份全局优先级排好（第一档 = 角色留空时接话的那台）。 */
  backends: string[];
  packs: PetPackListing | null;
  /** 后端已从对话模型清单里消失、但这张卡仍指向的那几个名字（显式标成"已失效"）。 */
  staleModels: string[];
  /** 真实已建知识集合 ∪ 现存角色声明过的并集，去掉已选的、排好序。 */
  availableScopes: string[];
  /** 新建作用域输入框里的草稿（父组件的 state）。 */
  newScope: string;
  setNewScope: (next: string) => void;
  onToggleTool: (name: string) => void;
  onToggleScope: (name: string) => void;
  onAddScope: () => void;
  onSubmit: () => void;
  onCancel: () => void;
}) {
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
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
      {/* 这五处都是**布尔开关**（总闸 + 四个分支，后者跟着总闸变灰），用 Switch
          （role="switch"）。不换的是同一页上方那份工具白名单：那是"从一组里挑几个"
          的选择，复选框才是对的语义。 */}
      <div className="mt-3">
        <Switch
          checked={form.reachout_enabled}
          onChange={(v) => setForm({ ...form, reachout_enabled: v })}
          label={
            <span className="text-xs text-slate-600">
              角色会主动找你（需全局「主动开口」总闸开着）
            </span>
          }
        />
      </div>
      <div className="mt-2 ml-5 flex flex-col gap-1.5 text-xs">
        <Switch
          checked={form.affinity_enabled}
          disabled={!form.reachout_enabled}
          onChange={(v) => setForm({ ...form, affinity_enabled: v })}
          label={
            <span className="text-slate-600">
              关系驱动·关系数值：聊得够近就主动找你（关掉它下面几档才轮得到）
            </span>
          }
        />
        <Switch
          checked={form.recall_enabled}
          disabled={!form.reachout_enabled}
          onChange={(v) => setForm({ ...form, recall_enabled: v })}
          label={
            <span className="text-slate-600">
              关系驱动·回忆：记得的事会主动提起（按角色记忆隔离，一天最多一次）
            </span>
          }
        />
        <Switch
          checked={form.time_pattern_enabled}
          disabled={!form.reachout_enabled}
          onChange={(v) => setForm({ ...form, time_pattern_enabled: v })}
          label={
            <span className="text-slate-600">关系驱动·时段规律：按你常互动的时段主动找你</span>
          }
        />
        <Switch
          checked={form.file_watch_enabled}
          disabled={!form.reachout_enabled}
          onChange={(v) => setForm({ ...form, file_watch_enabled: v })}
          label={
            <span className="text-slate-600">
              文件事件：任务目录有变化时主动说（需全局「文件事件触发」开着）
            </span>
          }
        />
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
          <span className="text-slate-600">每天这个时刻主动找你一次（清空 = 不排）</span>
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
          <span className="text-slate-600">主动消息只留最近 N 条（0 = 不自动删，只手动清）</span>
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
            onToggle={onToggleTool}
          />
          {Object.entries(catalog.domains ?? {}).map(([domain, entries]) => (
            <ToolGroup
              key={domain}
              label={`领域插件：${domain}`}
              entries={entries as ToolEntry[]}
              selected={form.tool_whitelist}
              onToggle={onToggleTool}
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
                      onToggleScope(s);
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
                aria-label="知识作用域"
                value=""
                onChange={(e) => {
                  if (e.target.value) onToggleScope(e.target.value);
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
                  onAddScope();
                }
              }}
              placeholder="或新建作用域（如 notes）"
              className="flex-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
            />
            <Button variant="outline" size="sm" type="button" onClick={onAddScope}>
              新建
            </Button>
          </div>
        </div>
        {/* 说明段整段删（2026-10-31 冗余清理）：块标题已写明"声明可检索的范围；
            不选 = 不可检索"，剩下的"库归内核 / 避免 N×M"是实现侧的事，不进界面。 */}
      </div>
      <div className="mt-4 flex gap-2">
        <Button type="submit">保存</Button>
        <Button variant="ghost" type="button" onClick={onCancel}>
          取消
        </Button>
      </div>
    </form>
  );
}
