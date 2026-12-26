// 命令执行审批面板（架构计划 C·§6.2）：铃铛按钮点开后的右侧抽屉。
// 与 ReachoutPanel 样式同源（审查报告 UI 一致性），内容是待批命令列表：
// 每条：命令 + cwd + 提交角色 + 时间；pending 可 approve / reject，结果（done）可展开看输出。
// 轮询在 App.tsx 侧，Panel 打开时拉一次最新列表，操作后原地更新；头部可手动刷新。

import { useCallback, useEffect, useRef, useState } from "react";
import { useModalBehavior } from "../hooks/useModalBehavior";
import {
  api,
  type ApprovalResult,
  type ApprovalRow,
  type ApprovalsPage,
  type ApprovalStatus,
} from "../api";
import { formatBytes } from "../lib/bytes";
import { formatUtcNaive } from "../lib/quiet";
import { describeError } from "../lib/errors";

function StatusBadge({ status }: { status: ApprovalStatus }) {
  const style =
    status === "pending"
      ? "bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300"
      : status === "approved"
        ? "bg-blue-100 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300"
        : status === "done"
          ? "bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-300"
          : "bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300";
  const label =
    status === "pending"
      ? "待批准"
      : status === "approved"
        ? "已批准"
        : status === "done"
          ? "已完成"
          : "已拒绝";
  return (
    <span className={`rounded-full px-1.5 py-0.5 text-10 font-medium ${style}`}>
      {label}
    </span>
  );
}

function ResultBlock({ result }: { result: ApprovalResult | null }) {
  if (!result) return null;
  return (
    <div className="mt-1.5 rounded-md border border-slate-100 bg-slate-50 p-2 text-10 leading-relaxed text-slate-600">
      <div className="flex gap-3 text-slate-500">
        <span>退出码 {result.exit_code}</span>
        <span>{result.duration_ms}ms</span>
        <span>{formatBytes(result.output_bytes ?? 0)}</span>
      </div>
      {result.output && (
        <pre className="mt-1 max-h-32 overflow-x-auto whitespace-pre-wrap break-all font-mono text-10 text-slate-700">
          {result.output}
        </pre>
      )}
    </div>
  );
}

