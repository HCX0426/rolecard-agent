/**
 * 对话页顶部「模型没就绪」横幅的判定（从 `pages/ChatPage.tsx` 抽出，2026-12-27）。
 *
 * 绝对无默认（2026-10-31 用户拍板）两形态：
 *   ① 压根没设置（对话池空）→ "还没设置对话模型"，告诉去哪里设置；
 *   ② 设置的是本机模型但它不在线 → 说清先启动本机服务或去服务页换一个模型。
 * 从前①是一具幽灵：发送失败只弹通用的"请稍后重试"，没人知道该去哪儿。
 *
 * 这里只做「两个响应 → 一句文案或 null」，请求与取消旗留在页面 —— 所以三条形态可以直接
 * 喂假数据测，不必把对话页整个挂起来。
 */

export type ModelsPayload = { default?: string | null };

export type ServiceCandidate = { kind: string; available: boolean; label: string };

export type ServicesPayload = {
  services?: { key: string; candidates?: ServiceCandidate[] }[];
};

/** 对话池空时那句。文案是验收口径，改它要连同 `ChatPage.test.tsx` 一起改。 */
export const NO_MODEL_NOTICE =
  "还没设置对话模型：到「设置 → 服务」用「＋ 加入对话」排一个模型（第 1 位生效）。";

/**
 * 要不要出横幅、出哪一句。`null` = 不出。
 *
 * `services` 允许为空：调用方可能没请求（已经因为别的原因决定不看了）。
 * 「本机模型」的判词只认 `kind === "local"` 且 `available === false` —— 云端候选
 * 或在线候选一律不出横幅，那两种情况下发消息本来就能成。
 */
export function modelNoticeFor(
  models: ModelsPayload,
  services: ServicesPayload | null,
): string | null {
  if (!models.default) return NO_MODEL_NOTICE;
  const modelsCat = (services?.services ?? []).find((c) => c.key === "models");
  const top = modelsCat?.candidates?.[0];
  if (!top || top.kind !== "local" || top.available !== false) return null;
  // 不能再写死 "启动 Ollama"：本机候选可能是 magpie 网关等别的本机服务。
  return `对话默认指向本机模型「${String(top.label)}」，但它现在不在线 —— 先把该本机服务启动起来，或到「设置 → 服务」换一个模型排到第 1 位。`;
}
