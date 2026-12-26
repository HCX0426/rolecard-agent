// 记忆页的「逐条列表」（2026-12-27 从 `pages/MemoryPage.tsx` 的 Card 里抽出，原 776–891 行）。
//
// 为什么抽：列表就是这一页的事实面 —— 钉住 / 改要紧程度 / 行内改文字 / 删除都发生在这一行
// 上。它原先埋在一张 352 行的卡中间，改一条记忆的行内编辑要在一张长卡里翻 113 行才找到；
// 抽成一块之后，"一条记忆长什么样、能对它做什么"在这里一眼到底。
//
// 不管什么：
//   · 不管 state —— `editingId` / `editDraft` / `mergePick` / `itemBusy` 留在 `MemoryPage`
//     作为 props 传进来：`saveEdit` / `removeItem` / `mergeInto` 这些 async 函数成功后要同时
//     更新它们与页面顶部的桶视图，搬进来就断开了（`withItems` 在页面上改的是同一份 `mem`）；
//   · 不管请求 —— 不发 `/api/settings/memory/item/*`，URL、作用域尾巴（`scopeQs`）与错误文案
//     全在页面那侧，这里只调回调；
//   · 不管「原文视图 / 整段编辑」与超限提示 —— 那是同一批条目的另一种视图与页级状态，
//     仍在 `MemoryPage` 的 Card 里（见那个文件「不该抽的块」一节）；
//   · 不管主题 —— 视觉一律由 `index.css` 承担，className 从原处原样搬来、不加 `dark:` 变体。
import { Button } from "../../components/ui";
import {
  categoryLabel,
  importanceLabel,
  MAX_FACT,
  sourceLabel,
} from "../../lib/memoryLabels";
import type { MemoryItem } from "../../api";

export default function MemoryList({
  items,
  editingId,
  editDraft,
  mergePick,
  itemBusy,
  onEditDraftChange,
  onStartEdit,
  onCancelEdit,
  onSaveEdit,
  onTogglePick,
  onSetImportance,
  onTogglePin,
  onRemove,
}: {
  /** 后端按 近因×频次 排好、钉住的在前的那份列表（页面取 `mem?.items ?? []`）。 */
  items: MemoryItem[];
  /** 正在改哪一条（null = 没有）；同一时刻只开一条。 */
  editingId: number | null;
  editDraft: string;
  onEditDraftChange: (next: string) => void;
  onStartEdit: (item: MemoryItem) => void;
  onCancelEdit: () => void;
  onSaveEdit: (item: MemoryItem) => void;
  /** 选来合并的那几条 id（按点击顺序，最多两条）。 */
  mergePick: number[];
  onTogglePick: (id: number) => void;
  onSetImportance: (item: MemoryItem, tier: number) => void;
  onTogglePin: (item: MemoryItem) => void;
  onRemove: (item: MemoryItem) => void;
  /** 逐条操作在途：期间整行的按钮与输入框都锁定。 */
  itemBusy: boolean;
}) {
  return (
    <ul className="mt-2 max-h-56 space-y-1 overflow-y-auto">
      {items.map((item) => (
        <li
          key={item.id}
          className="group flex items-start gap-2 rounded-lg border border-slate-100 px-2 py-1.5 text-xs"
        >
          <input
            type="checkbox"
            checked={mergePick.includes(item.id)}
            onChange={() => onTogglePick(item.id)}
            disabled={itemBusy}
            title="选来合并：一次合两条，先勾的那条留下"
            aria-label={`选择这条记忆用于合并`}
            className="mt-1 shrink-0"
          />
          {editingId === item.id ? (
            // 行内编辑：整行换成输入框 + 计数器 + 取消/保存。不做 contenteditable ——
            // 那一套会让"点哪儿算编辑、点哪儿算勾选"变成猜，而字数上限也没地方显示。
            <span className="min-w-0 flex-1">
              <input
                value={editDraft}
                onChange={(e) => onEditDraftChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") onSaveEdit(item);
                  if (e.key === "Escape") onCancelEdit();
                }}
                maxLength={MAX_FACT}
                disabled={itemBusy}
                aria-label="改这条记忆"
                className="w-full rounded-lg border border-slate-200 bg-surface px-2 py-1 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
              />
              <span className="mt-1 flex items-center justify-between gap-2">
                <span className="text-10 text-slate-400">
                  {editDraft.length}/{MAX_FACT}
                  {/* 超上限后端是**截断**不是报错，所以这里提前说一声。 */}
                  {editDraft.length >= MAX_FACT ? " · 再打会被截断" : ""}
                </span>
                <span className="flex shrink-0 gap-1.5">
                  <button
                    onClick={onCancelEdit}
                    className="rounded px-1.5 py-0.5 text-11 text-slate-500 hover:text-slate-700"
                  >
                    取消
                  </button>
                  <Button variant="primary" onClick={() => onSaveEdit(item)} disabled={itemBusy || !editDraft.trim()}
                    className="rounded px-2 py-0.5 text-11">
                    保存
                  </Button>
                </span>
              </span>
            </span>
          ) : (
            <>
              <span className="min-w-0 flex-1 break-words text-slate-700">
                {item.text}
                {/* 元信息收干净（2026-10-31，dsh 生态共识：界面呈现"记忆是什么、归哪一轨"，
                来源与命中次数是内部统计 → 收进 title 悬停）。要紧程度是真实生效的档位
                （注入带【要紧】标记），保留常显——键盘/触屏也能改，不再 hover 才出现。 */}
                <span
                  className="mt-0.5 block text-10 text-slate-400"
                  title={`来源：${sourceLabel(item.source)} · 注入过 ${item.hit_count} 次`}
                >
                  {categoryLabel(item.category ?? "longterm")}
                  {item.pinned ? " · 已钉住" : ""}
                  <label className="ml-1.5 inline-flex items-center gap-1">
                    <select
                      value={String(item.importance ?? 1)}
                      disabled={itemBusy}
                      onChange={(e) => void onSetImportance(item, Number(e.target.value))}
                      aria-label="要紧程度"
                      title={
                        "要紧 = 注入时带【要紧】标记、排序里权重最高；次要 = 活跃数超限时最先被退役（不删）。\n" +
                        "与「钉住」是两件事：钉住完全不进淘汰与整理，这一档只管还在池里时排多前。"
                      }
                      className="rounded border border-slate-200 bg-surface px-1 py-0 text-10 text-slate-600"
                    >
                      {[0, 1, 2].map((tier) => (
                        <option key={tier} value={tier}>
                          {importanceLabel(tier)}
                        </option>
                      ))}
                    </select>
                  </label>
                </span>
              </span>
              <button
                onClick={() => onStartEdit(item)}
                disabled={itemBusy}
                title="改这条的文字（事实对、话说错了就用它，不用删了重记）"
                className="shrink-0 rounded px-1.5 py-0.5 text-11 text-slate-500 hover:bg-slate-100 dark:hover:bg-white/10"
              >
                改
              </button>
              <button
                onClick={() => void onTogglePin(item)}
                disabled={itemBusy}
                title={item.pinned ? "取消钉住（允许被淘汰/整理）" : "钉住（不参与淘汰与整理）"}
                className="shrink-0 rounded px-1.5 py-0.5 text-11 text-slate-500 hover:bg-slate-100 dark:hover:bg-white/10"
              >
                {item.pinned ? "取消钉住" : "钉住"}
              </button>
              <button
                onClick={() => void onRemove(item)}
                disabled={itemBusy}
                className="shrink-0 rounded px-1.5 py-0.5 text-11 text-slate-500 hover:text-red-600 dark:hover:text-red-400"
              >
                删除
              </button>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}