export default function ApprovalPanel({
  open,
  onClose,
  onPendingChange,
}: {
  open: boolean;
  onClose: () => void;
  onPendingChange: (pending: number) => void;
}) {
  const [data, setData] = useState<ApprovalsPage | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(false);
  const [deciding, setDeciding] = useState<Set<number>>(new Set());
  // 同步闸：state 要等下一拍才禁用按钮，连点两下会在同一拍里各进一次 decide。
  const decidingRef = useRef<Set<number>>(new Set());
  const [copiedId, setCopiedId] = useState<number | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const p = await api.getApprovals();
      setData(p);
      onPendingChange(p.pending ?? 0);
    } catch (e) {
      setErr(`加载失败：${describeError(e)}`);
    } finally {
      setLoading(false);
    }
  }, [onPendingChange]);

  useEffect(() => {
    if (!open) return;
    void load();
  }, [open, load]);

  // Esc 关闭 + 打开时聚焦：模态行为收进 hooks/useModalBehavior（与 ui/Modal 同一套
  // 判据的唯一共享实现；这两个抽屉是 w-80 自绘头部，整迁 Modal 会动布局）。
  const panelRef = useModalBehavior(open, onClose);

  async function decide(row: ApprovalRow, decision: "approve" | "reject") {
    if (row.status !== "pending") return;
    const id = row.id ?? 0;
    if (decidingRef.current.has(id)) return;
    decidingRef.current.add(id);
    setDeciding(new Set(decidingRef.current));
    setErr("");
    try {
      // 令牌随行下发、用一次即废：过期或从没拿到时后端回 403，detail 已经是一句人话
      // （"请重新查看待批列表后再批"），这里原样显示，不在前端另造一套判断。
      const updated = await api.decideApproval(id, decision, row.decide_token);
      setData((prev) => {
        if (!prev) return prev;
        const items = (prev.items ?? []).map((r) => (r.id === updated.id ? updated : r));
        const pending = items.filter((r) => r.status === "pending").length;
        onPendingChange(pending);
        return { ...prev, items, pending };
      });
    } catch (e) {
      setErr(`操作失败：${describeError(e)}`);
    } finally {
      decidingRef.current.delete(id);
      setDeciding(new Set(decidingRef.current));
    }
  }

  async function copyCommand(row: ApprovalRow) {
    try {
      await navigator.clipboard.writeText(row.command ?? "");
      setCopiedId(row.id ?? 0);
    } catch {
      setErr("复制失败：剪贴板被拦了");
    }
  }

  if (!open) return null;
  const items = data?.items ?? [];
  const firstLoading = loading && data === null;

  return (
    <div className="fixed inset-0 z-50 bg-slate-900/40" onMouseDown={onClose}>
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label="待审批命令"
        tabIndex={-1}
        className="absolute right-0 top-0 flex h-full w-80 flex-col border-l border-slate-200 bg-surface shadow-xl outline-none"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2.5">
          <span className="text-sm font-medium text-slate-900">待审批命令</span>
          <span className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void load()}
              disabled={loading}
              className="text-xs text-slate-400 hover:text-slate-600 disabled:opacity-50"
            >
              {loading ? "刷新中…" : "刷新"}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="text-xs text-slate-400 hover:text-slate-600"
            >
              关闭
            </button>
          </span>
        </div>
        <div className="flex-1 overflow-y-auto p-2">
          {err && (
            <p className="px-2 py-1 text-xs text-red-600 dark:text-red-400">
              {err}
              {data === null && (
                <button
                  type="button"
                  onClick={() => void load()}
                  className="ml-2 underline hover:text-red-700 dark:hover:text-red-300"
                >
                  重试
                </button>
              )}
            </p>
          )}
          {firstLoading && (
            <p className="px-2 py-6 text-center text-xs text-slate-400">加载中…</p>
          )}
          {data && items.length === 0 && !err && !loading && (
            <p className="px-2 py-6 text-center text-xs text-slate-400">
              还没有待审批的命令
            </p>
          )}
          {items.map((row) => {
            const id = row.id ?? 0;
            const busy = deciding.has(id);
            return (
              <div
                key={row.id}
                className={`mb-1.5 rounded-lg border px-3 py-2 ${
                  row.status === "pending"
                    ? "border-amber-200 bg-amber-50/60 dark:border-amber-800 dark:bg-amber-900/20"
                    : row.status === "done"
                      ? "border-green-100 bg-green-50/40 dark:border-green-900 dark:bg-green-900/10"
                      : row.status === "approved"
                        ? "border-blue-100 bg-blue-50/40 dark:border-blue-900 dark:bg-blue-900/10"
                        : "border-slate-100 opacity-70"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  {/* 完整命令换行显示（不能单行 truncate：批准前只看到开头等于让人盲签）；
                      过长时本块内部滚动。 */}
                  <pre className="min-w-0 flex-1 max-h-40 overflow-y-auto whitespace-pre-wrap break-all font-mono text-xs text-slate-800">
                    {row.command}
                  </pre>
                  <span className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void copyCommand(row)}
                      aria-label={`复制命令 ${row.command}`}
                      className="rounded px-1 py-0.5 text-10 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
                    >
                      {copiedId === id ? "已复制" : "复制"}
                    </button>
                    <StatusBadge status={(row.status ?? "pending") as ApprovalStatus} />
                  </span>
                </div>
                {row.cwd && (
                  <span className="mt-1 block truncate text-10 text-slate-500">
                    {row.cwd}
                    {row.role_name ? ` · ${row.role_name}` : ""}
                  </span>
                )}
                <div className="mt-1 flex items-center justify-between">
                  <span className="text-10 text-slate-400">
                    #{row.id} · {formatUtcNaive(row.created_at)}
                  </span>
                  {row.status === "pending" && (
                    <div className="flex flex-col items-end gap-0.5">
                      <div className="flex gap-1">
                        <button
                          type="button"
                          onClick={() => decide(row, "approve")}
                          disabled={!row.decide_token || busy}
                          aria-busy={busy}
                          className="rounded bg-green-600 px-2 py-0.5 text-10 font-medium text-white hover:bg-green-700 disabled:bg-slate-300 disabled:text-slate-500"
                        >
                          批准
                        </button>
                        <button
                          type="button"
                          onClick={() => decide(row, "reject")}
                          disabled={!row.decide_token || busy}
                          aria-busy={busy}
                          className="rounded bg-red-600 px-2 py-0.5 text-10 font-medium text-white hover:bg-red-700 disabled:bg-slate-300 disabled:text-slate-500"
                        >
                          拒绝
                        </button>
                      </div>
                      {/* 决定令牌是一次性的：为 null 说明这条已被批过、或列表是旧的。
                          与其让人点一下吃 403，不如当场说清怎么恢复（禁用必须配说明）。 */}
                      {!row.decide_token && (
                        <span className="text-10 leading-tight text-slate-400">
                          这条已经批过了，或者这份列表是旧的 —— 关掉重开待批列表再批
                        </span>
                      )}
                      {busy && (
                        <span className="text-10 leading-tight text-slate-400">
                          正在提交这次决定…
                        </span>
                      )}
                    </div>
                  )}
                </div>
                {row.status === "done" && <ResultBlock result={row.result} />}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
