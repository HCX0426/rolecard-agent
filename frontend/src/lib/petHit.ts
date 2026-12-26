/** 桌宠命中判定的纯几何（从 `pages/PetPage.tsx` 抽出，2026-12-27 模块化）。
 *
 *  为什么值得单独一个文件：桌宠那扇窗是**透明置顶窗**，"点没点到她"直接决定
 *  "点桌面会不会被吃掉"，而这段判据此前混在 1400 行的页面里、只能靠整页测试间接覆盖。
 *  抽出来后可以按坐标逐条钉（`lib/petHit.test.ts`），页面只管"量到哪块 DOM"。
 *
 *  与 `shell/main/petDockGeometry.ts` 的分工：那边是**壳与页面共用的常量与趴边几何**
 *  （唯一出处），这边只做"给定矩形与坐标，算不算命中"这一件事，不持有任何尺寸。
 */

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** 落点在不在这块矩形里（横纵各给一段余量；`padY` 缺省与 `padX` 相同）。
 *
 *  余量存在的理由：发梢、投影是半透明的，紧贴内容框判定会把"看起来在画上"的点漏掉。
 *  但余量不能无限放大 —— 它同时决定"她周围多少空气也算她"，放大了就是把桌面点击吃掉。
 */
export function inRect(
  r: Rect,
  x: number,
  y: number,
  padX: number,
  padY: number = padX,
): boolean {
  return (
    x >= r.left - padX &&
    x <= r.left + r.width + padX &&
    y >= r.top - padY &&
    y <= r.top + r.height + padY
  );
}
