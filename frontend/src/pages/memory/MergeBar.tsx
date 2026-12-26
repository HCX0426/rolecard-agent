// 记忆页的「合并工具条」（2026-12-27 从 `pages/MemoryPage.tsx` 的 Card 里抽出）。
//
// 为什么抽：这一条原先夹在一张 352 行的卡中间（整页 951 行）——「已选 2 条、改句子、点合并」
// 这个流程的界面与它要动的那些行离得很远，改它得在一张长卡里翻到 732 行才找得到。
// 条目列表同批抽成 `MemoryList.tsx`，两块各自只回答一件事：这条工具条 = 合并那一下的输入。
//
// 不管什么：
//   · 不管「选了哪几条」—— `mergePick` 与合并草稿 `mergeDraft` 都留在 `MemoryPage`：`doMerge`
//     成功后要清选择，而 `saveEdit` / `removeItem` 那一族也要同时更新它和页面顶部的桶视图，
//     state 搬进来就与页面断开（这里只收 `picked` 与回调）；
//   · 不管预填 —— 「选择变了才重写草稿」是页面级派生 state（`pickKey` / `seededPickKey`），
//     搬进来会变成渲染后再改 state，草稿框先空后填；
//   · 不发请求 —— `onMerge` 是页面传进来的 `doMerge`，URL 与作用域尾巴都留在页面那侧。
import { Button } from "../../components/ui";
import { MAX_FACT } from "../../lib/memoryLabels";
import type { MemoryItem } from "../../api";

export default function MergeBar({
  picked,
  draft,
  onDraftChange,
  onClear,
  onMerge,
  busy,
}: {
  /** 按点击顺序选中的条目（[0] = 留下的那条），最多两条；空 = 这条工具条不出现。 */
  picked: MemoryItem[];
  draft: string;
  onDraftChange: (next: string) => void;
  onClear: () => void;
  onMerge: () => void;
  /** 逐条操作在途（`itemBusy`）：在途时合并按钮锁定。 */
  busy: boolean;
}) {
  // 合并那条工具条只在选了东西时长出来（平时列表就是列表，不摆一排永远用不上的控件）。
  if (picked.length === 0) return null;
  return (
    <div className="mt-2 rounded-lg border border-slate-300 bg-slate-100/70 px-2.5 py-2 text-xs dark:border-white/15 dark:bg-white/5">
      <div className="flex items-center justify-between gap-2">
        <span className="text-slate-600">
          已选 {picked.length} 条{picked.length < 2 ? " —— 再选一条就能合并" : ""}
        </span>
        <button
          onClick={onClear}
          className="shrink-0 rounded px-1.5 py-0.5 text-11 text-slate-500 hover:text-slate-700"
        >
          取消选择
        </button>
      </div>
      {picked.length === 2 && (
        <>
          <label className="mt-1.5 block text-11 text-slate-500">
            合并成一条（先勾的那条留下，含它"用过几次"与钉住状态）
            {/* 钉住状态不跟着搬：留下的永远是先勾那条，所以"先勾了个没钉住的、
                后勾的钉住了"这个顺序会让钉住悄悄掉档 —— 说清楚比偷偷换更好。 */}
            {!picked[0].pinned && picked[1].pinned && (
              <span className="mt-0.5 block text-amber-600 dark:text-amber-400">
                注意：会留下「未钉住」的那条，钉住状态不跟着搬。要反过来留，先取消选择、
                再按你想要的顺序重选一遍。
              </span>
            )}
          </label>
          <textarea
            value={draft}
            onChange={(e) => onDraftChange(e.target.value)}
            rows={2}
            maxLength={MAX_FACT}
            aria-label="合并后的句子"
            className="mt-1 w-full resize-none rounded-lg border border-slate-200 bg-surface px-2 py-1.5 text-xs text-slate-700 focus:border-blue-400 focus:outline-none"
          />
          <div className="mt-1 flex items-center justify-between gap-2">
            <span className="text-10 text-slate-400">
              {draft.length}/{MAX_FACT}
            </span>
            <Button variant="primary" onClick={onMerge} disabled={busy}
              className="rounded-lg px-3 py-1 text-xs">
              合并（留 1 条）
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
