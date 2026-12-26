/**
 * 「提取精华」结果那句话（从 `pages/ChatPage.tsx` 抽出，2026-12-27）。
 *
 * 三条口径都写在这里，因为它们在页面上是同一个提示、只是层级不同：
 *
 *   · 只说**条数与成本**，不把抽出来的事实复读一遍 —— 那是模型对用户的理解，要逐条核对
 *     的地方是记忆卡（那里还能钉住/删除）；
 *   · 像重复的只**报数**、不自动合并：字面度量分不清"换个说法"与"换个值"（实测
 *     「住在上海」与「住在苏州」比两条真同义还像），所以合并留在记忆卡的「整理记忆」里；
 *   · 一条都没写进去时走 `info`（不是警告）：这不是失败，是这段对话本来没有可记的东西。
 */

export type DistillReport = {
  // 与后端契约同形：计数一律是 number，`tokens` 与 `detail` 可能为 null（没量到 / 没话要说）。
  added?: number | null;
  updated?: number | null;
  skipped?: number | null;
  tokens?: number | null;
  similar?: number | null;
  detail?: string | null;
};

export type StatusTone = "info" | "ok" | "warn";

/** 一条都没写进去时的兜底话。 */
export const DISTILL_EMPTY = "这段对话里没有值得新记的事实。";

/**
 * 结果提示。`roleLabel` 是写进哪个角色的记忆桶 —— 要说清是谁的记忆，否则用户以为是全局的。
 */
export function describeDistill(
  report: DistillReport,
  roleLabel: string,
): { text: string; tone: StatusTone } {
  const parts = [
    report.added && `新增 ${report.added} 条`,
    report.updated && `更新 ${report.updated} 条`,
    report.skipped && `${report.skipped} 条没读懂，没有写入`,
  ].filter(Boolean);
  if (!parts.length) return { text: report.detail || DISTILL_EMPTY, tone: "info" };
  const cost = report.tokens ? ` · 花掉 ${report.tokens} 个 token` : "";
  const hint = report.similar
    ? `（另有 ${report.similar} 条字面上看着像同一件事，可在记忆卡点「整理记忆」核对合并）`
    : "";
  return { text: `已提取进${roleLabel}的记忆：${parts.join("、")}${cost}${hint}`, tone: "ok" };
}
