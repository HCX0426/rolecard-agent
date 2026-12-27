// @vitest-environment jsdom
//
// SampleCardMenu（「示例卡 ▾」下拉）自己的测试。
//
// 这块的唯一对外契约是两条：**开/关归 `onOpenChange`**、**点了哪张归 `onPick`**。
// 菜单本身不关（导入成功后由 RolesPage 把 `open` 设回 false）—— 所以这里不测"点了
// 菜单项之后自己收起来"，那条是父组件的事，在这里测会把没实现的行为当成事实钉死。
//
// 关闭方式以实现为准：没有 Esc / 点外监听，只有菜单底部那颗「关闭示例列表」。
// 本文件把"没有 Esc"也钉住 —— 哪天有人补了监听，这条会红，提醒他同步改说明。

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import SampleCardMenu from "./SampleCardMenu";

describe("SampleCardMenu 开合", () => {
  it("open=false 时不渲染菜单，按钮 aria-expanded=false", () => {
    render(
      <SampleCardMenu open={false} onOpenChange={() => {}} importing={false} onPick={() => {}} />,
    );
    const trigger = screen.getByRole("button", { name: "示例卡 ▾" });
    expect(trigger.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("随包样例，一键导入。")).toBeNull();
  });

  it("点按钮回 onOpenChange(true) 打开；菜单打开时 aria-expanded=true", () => {
    const onOpenChange = vi.fn();
    const { rerender } = render(
      <SampleCardMenu
        open={false}
        onOpenChange={onOpenChange}
        importing={false}
        onPick={() => {}}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "示例卡 ▾" }));
    expect(onOpenChange).toHaveBeenCalledWith(true);
    rerender(
      <SampleCardMenu open onOpenChange={onOpenChange} importing={false} onPick={() => {}} />,
    );
    expect(screen.getByRole("button", { name: "示例卡 ▾" }).getAttribute("aria-expanded")).toBe(
      "true",
    );
    expect(screen.getByText("随包样例，一键导入。")).toBeTruthy();
  });

  it("已打开时再点按钮回 onOpenChange(false)", () => {
    const onOpenChange = vi.fn();
    render(
      <SampleCardMenu open onOpenChange={onOpenChange} importing={false} onPick={() => {}} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "示例卡 ▾" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});

describe("SampleCardMenu 选一张", () => {
  it("三张样例都列出来，点某一张只回它的文件名", () => {
    const onPick = vi.fn();
    render(<SampleCardMenu open onOpenChange={() => {}} importing={false} onPick={onPick} />);
    fireEvent.click(screen.getByRole("button", { name: /CodeReviewer（V1 平铺老格式）/ }));
    expect(onPick).toHaveBeenCalledTimes(1);
    expect(onPick).toHaveBeenCalledWith("code-reviewer.v1.json");
  });

  it("PNG 内嵌那张回的是 .png 文件名（不是 .json）", () => {
    const onPick = vi.fn();
    render(<SampleCardMenu open onOpenChange={() => {}} importing={false} onPick={onPick} />);
    fireEvent.click(screen.getByRole("button", { name: /同一张的 PNG 内嵌卡/ }));
    expect(onPick).toHaveBeenCalledWith("travel-planner.v2.png");
  });
});

describe("SampleCardMenu 关闭", () => {
  it("点「关闭示例列表」回 onOpenChange(false)", () => {
    const onOpenChange = vi.fn();
    render(
      <SampleCardMenu open onOpenChange={onOpenChange} importing={false} onPick={() => {}} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "关闭示例列表" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("没有 Esc 监听：按 Esc 不关闭（关闭只有按钮这一条路）", () => {
    const onOpenChange = vi.fn();
    render(
      <SampleCardMenu open onOpenChange={onOpenChange} importing={false} onPick={() => {}} />,
    );
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});

describe("SampleCardMenu 导入在途", () => {
  it("importing 时按钮与菜单项都禁用，点了也不回任何回调", () => {
    const onOpenChange = vi.fn();
    const onPick = vi.fn();
    render(<SampleCardMenu open onOpenChange={onOpenChange} importing onPick={onPick} />);
    const trigger = screen.getByRole("button", { name: "示例卡 ▾" }) as HTMLButtonElement;
    expect(trigger.disabled).toBe(true);
    fireEvent.click(trigger);
    const item = screen.getByRole("button", {
      name: /凛 · 旅行规划师（V2，含世界书与交替开场白）/,
    }) as HTMLButtonElement;
    expect(item.disabled).toBe(true);
    fireEvent.click(item);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(onPick).not.toHaveBeenCalled();
  });
});
