import { describe, expect, it } from "vitest";

import {
  DEFAULT_ROLE_ID,
  defaultRoleId,
  firstLine,
  roleGreetingOf,
  roleLabelFor,
  sessionRole,
  UNKNOWN_ROLE_LABEL,
} from "./roleView";

const role = (role_id: string, role_name: string, system_prompt = "") =>
  ({ role_id, role_name, system_prompt }) as never;

describe("对话页的角色派生（2026-12-27 从 ChatPage 抽出）", () => {
  it("没有会话时停在「通用助手」，没有它才退到第一个角色", () => {
    expect(defaultRoleId([role("x", "X"), role(DEFAULT_ROLE_ID, "通用助手")])).toBe(
      DEFAULT_ROLE_ID,
    );
    expect(defaultRoleId([role("x", "X")])).toBe("x");
    expect(defaultRoleId([])).toBe("");
  });

  it("会话对到它自己的角色；没选中会话时是空串", () => {
    const sessions = [
      { thread_id: "t1", role_id: "a" },
      { thread_id: "t2", role_id: "b" },
    ] as never;
    expect(sessionRole(sessions, "t2")).toBe("b");
    expect(sessionRole(sessions, null)).toBe("");
    expect(sessionRole(sessions, "nope")).toBe("");
  });

  it("找不到角色时念「当前角色」，不念空串", () => {
    // 念空串会让句子读成「已提取进 的记忆」。
    expect(roleLabelFor([role("a", "阿青")], "a")).toBe("阿青");
    expect(roleLabelFor([role("a", "阿青")], "missing")).toBe(UNKNOWN_ROLE_LABEL);
    expect(roleLabelFor([], undefined)).toBe(UNKNOWN_ROLE_LABEL);
  });

  it("开场白取人设第一行有内容的文本，剥掉标题与列表符号", () => {
    expect(firstLine("\n\n## 你叫阿青\n第二行")).toBe("你叫阿青");
    expect(firstLine("- 先说这句")).toBe("先说这句");
    expect(firstLine("   \n\t ")).toBe("");
    expect(firstLine(undefined)).toBe("");
    expect(firstLine("x".repeat(200)).length).toBe(120);
  });

  it("开场白跟着角色走，角色没人设时是空串（界面回落到通用文案）", () => {
    const roles = [role("a", "阿青", "# 我是阿青"), role("b", "阿白", "")];
    expect(roleGreetingOf(roles, "a")).toBe("我是阿青");
    expect(roleGreetingOf(roles, "b")).toBe("");
    expect(roleGreetingOf(roles, "missing")).toBe("");
  });
});
