// @vitest-environment jsdom
import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ApiError } from "../api";
import { useAsyncAction } from "./useAsyncAction";

describe("useAsyncAction", () => {
  it("成功：动作执行、busy 起落、返回 true，出口不被打扰", async () => {
    const outlet = vi.fn();
    const { result } = renderHook(() => useAsyncAction(outlet));
    const action = vi.fn().mockResolvedValue(undefined);
    let ok!: boolean;
    await act(async () => {
      ok = await result.current.run(action);
    });
    expect(ok).toBe(true);
    expect(action).toHaveBeenCalledTimes(1);
    expect(result.current.busy).toBe(false);
    expect(outlet).not.toHaveBeenCalled();
  });

  it("失败：describeError 的文案进出口（带 warn 语气）、返回 false、busy 复位", async () => {
    const outlet = vi.fn();
    const { result } = renderHook(() => useAsyncAction(outlet));
    await act(async () => {
      await result.current.run(() => Promise.reject(new ApiError(404, "找不到这份角色卡")));
    });
    expect(outlet).toHaveBeenCalledWith("找不到这份角色卡", "warn");
    expect(result.current.busy).toBe(false);
  });

  it("不给出参：失败静默（返回 false），不炸调用方", async () => {
    const { result } = renderHook(() => useAsyncAction());
    let ok!: boolean;
    await act(async () => {
      ok = await result.current.run(() => Promise.reject(new Error("静默那一档")));
    });
    expect(ok).toBe(false);
  });

  it("verb：失败文案收口成「<动作>失败：<原因>」，调用方不再自己拼前缀", async () => {
    // 2026-12-27 接第一个真实调用方时补的这一格：各页写的都是"保存失败：…"这种**带动词**
    // 的话，而出口从前只拿到原因 —— 调用方只能在 hook 外面再拼一次，hook 省下的行又还回去。
    const outlet = vi.fn();
    const { result } = renderHook(() => useAsyncAction(outlet, "保存"));
    await act(async () => {
      await result.current.run(() => Promise.reject(new ApiError(400, "配置里有个字段不认识")));
    });
    expect(outlet).toHaveBeenCalledWith("保存失败：配置里有个字段不认识", "warn");
  });

  it("verb 可被单次调用覆盖：一个页面上多个动作各有自己的动词", async () => {
    // ToolsPage 的保存/重连/停用共用同一个 busy 旗，但失败文案必须各说各的动作。
    const outlet = vi.fn();
    const { result } = renderHook(() => useAsyncAction(outlet, "保存"));
    await act(async () => {
      await result.current.run(() => Promise.reject(new Error("连不上")), "重连");
    });
    expect(outlet).toHaveBeenCalledWith("重连失败：连不上", "warn");
  });
});
