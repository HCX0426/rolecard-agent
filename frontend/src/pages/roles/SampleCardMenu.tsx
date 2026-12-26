// 「示例卡 ▾」下拉：内置示例卡一键导入。
//
// 拆出来的判据（不是行数）：这段是"按钮 + 菜单 + 菜单项"的自洽单元，和角色列表、
// 编辑表单都不共享任何值 —— 唯一进出的就是"开/关"和"点了哪张样例"。留在 RolesPage 里
// 时它夹在导入按钮与新建按钮中间，改导入流程得跨过它读。`SAMPLE_CARDS` 是这菜单自己的
// 内容清单（卡片实体在 `public/st-cards/`），跟着它一起走。
//
// 不管什么：不读角色表、不碰表单、不发请求 —— `onPick` 交回文件名，导入与状态栏
// 归 RolesPage（导入失败要写进页面顶部那条 Notice，那是页级的事）。

import { Button } from "../../components/ui";

/** 随包发布的规范样例（离线、无许可证雷区）。ST 官方仓库本身不带成品卡，所以这些是
 *  我们按 V2/V1 规范写的 —— 构建时进 dist，由后端静态托管，fetch 同源直取。 */
const SAMPLE_CARDS = [
  {
    file: "travel-planner.v2.json",
    label: "凛 · 旅行规划师（V2，含世界书与交替开场白）",
  },
  {
    file: "travel-planner.v2.png",
    label: "凛 · 同一张的 PNG 内嵌卡",
  },
  {
    file: "code-reviewer.v1.json",
    label: "CodeReviewer（V1 平铺老格式）",
  },
];

export default function SampleCardMenu({
  open,
  onOpenChange,
  importing,
  onPick,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** 导入在途时整条菜单灰掉（防止连点导入两张卡）。 */
  importing: boolean;
  onPick: (file: string) => void;
}) {
  return (
    <div className="relative">
      <Button
        variant="outline"
        disabled={importing}
        onClick={() => onOpenChange(!open)}
        aria-expanded={open}
        aria-haspopup="menu"
      >
        示例卡 ▾
      </Button>
      {open && (
        <div className="absolute right-0 z-20 mt-1 w-72 rounded-lg border border-slate-200 bg-surface p-1.5 shadow-lg">
          <p className="px-2 pb-1 pt-0.5 text-11 text-slate-400">随包样例，一键导入。</p>
          {SAMPLE_CARDS.map((sc) => (
            <button
              key={sc.file}
              type="button"
              disabled={importing}
              onClick={() => onPick(sc.file)}
              className="block w-full rounded px-2 py-1.5 text-left text-xs text-slate-600 hover:bg-slate-200 hover:text-slate-700 disabled:opacity-50"
            >
              {sc.label}
            </button>
          ))}
          <button
            type="button"
            onClick={() => onOpenChange(false)}
            className="mt-1 block w-full rounded px-2 py-1 text-left text-11 text-slate-400 hover:bg-slate-100"
          >
            关闭示例列表
          </button>
        </div>
      )}
    </div>
  );
}
