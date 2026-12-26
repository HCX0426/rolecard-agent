// 角色墙：表格改卡片（2026-10-25 玻璃重设计）。角色是产品主角 —— 表格把它压成了一行行
// 数据（"role_id / 白名单 / 类型"），卡片才给得起"这是个人"的感觉。每张卡：accent 圆点 +
// 名字 + 一句人设摘要 + 归属标签 + 四个动作（编辑 / 事件簿 / 导出 / 删除）。
//
// 拆出来的判据：这一整块只回答"有哪些角色、点哪个动作"，进出的全是列表数据和三个回调；
// 编辑态下它被整体隐藏（`hidden`），跟表单没有任何值往来。
//
// 不管什么：不读表单、不碰草稿、不发请求。删除的二次确认也在页面侧（`onDelete` 交回
// 角色 id，确认框与 DELETE 由 RolesPage 决定）—— 这个子组件只负责"点了一下删除"。

import { Button, LoadState, Tag } from "../../components/ui";
import type { RoleCard } from "../../api";
import { accentFor } from "../../lib/accent";

export default function RoleWall({
  roles,
  editing,
  loading,
  loadErr,
  onRetry,
  onEdit,
  onTimeline,
  onExport,
  onDelete,
}: {
  roles: RoleCard[];
  /** 编辑态非 null：整面墙隐藏（编辑占满注意力，2026-10-25 用户拍板）。 */
  editing: string | null;
  loading: boolean;
  loadErr: string;
  onRetry: () => void;
  onEdit: (role: RoleCard) => void;
  onTimeline: (role: RoleCard) => void;
  onExport: (role: RoleCard) => void;
  onDelete: (roleId: string) => void;
}) {
  return (
    <div className={`mt-4 grid gap-3 sm:grid-cols-2 ${editing !== null ? "hidden" : ""}`}>
      <div className="col-span-full">
        <LoadState
          loading={loading}
          error={loadErr}
          onRetry={onRetry}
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
                  <span className="truncate text-sm font-medium text-slate-900">{r.role_name}</span>
                  {r.is_builtin ? <Tag tone="green">内置</Tag> : <Tag tone="slate">自定义</Tag>}
                </div>
                <code className="mt-0.5 block truncate font-mono text-11 text-slate-400">
                  {r.role_id}
                </code>
              </div>
            </div>
            {summary && (
              <p className="mt-2 line-clamp-2 text-xs leading-relaxed text-slate-500">{summary}</p>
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
                onClick={() => onEdit(r)}
              >
                编辑
              </Button>
              <Button
                variant="ghost"
                size="sm"
                type="button"
                className="text-xs"
                onClick={() => onTimeline(r)}
                title="它主动说过什么、记下/更正过哪些事实、你们哪天开聊（只读）"
              >
                事件簿
              </Button>
              <Button
                variant="ghost"
                size="sm"
                type="button"
                className="text-xs"
                onClick={() => onExport(r)}
              >
                导出
              </Button>
              {!r.is_builtin && (
                <Button
                  variant="ghost"
                  size="sm"
                  type="button"
                  className="text-xs text-red-500 hover:bg-red-50 dark:bg-red-900/30"
                  onClick={() => onDelete(r.role_id)}
                >
                  删除
                </Button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
