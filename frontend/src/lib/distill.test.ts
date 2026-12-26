import { describe, expect, it } from "vitest";

import { describeDistill, DISTILL_EMPTY } from "./distill";

describe("「提取精华」结果提示（2026-12-27 从 ChatPage 抽出）", () => {
  it("只说条数与成本，不复读抽出来的事实", () => {
    const { text, tone } = describeDistill({ added: 2, updated: 1, tokens: 1234 }, "通用助手");
    expect(text).toBe("已提取进通用助手的记忆：新增 2 条、更新 1 条 · 花掉 1234 个 token");
    expect(tone).toBe("ok");
  });

  it("像重复的只报数，并指路「整理记忆」（不自动合并）", () => {
    // 字面度量分不清「换个说法」与「换个值」，所以合并留在记忆卡里做。
    const { text } = describeDistill({ added: 1, similar: 3 }, "阿青");
    expect(text).toContain("另有 3 条字面上看着像同一件事");
    expect(text).toContain("「整理记忆」");
  });

  it("一条都没写进去时走 info，不是警告：那不是失败", () => {
    const { text, tone } = describeDistill({ added: 0, updated: 0, skipped: 0 }, "阿青");
    expect(tone).toBe("info");
    expect(text).toBe(DISTILL_EMPTY);
    // 后端给了具体说明就用它的。
    expect(describeDistill({ detail: "记忆总闸关着" }, "阿青").text).toBe("记忆总闸关着");
  });

  it("tokens 为 null 时不印「花掉 null 个 token」", () => {
    const { text } = describeDistill({ added: 1, tokens: null }, "阿青");
    expect(text).not.toContain("token");
  });
});
