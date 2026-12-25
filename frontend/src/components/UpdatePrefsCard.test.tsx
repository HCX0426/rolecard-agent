// @vitest-environment jsdom
//
// UpdatePrefsCard（设置→关于 的更新设置卡）的接线测试。
//
// 钉四件事：
//   · 壳没有这两个通道（B/S、或新界面跑在旧壳里）⇒ 整卡不渲染；
//   · 读到的偏好照实画（镜像值、通道、间隔）；
//   · 保存后**照壳归一化后的值**重画，且坏 URL 要说"没被收下、仍是直连" ——
//     把坏值悄悄打回直连却仍显示用户填的地址，就是本仓反复的"读数分裂"；
//   · 存不下（通道返回 null）时如实报错，不假装成功。

import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UpdatePrefsCard } from "./UpdatePrefsCard";
import type { ShellBridge, UpdaterPrefsView } from "../lib/shell";

function prefs(overrides: Partial<UpdaterPrefsView> = {}): UpdaterPrefsView {
  return {
    checkOnStartup: true,
    autoDownload: false,
    autoInstallOnQuit: false,
    channel: "stable",
    checkIntervalMinutes: 360,
    mirror: "",
    prefsPath: "C:\\Users\\x\\AppData\\Roaming\\rolecard\\updater-prefs.json",
    intervals: [30, 60, 360, 1440],
    ...overrides,
  };
}

function withShell(patch: Partial<ShellBridge>) {
  const shell = {
    backendUrl: () => Promise.resolve("http://127.0.0.1:8000"),
    backendReachable: () => Promise.resolve(true),
    openSession: vi.fn(),
    notify: vi.fn(),
    onRequestOpenThread: vi.fn(),
    ollamaOwner: vi.fn(),
    startOllama: vi.fn(),
    stopOllama: vi.fn(),
    pickDirectory: vi.fn(),
    ...patch,
  } as unknown as ShellBridge;
  window.rolecardShell = shell;
  return shell;
}

async function mount() {
  render(<UpdatePrefsCard />);
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(() => {
  delete window.rolecardShell;
});

describe("UpdatePrefsCard", () => {
  it("壳里没有这条通道（旧壳 / 浏览器）：整卡不渲染", async () => {
    withShell({});
    await mount();
    expect(screen.queryByText("更新设置")).toBeNull();
  });

  it("浏览器里没有壳：整卡不渲染", async () => {
    delete window.rolecardShell;
    await mount();
    expect(screen.queryByText("更新设置")).toBeNull();
  });

  it("读到偏好：镜像值、通道与间隔照实画", async () => {
    withShell({
      updaterPrefs: vi.fn().mockResolvedValue(
        prefs({ mirror: "https://m.example.com/r", channel: "beta", checkIntervalMinutes: 60 }),
      ),
      setUpdaterPrefs: vi.fn(),
    });
    await mount();
    expect(screen.getByText("更新设置")).toBeTruthy();
    expect((screen.getByLabelText(/下载镜像前缀/) as HTMLInputElement).value).toBe(
      "https://m.example.com/r",
    );
    expect(screen.getByText(/灰度通道 · 每小时/)).toBeTruthy();
    // beta 通道的清单文件名与 stable 不同，这句话必须跟着通道换。
    expect(screen.getByText(/beta\.yml/)).toBeTruthy();
  });

  it("保存成功：照壳归一化后的值重画", async () => {
    const set = vi.fn().mockResolvedValue(prefs({ mirror: "https://m.example.com/r" }));
    withShell({ updaterPrefs: vi.fn().mockResolvedValue(prefs()), setUpdaterPrefs: set });
    await mount();
    const input = screen.getByLabelText(/下载镜像前缀/) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "https://m.example.com/r" } });
    await act(async () => {
      fireEvent.click(screen.getByText("保存"));
      await Promise.resolve();
    });
    expect(set).toHaveBeenCalledWith({ mirror: "https://m.example.com/r" });
    expect((screen.getByLabelText(/下载镜像前缀/) as HTMLInputElement).value).toBe(
      "https://m.example.com/r",
    );
    expect(screen.getByText(/已存：https:\/\/m\.example\.com\/r/)).toBeTruthy();
  });

  it("填了非法地址：壳打回直连，页面必须说'没被收下'而不是显示原值", async () => {
    // 壳的 normalizeMirror 只收 http(s)，`ftp://` 会被打回空串（= 直连）。
    const set = vi.fn().mockResolvedValue(prefs({ mirror: "" }));
    withShell({ updaterPrefs: vi.fn().mockResolvedValue(prefs()), setUpdaterPrefs: set });
    await mount();
    fireEvent.change(screen.getByLabelText(/下载镜像前缀/), { target: { value: "ftp://bad" } });
    await act(async () => {
      fireEvent.click(screen.getByText("保存"));
      await Promise.resolve();
    });
    expect((screen.getByLabelText(/下载镜像前缀/) as HTMLInputElement).value).toBe("");
    expect(screen.getByText(/这个地址没被收下/)).toBeTruthy();
    // 关键：不许出现"已存：ftp://bad"这种假回执。
    expect(screen.queryByText(/已存：ftp:\/\/bad/)).toBeNull();
  });

  it("壳返回 null（存不下）：如实报错，不假装成功", async () => {
    withShell({
      updaterPrefs: vi.fn().mockResolvedValue(prefs()),
      setUpdaterPrefs: vi.fn().mockResolvedValue(null),
    });
    await mount();
    fireEvent.change(screen.getByLabelText(/下载镜像前缀/), { target: { value: "https://x" } });
    await act(async () => {
      fireEvent.click(screen.getByText("保存"));
      await Promise.resolve();
    });
    expect(screen.getByText(/没能存下镜像设置/)).toBeTruthy();
  });
});
