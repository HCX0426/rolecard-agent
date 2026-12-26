import { describe, expect, it } from "vitest";

import { BUSY_HINT, busyHint } from "./stream";

describe("「这一轮还没生成完」那句话（2026-12-27 收到一处）", () => {
  it("四处共用同一句前半句：侧栏禁用提示与两处拦截", () => {
    // 从前这三处各写一遍，改一处就会漏掉另两处。
    expect(BUSY_HINT).toBe("这一轮还没生成完 —— 先按「停止」或等它说完");
    expect(busyHint("开新话题")).toBe(`${BUSY_HINT}再开新话题`);
    expect(busyHint("切会话")).toBe(`${BUSY_HINT}再切会话`);
  });

  it("侧栏那条不带动作，必须是前半句本身（不是空串）", () => {
    expect(BUSY_HINT.length).toBeGreaterThan(0);
    expect(BUSY_HINT.endsWith("再")).toBe(false);
  });
});
