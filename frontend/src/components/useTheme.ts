// 明暗模式（亮色 / 暗色 / 跟随系统）。判据与落地都在 lib/appearance.ts
// （readThemeMode / resolveTheme / applyTheme / saveThemeMode）—— 这个文件只做订阅与转发：
// 键名、判据、DOM 落地各只有一处；index.html 的首帧脚本按同一套规则抄。
//
// 2026-12-26：以前只有一个 toggle，按下就钉成 light/dark，「跟随系统」从此回不去，且
// 系统偏好中途变化不会实时跟随。现在显式三模式；选「跟随系统」时监听 matchMedia 变化，
// 只改 <html> 的 .dark + data-theme（颜色由 index.css 的变量切换，JS 不写具体颜色）。
import { useCallback, useEffect, useState } from "react";

import {
  applyTheme,
  readThemeMode,
  resolveTheme,
  saveThemeMode,
  type Theme,
  type ThemeMode,
} from "../lib/appearance";

export type { Theme, ThemeMode };

export function useTheme() {
  const [mode, setModeState] = useState<ThemeMode>(readThemeMode);
  const [theme, setThemeState] = useState<Theme>(() => resolveTheme(mode));

  const setMode = useCallback((next: ThemeMode) => {
    const effective = resolveTheme(next);
    applyTheme(effective);
    saveThemeMode(next);
    setModeState(next);
    setThemeState(effective);
  }, []);

  /** 兼容旧的二态切换：把当前生效的明暗翻到另一档并显式记住。 */
  const toggle = useCallback(() => {
    const next: Theme = theme === "dark" ? "light" : "dark";
    applyTheme(next);
    saveThemeMode(next);
    setModeState(next);
    setThemeState(next);
  }, [theme]);

  useEffect(() => {
    if (mode !== "system") return;
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const sync = () => {
      const next: Theme = media.matches ? "dark" : "light";
      applyTheme(next);
      setThemeState(next);
    };
    sync();
    if (typeof media.addEventListener === "function") {
      media.addEventListener("change", sync);
      return () => media.removeEventListener("change", sync);
    }
    // 老 Safari / 极简 matchMedia 桩只有 addListener/removeListener。
    if (typeof media.addListener === "function") {
      media.addListener(sync);
      return () => media.removeListener(sync);
    }
    return undefined;
  }, [mode]);

  return { theme, mode, setMode, toggle };
}
