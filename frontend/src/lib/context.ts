/**
 * 上下文用量的展示口径（从 `pages/ChatPage.tsx` 抽出，2026-12-27）。
 *
 * 这是**展示口径**，不是后端的真实 token 计数：按字符估算、随消息实时更新，上限来自
 * 后端配置（`ctxBudget`）。两件事以前只在页面里内联，没人测过：
 *
 *   · 已用量要把**思考内容**也算进去（只算正文会低估 —— 思考面板回放的那份同样占额度）；
 *   · 上限为 0（后端没配）时不能除零，百分比归 0 而不是 NaN。
 */

/** 只读这两项：正文与思考内容。其它字段不占额度。 */
export type CtxSized = { content?: string | null; reasoning?: string | null };

/** 已用字符数：正文 + 思考内容。 */
export function estimateCtxUsed(messages: readonly CtxSized[]): number {
  return messages.reduce((n, m) => n + (m.content?.length ?? 0) + (m.reasoning?.length ?? 0), 0);
}

/**
 * 已用百分比（0–100 的整数）。
 *
 * 上限为 0 或负数 = 后端没配预算 → 归 0：这里除一下就是 NaN/Infinity，而 `NaN` 进
 * 进度条宽度会静默把整条压成 0，看起来像"用量为零"，比报错更难查。
 */
export function ctxPercent(used: number, budget: number): number {
  if (!(budget > 0)) return 0;
  return Math.min(100, Math.round((used / budget) * 100));
}
