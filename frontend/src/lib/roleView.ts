/**
 * 对话页里「这个角色是谁」的一组派生（从 `pages/ChatPage.tsx` 抽出，2026-12-27）。
 *
 * 它们全是派生值，不是 state：从前头部角色用 `useState` + 一个只写它的 effect 跟着会话走，
 * 而 React 那条 "you-might-not-need-an-effect" 的 lint 就钉在这里 —— 派生走 effect 会多一帧
 * "旧角色配新会话"的中间态，且每次会话列表刷新都白重渲染一遍。
 *
 * 抽成纯函数之后，三条以前只在渲染里被顺带验证的口径可以单独喂数据钉住：
 * 没有会话时下拉停在「通用助手」、提示里念出的角色名、空白态的开场白取人设第一行。
 */

import type { RoleCard } from "../api/roles";
import type { ThreadRow } from "../api/sessions";

/** 进页面时的默认角色：让用户一眼看到默认角色且可直接选。 */
export const DEFAULT_ROLE_ID = "general_assistant";

/** 找不到角色时提示里念什么 —— 不念空串，那会让句子读成「已提取进 的记忆」。 */
export const UNKNOWN_ROLE_LABEL = "当前角色";

/** 会话对应的角色 id；没有会话时是空串（调用方再回落到默认角色）。 */
export function sessionRole(sessions: readonly ThreadRow[], sessionId: string | null): string {
  if (!sessionId) return "";
  return sessions.find((s) => s.thread_id === sessionId)?.role_id || "";
}

/** 没有会话时停在哪个角色上。 */
export function defaultRoleId(roles: readonly RoleCard[]): string {
  return (
    roles.find((r) => r.role_id === DEFAULT_ROLE_ID)?.role_id || roles[0]?.role_id || ""
  );
}

/** 提示里念出的角色名（提取精华写进的是**这个角色**的记忆桶，所以要说清是谁）。 */
export function roleLabelFor(
  roles: readonly RoleCard[],
  roleId: string | null | undefined,
): string {
  return roles.find((r) => r.role_id === roleId)?.role_name || UNKNOWN_ROLE_LABEL;
}

/** 人设里第一行有内容的文本，去掉 Markdown 标题与列表符号。 */
export function firstLine(prompt: string | null | undefined, limit = 120): string {
  const first = (prompt || "")
    .split("\n")
    .map((line) => line.trim())
    .find(Boolean);
  return first ? first.replace(/^#+\s*/, "").replace(/^[-*]\s*/, "").slice(0, limit) : "";
}

/**
 * 空白态的开场白 = 当前角色人设的第一行。
 *
 * 为什么用它：空白页从前是"说明书"，换成角色自己的第一句话才是"她在等你" ——
 * 角色化产品的第一眼该看见人，不是说明（2026-10-25 玻璃重设计）。
 */
export function roleGreetingOf(
  roles: readonly RoleCard[],
  roleId: string | null | undefined,
): string {
  return firstLine(roles.find((r) => r.role_id === roleId)?.system_prompt);
}
