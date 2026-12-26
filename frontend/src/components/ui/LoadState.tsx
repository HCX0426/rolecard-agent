import type { ReactNode } from "react";

import Button from "./Button";

/** 区块级三态：加载中 / 失败（原因 + 重试）/ 读成功但空。
 *
 *  为什么收成一个组件（2026-12-27 批次 3）：此前各页各写一套 —— 有的失败只留一行红字、
 *  有的把失败与"还没有数据"混成同一句话、有的空态文案在失败时也照常显示。三种状态
 *  回答的是三个不同问题（"要不要等" / "是不是坏了" / "是不是本来就没有"），混在一起
 *  时用户只能靠猜。这里把**判据**也一并钉住：失败优先，失败时绝不渲染空态。
 *
 *  与 `PageSkeleton` 的分工：那个是整页首屏（路由懒加载的 fallback），这个只管页内
 *  一块内容区；与 `Notice` 的分工：`Notice` 是一条状态文案（可带语气），这里是一整块
 *  内容区的占位，带自己的空态与重试入口。
 */
export default function LoadState({
  loading,
  error,
  onRetry,
  empty,
  emptyHint,
  loadingText = "加载中…",
  errorPrefix = "加载失败",
  className = "",
}: {
  /** 还在读：为真时只渲染加载占位（不渲染空态，也不渲染错误）。 */
  loading: boolean;
  /** 读失败的原因（已格式化好的可读文本）；空串 = 没失败。 */
  error?: string;
  /** 失败时的重试入口。不给就不画按钮（有些块的重试在别处）。 */
  onRetry?: () => void;
  /** 读成功但一条都没有：画空态。调用方负责只在"真的成功且为空"时传 true。 */
  empty?: boolean;
  /** 空态正文。不给就只说"还没有内容"。 */
  emptyHint?: ReactNode;
  loadingText?: string;
  /** 失败文案前缀，默认「加载失败」；读台账/读运行环境这类可换成本页的说法。 */
  errorPrefix?: string;
  className?: string;
}) {
  if (error) {
    return (
      <div
        role="alert"
        className={`flex flex-wrap items-center gap-2 rounded-lg border border-red-200 bg-red-50/50 p-3 text-xs dark:border-red-900/40 dark:bg-red-900/10 ${className}`}
      >
        <span className="text-red-600 dark:text-red-400">
          {errorPrefix}：{error}
        </span>
        {onRetry && (
          <Button variant="outline" size="sm" onClick={onRetry}>
            重试
          </Button>
        )}
      </div>
    );
  }
  if (loading) {
    return (
      <p
        role="status"
        aria-busy="true"
        className={`rounded-lg border border-slate-200 bg-surface p-6 text-center text-xs text-slate-400 ${className}`}
      >
        {loadingText}
      </p>
    );
  }
  if (empty) {
    return (
      <p
        className={`rounded-lg border border-dashed border-slate-200 bg-surface p-8 text-center text-xs text-slate-400 ${className}`}
      >
        {emptyHint ?? "还没有内容"}
      </p>
    );
  }
  return null;
}
