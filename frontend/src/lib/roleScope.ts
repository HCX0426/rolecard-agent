/**
 * 知识作用域（`knowledge_scopes`）的命名校验（从 `pages/RolesPage.tsx` 抽出，2026-12-27）。
 *
 * 正则与**提示语**必须住在一起：只抽出正则会留下"提示语还在页面里"的第二处事实面，
 * 改了约束忘了改提示，用户看到的就是一句与判据不符的说明。所以这里一起导出，
 * 页面只负责把 `SCOPE_HINT` 显示出来。
 *
 * 约束来自后端的检索面：作用域要拼进集合名（`scope` 前缀），所以只收 ASCII 小写、
 * 数字与下划线，且首字符必须是字母 —— 中文角色名不能直接当作用域名。
 */

export const SCOPE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;

/** 不合法时给用户看的那句话（与 `SCOPE_PATTERN` 是同一份约束的两种说法）。 */
export const SCOPE_HINT = "作用域名不合法：小写字母开头，只含小写字母/数字/下划线（如 notes）。";

/** 校验一个作用域名：合法返回 `null`，不合法返回提示语。 */
export function scopeError(name: string): string | null {
  return SCOPE_PATTERN.test(name) ? null : SCOPE_HINT;
}
