import { describe, expect, it } from "vitest";

import { SCOPE_HINT, scopeError } from "./roleScope";

describe("知识作用域的命名校验（2026-12-27 从 RolesPage 抽出）", () => {
  it("小写字母开头、只含小写字母/数字/下划线就合法", () => {
    expect(scopeError("notes")).toBeNull();
    expect(scopeError("my_notes_2026")).toBeNull();
    expect(scopeError("a")).toBeNull();
  });

  it("中文角色名不能直接当作用域名", () => {
    // 作用域要拼进集合名，中文拼进去后端认不了。
    expect(scopeError("笔记")).toBe(SCOPE_HINT);
  });

  it("大写、数字开头、连字符、超长都不合法，且都给同一句提示", () => {
    for (const bad of ["Notes", "1notes", "my-notes", "n".repeat(65)]) {
      expect(scopeError(bad)).toBe(SCOPE_HINT);
    }
  });

  it("提示语说清了约束（与正则同一份事实）", () => {
    expect(SCOPE_HINT).toContain("小写字母开头");
    expect(SCOPE_HINT).toContain("下划线");
  });
});
