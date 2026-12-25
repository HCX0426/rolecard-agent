// 「更新设置」卡（设置→关于）。**只在桌面壳里出现**：偏好本体住在壳的
// `userData/updater-prefs.json`，B/S（纯浏览器）下没有这份文件，也就没有可改的东西。
//
// 为什么要有这张卡：此前托盘菜单能改三档开关、通道与检查间隔，唯独「下载镜像」只能
// 手改 JSON（菜单承载不了 URL 输入，`type:"input"` 只在 macOS 有效）。而镜像恰恰是
// **换机器装机时最该用的一条路** —— 别的机器直连 GitHub 慢或不通。所以这条缺口补在这里：
// 一个输入框 + 保存，其余开关仍留在托盘（两边同一份偏好，同一个写入口）。
//
// 三条纪律：
//   ① **坏值如实说**：镜像 URL 非法时壳会把它打回直连，页面要显示「已存，实际生效的是
//      直连」，而不是让用户以为自己已经切到镜像 —— 读数分裂比没这功能更贵。
//   ② **改完立刻回读**：保存的返回值就是壳归一化之后的实际值，页面照它画，不自己猜。
//   ③ **壳没这条能力就不画**：旧壳没有这两个通道（`dist` 由后端随时更新、安装包偶尔才
//      重打，新界面完全可能跑在旧壳里）⇒ 整卡不渲染，而不是留一个点不动的按钮。
import { useCallback, useEffect, useState } from "react";

import { shellBridge, type UpdaterPrefsView } from "../lib/shell";

const INTERVAL_LABELS: Record<number, string> = {
  30: "每 30 分钟",
  60: "每小时",
  360: "每 6 小时",
  1440: "每天",
};

export function UpdatePrefsCard() {
  const [prefs, setPrefs] = useState<UpdaterPrefsView | null>(null);
  const [mirror, setMirror] = useState("");
  const [msg, setMsg] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    const bridge = shellBridge();
    if (!bridge?.updaterPrefs) return;
    try {
      const loaded = await bridge.updaterPrefs();
      if (!loaded) return;
      setPrefs(loaded);
      setMirror(loaded.mirror);
    } catch {
      /* 问不到就不画这张卡：它是可选设置，不该在关于页留一个报错位 */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const save = useCallback(async () => {
    const bridge = shellBridge();
    if (!bridge?.setUpdaterPrefs) return;
    setSaving(true);
    try {
      const saved = await bridge.setUpdaterPrefs({ mirror });
      if (!saved) {
        setMsg("没能存下镜像设置。");
        return;
      }
      // 存回来的**是归一化后的值**（壳那边打的回直连），照它画。
      setPrefs(saved);
      setMirror(saved.mirror);
      const wanted = mirror.trim();
      setMsg(
        wanted !== "" && saved.mirror === ""
          ? "这个地址没被收下（只认 http/https），现在仍是直连 GitHub。"
          : saved.mirror === ""
            ? "已存：直连 GitHub。"
            : `已存：${saved.mirror}`,
      );
    } catch {
      setMsg("没能存下镜像设置。");
    } finally {
      setSaving(false);
    }
  }, [mirror]);

  if (!prefs) return null;

  return (
    <div className="rounded-xl border border-slate-200 bg-surface p-5">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium text-slate-900">更新设置</h3>
        <span className="text-11 text-slate-400">
          {prefs.channel === "beta" ? "灰度通道" : "正式通道"} ·{" "}
          {INTERVAL_LABELS[prefs.checkIntervalMinutes] ?? `${prefs.checkIntervalMinutes} 分钟`}
        </span>
      </div>
      <label className="mt-3 block text-xs text-slate-600" htmlFor="update-mirror">
        下载镜像前缀（留空 = 直连 GitHub）
      </label>
      <div className="mt-1.5 flex items-center gap-2">
        <input
          id="update-mirror"
          value={mirror}
          onChange={(event) => setMirror(event.target.value)}
          placeholder="https://mirror.example.com/rolecard"
          className="flex-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-700 outline-none focus:border-blue-300 dark:border-slate-700 dark:text-slate-200"
        />
        <button
          onClick={() => void save()}
          disabled={saving}
          className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-blue-300 disabled:opacity-50 dark:hover:border-blue-700"
        >
          {saving ? "存…" : "保存"}
        </button>
      </div>
      <p className="mt-1.5 text-11 text-slate-400">
        镜像只需把 GitHub Release 的安装包原样铺在一个目录下（清单文件名{" "}
        {latestYmlName(prefs.channel)}）。
        其余开关（启动时检查 / 自动下载 / 退出时自动安装 / 通道 / 检查间隔）在托盘菜单里。
      </p>
      {msg && <p className="mt-1.5 text-xs text-slate-500">{msg}</p>}
      <p className="mt-1 text-11 text-slate-400">
        偏好文件：<span className="font-mono break-all">{prefs.prefsPath}</span>
      </p>
    </div>
  );
}

/**
 * 镜像清单文件名。**不写死**：stable 通道是 `latest.yml`，beta 是 `beta.yml`
 * （electron-updater 的通道 feed 规则，见壳侧 `updateFeedback.mirrorFeed`）。
 * 这里按当前通道算，通道换了这句话也跟着换 —— 抄一份常量就会在换通道时说错话。
 */
function latestYmlName(channel: "stable" | "beta" = "stable"): string {
  return channel === "beta" ? "beta.yml" : "latest.yml";
}
