import { describe, expect, it } from "vitest";

import { ctxPercent, estimateCtxUsed } from "./context";

describe("上下文用量的展示口径（2026-12-27 从 ChatPage 抽出）", () => {
  it("已用量把思考内容也算进去", () => {
    // 只算正文会低估：思考面板回放的那份同样占额度。
    expect(estimateCtxUsed([{ content: "abc", reasoning: "de" }])).toBe(5);
    expect(estimateCtxUsed([{ content: null, reasoning: "de" }])).toBe(2);
    expect(estimateCtxUsed([])).toBe(0);
  });

  it("上限为 0 或负数时归 0，不产生 NaN/Infinity", () => {
    // NaN 进进度条宽度会静默压成 0，看起来像"用量为零"，比报错更难查。
    expect(ctxPercent(100, 0)).toBe(0);
    expect(ctxPercent(100, -5)).toBe(0);
    expect(Number.isFinite(ctxPercent(100, 0))).toBe(true);
  });

  it("正常比例四舍五入并封顶 100", () => {
    expect(ctxPercent(0, 100)).toBe(0);
    expect(ctxPercent(1, 3)).toBe(33);
    expect(ctxPercent(99, 100)).toBe(99);
    expect(ctxPercent(200, 100)).toBe(100);
  });
});
