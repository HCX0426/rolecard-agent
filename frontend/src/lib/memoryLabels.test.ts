import { describe, expect, it } from "vitest";

import {
  CADENCES,
  CATEGORY_META,
  categoryLabel,
  importanceLabel,
  MAX_FACT,
  sourceLabel,
} from "./memoryLabels";

describe("记忆页的标签表（2026-12-27 从 MemoryPage 抽出）", () => {
  it("显著性的第 2 档必须叫「要紧」——后端 prompt 用的是同一个词", () => {
    // 界面与模型看到的必须同词，否则用户在面板上标的档与 prompt 里那个标签对不上。
    expect(importanceLabel(2)).toBe("要紧");
    expect(importanceLabel(0)).toBe("次要");
    expect(importanceLabel(1)).toBe("一般");
  });

  it("超出三档的值回落到「一般」，不把数字塞进「已标为「…」」里", () => {
    expect(importanceLabel(3)).toBe("一般");
  });

  it("未知类别与未知来源原样回显，不藏信息", () => {
    expect(categoryLabel("longterm")).toBe("长期记忆");
    expect(categoryLabel("brand_new")).toBe("brand_new");
    expect(sourceLabel("manual")).toBe("手动");
    expect(sourceLabel("new_source")).toBe("new_source");
  });

  it("每轮注入的类别是长期记忆与角色自记（与后端默认同口径）", () => {
    expect(CATEGORY_META.filter((c) => c.injectByDefault).map((c) => c.key)).toEqual([
      "longterm",
      "self",
    ]);
  });

  it("提取档位与字数上限是界面与后端的同一档", () => {
    expect(CADENCES).toEqual(["0", "6", "12", "24"]);
    expect(CADENCES[0]).toBe("0"); // "0" = 关
    expect(MAX_FACT).toBe(200);
  });
});
