// 「关于与系统状态」子页签（P3-1 第二刀：从 pages/SettingsPage.tsx **逐字搬来**，
// 正文一字未动 —— 等价证明同 MemoryPanel：`SettingsPage.test.tsx` 从整页经 DOM 驱动，
// 382 支用例数一字不变；import 面由 tsc 的 noUnusedLocals 看守）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, type DomainInfo, type ModelSettings, type RoleCard, type ThreadRow } from "../api";
import { Button, Card } from "./ui";
import { DiagnosticsCard } from "./DiagnosticsCard";
import { ShellReleaseCard } from "./ShellReleaseCard";
import { UpdateCheckCard } from "./UpdateCheckCard";
import { UpdatePrefsCard } from "./UpdatePrefsCard";
import { describeError } from "../lib/errors";
import { useAppearance, type ThemeMode } from "../lib/appearance";

// ---------------------------------------------------------------- 关于与系统状态

export function AboutPanel({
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
  const [info, setInfo] = useState<{
    defaultBackend: string;
    plugins: string;
    roles: number;
    sessions: number;
  }>({ defaultBackend: "…", plugins: "…", roles: 0, sessions: 0 });
  const [refreshed, setRefreshed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [bgMsg, setBgMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const refreshedTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadInfo = useCallback(async () => {
    const [ms, domains, roles, sessions] = await Promise.all([
      api.get<ModelSettings>("/api/settings/models"),
      api.get<DomainInfo[]>("/api/domains"),
      api.get<RoleCard[]>("/api/roles"),
      api.get<ThreadRow[]>("/api/sessions"),
    ]);
    setInfo({
      defaultBackend: ms.default || "env 默认（local）",
      plugins: `${domains.length} 个域`,
      roles: roles.length,
      sessions: sessions.length,
    });
  }, []);

  useEffect(() => {
    loadInfo().catch((e) => setLoadError(`加载失败：${describeError(e)}`));
  }, [loadInfo]);

  useEffect(
    () => () => {
      if (refreshedTimer.current) clearTimeout(refreshedTimer.current);
    },
    [],
  );

  async function refreshInfo() {
    setRefreshing(true);
    try {
      await loadInfo();
      setLoadError("");
      setRefreshed(true);
      if (refreshedTimer.current) clearTimeout(refreshedTimer.current);
      refreshedTimer.current = setTimeout(() => setRefreshed(false), 2000);
    } catch (e) {
      setLoadError(`刷新失败：${describeError(e)}`);
    } finally {
      setRefreshing(false);
    }
  }

  const bgInputRef = useRef<HTMLInputElement>(null);
  const {
    material,
    palette,
    alpha,
    bgImage,
    bgBlur,
    bgDim,
    toggleMaterial,
    togglePalette,
    setAlpha,
    setBgImage,
    setBgBlur,
    setBgDim,
  } = useAppearance();

  /** 选一张本地图当背景：上传到本机数据根，拿到 URL 后交给外观层。 */
  async function uploadBg(file: File) {
    try {
      const form = new FormData();
      form.append("file", file);
      const body = await api.post<{ url: string }>("/api/appearance/background", form);
      setBgImage(body.url);
      setBgMsg({ ok: true, text: "背景图已设置" });
    } catch (e) {
      setBgMsg({ ok: false, text: `背景图上传失败：${describeError(e)}` });
    }
  }

  /** 移除背景图（同时删掉服务端那张，免得目录越积越多）。 */
  async function clearBg() {
    const name = bgImage.split("/").pop() || "";
    setBgImage("");
    if (!name) return;
    try {
      await api.del(`/api/appearance/background/${encodeURIComponent(name)}`);
    } catch {
      /* 删不掉不报错：界面上的"移除"已经生效（URL 不用了） */
    }
  }

  return (
    <div className="mt-6 space-y-4">
      {/* 外观三轴（2026-10-25）：材质（玻璃 ↔ 实板）、配色（暖 ↔ 冷）、明暗。
          三个开关正交 —— 毛玻璃的"透明"和暖色调是**两件事**，之前混成一锅就调不了。 */}
      <Card className="p-5">
        <h3 className="text-sm font-medium text-slate-900">外观</h3>
        <p className="mt-1 text-xs text-slate-400">
          材质、配色与明暗各管各的，任意组合都成立；切换即时生效、随本机记住。
        </p>
        <div className="mt-2.5 flex flex-wrap items-center gap-4">
          <span className="flex items-center gap-2 text-xs text-slate-500">
            材质
            <span className="rounded-lg bg-slate-100 px-2 py-1">
              {material === "glass" ? "毛玻璃" : "实板"}
            </span>
            <button
              onClick={toggleMaterial}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-blue-300 dark:hover:border-blue-700"
            >
              切换为{material === "glass" ? "实板" : "毛玻璃"}
            </button>
          </span>
          <span className="flex items-center gap-2 text-xs text-slate-500">
            配色
            <span className="rounded-lg bg-slate-100 px-2 py-1">
              {palette === "warm" ? "暖可可" : "冷中性"}
            </span>
            <button
              onClick={togglePalette}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-blue-300 dark:hover:border-blue-700"
            >
              切换为{palette === "warm" ? "冷中性" : "暖可可"}
            </button>
          </span>
          {/* 透明度：**整个界面**的透光量（0 = 底色全实，100 = 底色全透）。
              可输入任意值（数字框）+ 拖动（滑杆）—— 用户要的是"能输"，不是几个档位。 */}
          <label className="flex items-center gap-2 text-xs text-slate-500">
            透明度
            <input
              type="number"
              min={0}
              max={100}
              value={alpha}
              onChange={(e) => setAlpha(Number(e.target.value))}
              className="w-16 rounded-lg border border-slate-200 bg-surface px-2 py-1 text-xs"
              aria-label="界面透明度（百分比）"
            />
            <span>%</span>
            <input
              type="range"
              min={0}
              max={100}
              value={alpha}
              onChange={(e) => setAlpha(Number(e.target.value))}
              className="w-32 accent-[var(--accent)]"
              aria-label="界面透明度滑杆"
            />
          </label>
          {(onToggleTheme || onSelectThemeMode) && (
            <span className="flex items-center gap-2 text-xs text-slate-500">
              明暗
              <span className="rounded-lg bg-slate-100 px-2 py-1">
                {theme === "dark" ? "暗色" : "亮色"}
              </span>
              {onSelectThemeMode ? (
                <span
                  role="group"
                  aria-label="明暗模式"
                  className="inline-flex overflow-hidden rounded-lg border border-slate-200"
                >
                  {(
                    [
                      ["light", "亮色"],
                      ["dark", "暗色"],
                      ["system", "跟随系统"],
                    ] as const
                  ).map(([value, label]) => {
                    const active = (themeMode ?? "system") === value;
                    return (
                      <button
                        key={value}
                        type="button"
                        aria-pressed={active}
                        onClick={() => onSelectThemeMode(value)}
                        className={`px-2.5 py-1 text-xs ${
                          active
                            ? "bg-blue-50 text-blue-700 dark:bg-blue-900/30 dark:text-blue-300"
                            : "text-slate-600 hover:bg-slate-50 dark:hover:bg-slate-800"
                        }`}
                      >
                        {label}
                      </button>
                    );
                  })}
                </span>
              ) : (
                onToggleTheme && (
                  <button
                    type="button"
                    onClick={onToggleTheme}
                    className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-blue-300 dark:hover:border-blue-700"
                  >
                    切换为{theme === "dark" ? "亮色" : "暗色"}
                  </button>
                )
              )}
            </span>
          )}
        </div>
      </Card>

      {/* 背景图（2026-10-25，第五轴）：选一张本地图当界面的底 —— 有了它，
          "透明度"才看得出层次（不然只是把底色调淡）。模糊与暗化是**可读性保障**：
          没有暗化，图上的字会看不清。 */}
      <Card className="p-5">
        <h3 className="text-sm font-medium text-slate-900">背景图</h3>
        <p className="mt-1 text-xs text-slate-400">
          选一张本地图片当界面的底（png/jpg/webp/gif）。图片存在本机数据根里，不出网。
        </p>
        <div className="mt-2.5 flex flex-wrap items-center gap-3">
          <input
            ref={bgInputRef}
            type="file"
            accept=".png,.jpg,.jpeg,.webp,.gif"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void uploadBg(f);
              e.target.value = "";
            }}
          />
          <Button variant="outline" size="sm" type="button" onClick={() => bgInputRef.current?.click()}>
            选一张图
          </Button>
          {bgImage && (
            <>
              <span className="rounded-lg bg-slate-100 px-2 py-1 text-11 text-slate-500">
                已设置
              </span>
              <Button variant="ghost" size="sm" type="button" onClick={() => void clearBg()}>
                移除
              </Button>
            </>
          )}
          {bgMsg && (
            <span
              className={`text-11 ${
                bgMsg.ok ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"
              }`}
            >
              {bgMsg.text}
            </span>
          )}
          <label className="flex items-center gap-1.5 text-xs text-slate-500">
            模糊
            <input
              type="range"
              min={0}
              max={24}
              value={bgBlur}
              onChange={(e) => setBgBlur(Number(e.target.value))}
              className="w-24 accent-[var(--accent)]"
              aria-label="背景图模糊"
            />
            <span className="w-8 text-11">{bgBlur}px</span>
          </label>
          <label className="flex items-center gap-1.5 text-xs text-slate-500">
            暗化
            <input
              type="range"
              min={0}
              max={80}
              value={Math.round(bgDim * 100)}
              onChange={(e) => setBgDim(Number(e.target.value) / 100)}
              className="w-24 accent-[var(--accent)]"
              aria-label="背景图暗化"
            />
            <span className="w-8 text-11">{Math.round(bgDim * 100)}%</span>
          </label>
        </div>
      </Card>

      <Card className="p-5">
        <h3 className="text-sm font-medium text-slate-900">关于</h3>
        <p className="mt-1.5 text-xs leading-relaxed text-slate-500">
          多角色对话 Agent 控制台。
        </p>
        <p className="mt-1 text-xs text-slate-400">语言：简体中文（内置）</p>
      </Card>

      <Card className="p-5">
        <div className="flex items-center justify-between gap-3">
          <h3 className="text-sm font-medium text-slate-900">系统状态</h3>
          {/* 「刷新状态」原来长在演示数据卡上（用户 2026-11-09：那卡"点了没啥反应"）——
              它刷的其实就是这四个计数，收进本卡标题行，动机和效果对得上。 */}
          <Button variant="outline" size="sm" disabled={refreshing} onClick={() => void refreshInfo()}>
            {refreshing ? "刷新中…" : refreshed ? "已刷新 ✓" : "刷新状态"}
          </Button>
        </div>
        {loadError && <p className="mt-1 text-xs text-red-600 dark:text-red-400">{loadError}</p>}
        <dl className="mt-2 grid grid-cols-1 gap-x-6 gap-y-2 text-xs sm:grid-cols-2">
          <div className="flex justify-between border-b border-slate-100 py-1 dark:border-white/10">
            <dt className="text-slate-400">对话默认（服务页第 1 位）</dt>
            <dd className="font-mono">{info.defaultBackend}</dd>
          </div>
          <div className="flex justify-between border-b border-slate-100 py-1 dark:border-white/10">
            <dt className="text-slate-400">领域数量</dt>
            <dd className="font-mono">{info.plugins}</dd>
          </div>
          <div className="flex justify-between border-b border-slate-100 py-1 dark:border-white/10">
            <dt className="text-slate-400">角色卡数量</dt>
            <dd className="font-mono">{info.roles}</dd>
          </div>
          <div className="flex justify-between border-b border-slate-100 py-1 dark:border-white/10">
            <dt className="text-slate-400">对话数量</dt>
            <dd className="font-mono">{info.sessions}</dd>
          </div>
        </dl>
        <p className="mt-2 text-11 text-slate-400">
          对话默认谁算、失败时依次回退给谁 → 在「服务」里改；模型的增删与它的密钥 → 在「模型」里改。
          领域常开，某个角色能用哪些工具 → 在角色卡的工具白名单里改。
        </p>
      </Card>

      {/* 演示数据卡整体退场（用户 2026-11-09：「第三个页签里的演示数据，有啥用，感觉没啥用」）。
          它剩下的两个按钮里，「刷新状态」收进了系统状态卡（它刷的就是那四个计数）；
          「前往对话」只是换个页签跳转，顶栏本来就有。seed_demo_data.py 脚本仍在仓库，
          要用的人照旧从命令行跑 —— 界面不给一个名不副实的入口。 */}

      {/* 检查更新（设计稿《更新机制与OCR随包》）：只读比对，判据在后端，这里照实画。 */}
      <UpdateCheckCard />

      {/* 更新设置（下载镜像）：偏好住在壳里，所以这张卡只在桌面壳里出现。 */}
      <UpdatePrefsCard />

      {/* 诊断（P2-②）：一键导出诊断包 —— 错误签名 + 双日志 + 版本指纹，报 bug 附带现场。 */}
      <DiagnosticsCard />

      {/* 桌面壳安装包（D②-4）：没有产物时整卡不渲染，所以它放在最后也不会在页面上留空位。 */}
      <ShellReleaseCard />
    </div>
  );
}
