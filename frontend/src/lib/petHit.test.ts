// 桌宠命中判定的纯几何：钉住"余量算进去、边界算在内、四角不重复计"。
import { describe, expect, it } from "vitest";

import { inRect, type Rect } from "./petHit";

const BOX: Rect = { left: 100, top: 200, width: 160, height: 184 };

describe("inRect", () => {
  it("框内正中命中", () => {
    expect(inRect(BOX, 180, 292, 0)).toBe(true);
  });

  it("四边正好压线算命中（闭区间：不做半像素歧义）", () => {
    expect(inRect(BOX, 100, 200, 0)).toBe(true);
    expect(inRect(BOX, 260, 384, 0)).toBe(true);
  });

  it("余量内的近处算命中，余量外的远处不算", () => {
    expect(inRect(BOX, 95, 292, 6)).toBe(true);
    expect(inRect(BOX, 93, 292, 6)).toBe(false);
  });

  it("横纵余量可以分开给（趴边时纵向不该放宽）", () => {
    expect(inRect(BOX, 180, 190, 6, 0)).toBe(false);
    expect(inRect(BOX, 180, 190, 6, 10)).toBe(true);
  });

  it("负余量收缩判定范围（内容框比盒子小时用）", () => {
    expect(inRect(BOX, 98, 292, -6)).toBe(false);
    expect(inRect(BOX, 107, 292, -6)).toBe(true);
  });
});
