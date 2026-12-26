// 一组工具的复选框：工具名 + 一句话说明（title 悬浮给全文）。
//
// 从 RolesPage 原样搬出（含 className，一字未改）。它只是"一组复选行"的渲染，
// 不碰任何状态 —— 勾没勾由调用方给 `selected`，点一下只回一个名字。

import type { ToolEntry } from "../../api";

export default function ToolGroup({
  label,
  entries,
  selected,
  onToggle,
}: {
  label: string;
  entries: ToolEntry[];
  selected: string[];
  onToggle: (name: string) => void;
}) {
  return (
    <div>
      <p className="text-xs font-medium text-slate-500">{label}</p>
      <div className="mt-1 grid grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2">
        {entries.map((t) => (
          <label
            key={t.name}
            className="flex cursor-pointer items-start gap-1.5 text-xs"
            title={t.description ?? ""}
          >
            <input
              type="checkbox"
              checked={selected.includes(t.name ?? "")}
              onChange={() => onToggle(t.name ?? "")}
              className="mt-0.5"
            />
            <span className="min-w-0">
              <code className="text-11 text-slate-700">{t.name}</code>
              <span className="block truncate text-slate-400">{t.description}</span>
            </span>
          </label>
        ))}
      </div>
    </div>
  );
}
