import { describe, expect, it } from "vitest";

import {
  MAX_BUBBLE_CHARS,
  messagesPath,
  MINE_LABEL,
  MINE_ROW,
  OTHER_LABEL,
  PANEL_MESSAGES,
  rowOf,
  shorten,
} from "./petRow";

describe("桌宠面板的一行对话（2026-12-27 从 PetPage 抽出）", () => {
  it("我那一方靠右带蓝泡，对方那一方不靠右", () => {
    const mine = rowOf(true);
    const other = rowOf(false);
    expect(mine.className).toBe(MINE_ROW);
    expect(mine.className).toContain("ml-auto");
    expect(other.className).not.toContain("ml-auto");
    expect(other.className).not.toContain("bg-blue-50");
  });

  it("说话人只挂在 aria-label 上，不印成可见文字", () => {
    // 用户 09-26：「每次对话都有个它：，你：，这是不需要的」—— 位置与颜色不足以让读屏
    // 软件分辨谁说的，所以标签必须还在，只是不在可见文字里。
    expect(rowOf(true)["aria-label"]).toBe(MINE_LABEL);
    expect(rowOf(false)["aria-label"]).toBe(OTHER_LABEL);
    expect(MINE_LABEL).toBe("我说");
    expect(OTHER_LABEL).toBe("对方说");
  });

  it("两种标签必须不同：相同就等于没有区分谁说的", () => {
    expect(rowOf(true)["aria-label"]).not.toBe(rowOf(false)["aria-label"]);
  });

  it("读最近几条的 URL 只在一处拼：展开与一轮跑完读同一个东西", () => {
    expect(messagesPath("t-1")).toBe(`/api/session/t-1/messages?limit=${PANEL_MESSAGES}`);
    expect(PANEL_MESSAGES).toBe(30);
  });

  it("气泡截断只多一个省略号，不超长也原样返回", () => {
    expect(shorten("短句")).toBe("短句");
    const long = "x".repeat(MAX_BUBBLE_CHARS + 10);
    const cut = shorten(long);
    expect(cut.length).toBe(MAX_BUBBLE_CHARS + 1);
    expect(cut.endsWith("…")).toBe(true);
    expect(cut.endsWith("……")).toBe(false);
  });
});
