// @vitest-environment jsdom
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { useShellFlag } from "./useShellFlag";
import type { ShellBridge } from "../lib/shell";

type Handler = ((value: unknown) => void) | null;

/** 造一个假壳：`read` 给首值，`subscribe` 记住 handler 供测试推值。 */
function fakeShell(read: () => Promise<unknown>) {
  const handlers: Handler[] = [];
  const bridge = {
    petFlag: read,
    onPetFlag: (h: Handler) => {
      handlers.push(h);
    },
  };
  (window as unknown as { rolecardShell?: unknown }).rolecardShell = bridge;
  return {
    push: (value: unknown) => handlers[handlers.length - 1]?.(value),
    unsubscribed: () => handlers[handlers.length - 1] === null,
  };
}

/** 只取壳上那一对方法（测试用的假方法名）。签名按 `ShellBridge` 收，才能当 `pick` 传进去。 */
function channel<T>(bridge: ShellBridge) {
  const b = bridge as unknown as {
    petFlag?: () => Promise<T>;
    onPetFlag?: (h: ((value: T) => void) | null) => void;
  };
  return b.petFlag && b.onPetFlag
    ? { read: () => b.petFlag!(), subscribe: (h: ((value: T) => void) | null) => b.onPetFlag!(h) }
    : null;
}

afterEach(() => {
  delete (window as unknown as { rolecardShell?: unknown }).rolecardShell;
  vi.restoreAllMocks();
});

describe("useShellFlag（2026-12-27 从 PetPage 三处样板抽出）", () => {
  it("首值要 pull：push 早于监听就是丢消息", async () => {
    fakeShell(async () => false);
    const { result } = renderHook(() => useShellFlag<boolean>(channel, (v) => v, true));
    await waitFor(() => expect(result.current.current).toBe(false));
  });

  it("问不到就保持默认，不报错（旧壳与 IPC 抛错都是常态）", async () => {
    fakeShell(async () => {
      throw new Error("旧壳没这条通道");
    });
    const { result } = renderHook(() => useShellFlag<boolean>(channel, (v) => v, true));
    await new Promise((r) => setTimeout(r, 10));
    expect(result.current.current).toBe(true);
  });

  it("推来的值要过 accept（非法值回落默认，别让坏数把界面锁死）", async () => {
    const shell = fakeShell(async () => 5);
    const { result } = renderHook(() =>
      useShellFlag<number>(channel, (ms) => (typeof ms === "number" && ms >= 0 ? ms : 0), 0),
    );
    await waitFor(() => expect(result.current.current).toBe(5));
    shell.push(-1);
    expect(result.current.current).toBe(0);
  });

  it("值变了要通知 onValue，否则只改 ref 不重渲染", async () => {
    const shell = fakeShell(async () => false);
    const seen: boolean[] = [];
    renderHook(() => useShellFlag<boolean>(channel, (v) => v, true, (v) => seen.push(v)));
    await waitFor(() => expect(seen).toEqual([false]));
    shell.push(true);
    expect(seen).toEqual([false, true]);
  });

  it("卸载时注销（传 null）且不再写值", async () => {
    const shell = fakeShell(async () => true);
    const { result, unmount } = renderHook(() =>
      useShellFlag<boolean>(channel, (v) => v, false),
    );
    await waitFor(() => expect(result.current.current).toBe(true));
    unmount();
    expect(shell.unsubscribed()).toBe(true);
  });

  it("浏览器里没有壳：保持默认，不抛错", async () => {
    const { result } = renderHook(() => useShellFlag<boolean>(channel, (v) => v, true));
    await new Promise((r) => setTimeout(r, 10));
    expect(result.current.current).toBe(true);
  });
});
