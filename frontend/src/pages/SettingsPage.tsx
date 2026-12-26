import { useState } from "react";
import { Tabs } from "../components/ui";
import { AboutPanel } from "../components/AboutPanel";
import { RuntimePanel } from "../components/RuntimePanel";
import { AuditPanel } from "../components/AuditPanel";
import { ModelsPanel } from "../components/ModelsPanel";
import { ServicesPanel } from "../components/ServicesPanel";
import type { ThemeMode } from "../lib/appearance";

// 设置页子页签：模型（凭据组 + 模型行，见 components/ModelsPanel）/ 服务（运行时状态与降级
// 策略）/ 关于 / 运行环境 / 审计。
// IA 迁出的账：2026-10-24「扩展」（MCP）升为顶层「工具」页、知识库并入「资料」页知识库
// 区块；2026-10-30 记忆三卡整族出设置 —— 跨会话记忆 + 主动开口升顶层「记忆」页签
// （pages/MemoryPage），任务目录更名「工作区」由角色卡页托管（components/WorkspacePanel）。
// 设置页从此只装环境与凭据：模型 / 服务 / 关于 / 运行环境 / 审计。
const SETTINGS_TABS = [
  { key: "models", label: "模型" },
  { key: "services", label: "服务" },
  { key: "about", label: "关于与系统状态" },
  { key: "runtime", label: "运行环境" },
  { key: "audit", label: "审计" },
] as const;

type SettingsTab = (typeof SETTINGS_TABS)[number]["key"];

export default function SettingsPage({
  theme,
  themeMode,
  onSelectThemeMode,
  onToggleTheme,
}: {
  theme?: string;
  themeMode?: ThemeMode;
  onSelectThemeMode?: (mode: ThemeMode) => void;
  onToggleTheme?: () => void;
}) {
  const [tab, setTab] = useState<SettingsTab>("models");
  // 首次激活才挂载，之后保持挂载（hidden）—— 避免一进设置就同时请求五个子页签
  // （尤其服务页会立刻发真实探测）；同时保留切回页签时的表单/滚动状态。
  const [visited, setVisited] = useState<Set<SettingsTab>>(() => new Set<SettingsTab>(["models"]));

  function selectTab(next: SettingsTab) {
    setTab(next);
    setVisited((prev) => {
      if (prev.has(next)) return prev;
      const copy = new Set(prev);
      copy.add(next);
      return copy;
    });
  }

  return (
    <div className="h-full overflow-y-auto p-4 md:p-6">
      <div className="mx-auto max-w-3xl">
        <h2 className="text-base font-semibold text-slate-900">设置</h2>
        {/* 子页签条：全站统一的 ui/Tabs（2026-10-30 从下划线式收编，三套语言归一）。 */}
        <Tabs
          className="mt-4"
          ariaLabel="设置页区块"
          items={SETTINGS_TABS.map(({ key, label }) => ({ key, label }))}
          active={tab}
          onChange={selectTab}
        />
        {/* 子页签「首次激活才挂载、之后保持挂载 + hidden」：条件渲染每次切页签重新挂载
            会重发请求；全量常驻又会让一进设置就同时请求五个面板（服务页的探活是真实外发）。
            激活同步走 ServicesPanel 的 visible prop：隐藏→显示只重取一次台账（本地 GET，
            零外发）；探测只在首次可见时发一次。 */}
        {visited.has("about") && (
          <div className={tab === "about" ? "" : "hidden"}>
            <AboutPanel
              theme={theme}
              themeMode={themeMode}
              onSelectThemeMode={onSelectThemeMode}
              onToggleTheme={onToggleTheme}
            />
          </div>
        )}
        {visited.has("models") && (
          <div className={tab === "models" ? "" : "hidden"}>
            <ModelsPanel onOpenServices={() => selectTab("services")} />
          </div>
        )}
        {visited.has("services") && (
          <div className={tab === "services" ? "" : "hidden"}>
            <ServicesPanel visible={tab === "services"} />
          </div>
        )}
        {visited.has("runtime") && (
          <div className={tab === "runtime" ? "" : "hidden"}>
            <RuntimePanel />
          </div>
        )}
        {visited.has("audit") && (
          <div className={tab === "audit" ? "" : "hidden"}>
            <AuditPanel />
          </div>
        )}
      </div>
    </div>
  );
}
