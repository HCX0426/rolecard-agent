// @vitest-environment jsdom
//
// SessionSidebar 的接线测试（2026-12-27 补：审计量出 338 行、全库零测试引用）。
// 只钉注释里写着、却没东西看着的那几条判据：
//   ① 固定栏列的是**角色**，不是线程 —— 没被找过也照样在；
//   ② 角色删了而线还在 ⇒ 留在栏里（否则那段对话没有任何入口）；
//   ③ `thread_id` 缺失的行在入口就被滤掉（寻址键不给默认值 —— "删的是哪条"不能变玄学）；
//   ④ 批量模式：点整行 = 勾选，不是打开；
//   ⑤ 行内按钮拦 keydown（Enter/Space 不再冒泡触发行操作）；
//   ⑥ 固定栏只有「清空」，没有删除（删线程会把收件箱的跳转目标掏空）。

import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { RoleCard, ThreadRow } from "../../api";
import SessionSidebar from "./SessionSidebar";

function role(id: string, name: string): RoleCard {
  return { role_id: id, role_name: name, is_builtin: false } as RoleCard;
}

function thread(
  id: string | null,
  over: Partial<ThreadRow> = {},
): ThreadRow {
  return {
    thread_id: id,
    title: `标题-${id}`,
    role_id: "a",
    role_name: "阿离",
    is_proactive: false,
    is_blank: false,
    ...over,
  } as ThreadRow;
}

function makeProps(over: Partial<React.ComponentProps<typeof SessionSidebar>> = {}) {
  return {
    roles: [role("a", "阿离")],
    sessions: [],
    unreadByRole: {},
    sessionId: null,
    busy: false,
    sessionsOpen: false,
    onCloseDrawer: vi.fn(),
    tempPick: null as Set<string> | null,
    setTempPick: vi.fn(),
    onNewSession: vi.fn(),
    onOpenLane: vi.fn(),
    onSelectSession: vi.fn(),
    onClearLane: vi.fn(),
    onDeleteOne: vi.fn(),
    onDeleteMany: vi.fn(),
    ...over,
  } satisfies React.ComponentProps<typeof SessionSidebar>;
}

describe("固定栏列的是角色，不是线程", () => {
  it("角色从没被找过也照样在，点一下走 onOpenLane", () => {
    const props = makeProps();
    render(<SessionSidebar {...props} />);
    const row = screen.getByText("阿离").closest('[role="button"]') as HTMLElement;
    expect(row).toBeTruthy();
    // 没有线程时给的是"还没开始"，不是空白 —— 用户要知道点下去会发生什么
    expect(within(row).getByText("还没开始 · 点一下就在这里")).toBeTruthy();
    fireEvent.click(row);
    expect(props.onOpenLane).toHaveBeenCalledWith("a");
  });

  it("有线程时显示标题；固定栏**只有清空、没有删除**", () => {
    render(
      <SessionSidebar
        {...makeProps({
          sessions: [thread("t1", { is_proactive: true, title: "昨晚那场雨" })],
        })}
      />,
    );
    expect(screen.getByText("昨晚那场雨")).toBeTruthy();
    // 清空在：它的 aria-label 点名了角色
    expect(screen.getByRole("button", { name: "清空与阿离的对话" })).toBeTruthy();
    // 删除不在：固定栏刻意不给删除（会把收件箱那些行的跳转目标掏空）
    expect(screen.queryByRole("button", { name: "删除这条对话" })).toBeNull();
  });

  it("未读角标只在该角色有未读时出现", () => {
    const props = makeProps({ unreadByRole: { a: 2 } });
    const { rerender } = render(<SessionSidebar {...props} />);
    const row = screen.getByText("阿离").closest('[role="button"]') as HTMLElement;
    expect(within(row).getByText("2")).toBeTruthy();
    rerender(<SessionSidebar {...props} unreadByRole={{ a: 0 }} />);
    const again = screen.getByText("阿离").closest('[role="button"]') as HTMLElement;
    expect(within(again).queryByText("0")).toBeNull();
  });
});

describe("角色删了而线还在", () => {
  it("孤儿线留在栏里，否则那段对话没有任何入口", () => {
    const props = makeProps({
      roles: [], // 角色已删
      sessions: [
        thread("t9", {
          is_proactive: true,
          title: "旧的那条",
          role_id: "gone",
          role_name: "已走的她",
        }),
      ],
    });
    render(<SessionSidebar {...props} />);
    expect(screen.getByText("旧的那条")).toBeTruthy();
    expect(screen.getByText("已走的她 · 角色已删")).toBeTruthy();
    // 孤儿线**可以**删（它没有固定栏的清空可点）
    expect(screen.getByRole("button", { name: "删除这条对话" })).toBeTruthy();
    fireEvent.click(screen.getByText("旧的那条").closest('[role="button"]') as HTMLElement);
    expect(props.onSelectSession).toHaveBeenCalledWith("t9");
  });
});

describe("寻址键缺失的行在入口就被滤掉", () => {
  it("thread_id 为 null 的行不渲染（不给默认值 —— 删的是哪条不能变玄学）", () => {
    render(
      <SessionSidebar
        {...makeProps({
          roles: [],
          sessions: [
            thread(null, { title: "没有 id 的行" }),
            thread("t2", { title: "有 id 的行" }),
          ],
        })}
      />,
    );
    expect(screen.queryByText("没有 id 的行")).toBeNull();
    expect(screen.getByText("有 id 的行")).toBeTruthy();
  });
});

describe("批量模式", () => {
  const temps = [
    thread("t1", { title: "临时一" }),
    thread("t2", { title: "临时二" }),
  ];

  it("没开批量 ⇒ 点整行是打开这条", () => {
    const props = makeProps({ sessions: temps, tempPick: null });
    render(<SessionSidebar {...props} />);
    fireEvent.click(screen.getByText("临时一").closest('[role="button"]') as HTMLElement);
    expect(props.onSelectSession).toHaveBeenCalledWith("t1");
    expect(props.setTempPick).not.toHaveBeenCalled();
  });

  it("开了批量 ⇒ 点整行是勾选，不是打开", () => {
    const props = makeProps({ sessions: temps, tempPick: new Set<string>() });
    render(<SessionSidebar {...props} />);
    fireEvent.click(screen.getByText("临时一").closest('[role="button"]') as HTMLElement);
    expect(props.setTempPick).toHaveBeenCalledWith(new Set(["t1"]));
    expect(props.onSelectSession).not.toHaveBeenCalled();
  });

  it("已勾选的再点一次就取消勾选", () => {
    const props = makeProps({ sessions: temps, tempPick: new Set(["t1"]) });
    render(<SessionSidebar {...props} />);
    fireEvent.click(screen.getByText("临时一").closest('[role="button"]') as HTMLElement);
    expect(props.setTempPick).toHaveBeenCalledWith(new Set());
  });

  it("「删除 N」在没勾选时禁用，勾了之后才可点", () => {
    const { rerender } = render(
      <SessionSidebar {...makeProps({ sessions: temps, tempPick: new Set<string>() })} />,
    );
    expect((screen.getByRole("button", { name: "删除 0" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    rerender(
      <SessionSidebar {...makeProps({ sessions: temps, tempPick: new Set(["t1"]) })} />,
    );
    const btn = screen.getByRole("button", { name: "删除 1" }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
  });

  it("全选把这一组的 id 全塞进去", () => {
    const props = makeProps({ sessions: temps, tempPick: new Set<string>() });
    render(<SessionSidebar {...props} />);
    fireEvent.click(screen.getByRole("button", { name: "全选" }));
    expect(props.setTempPick).toHaveBeenCalledWith(new Set(["t1", "t2"]));
  });
});

describe("行内按钮不触发外层行", () => {
  it("Enter 在行内 ✕ 上不冒泡（同一次按键不能既删又打开）", () => {
    const props = makeProps({
      roles: [],
      sessions: [thread("t1", { title: "要删的" })],
    });
    render(<SessionSidebar {...props} />);
    const del = screen.getByRole("button", { name: "删除这条对话" });
    // 按键在按钮上：事件被 stopPropagation 拦下，外层的 rowActivate 不会跑
    fireEvent.keyDown(del, { key: "Enter" });
    expect(props.onSelectSession).not.toHaveBeenCalled();
  });
});

describe("生成中", () => {
  it("busy ⇒ 新话题按钮禁用并给出理由", () => {
    render(<SessionSidebar {...makeProps({ busy: true })} />);
    const btn = screen.getByRole("button", { name: /开一个临时话题/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    // disabledHint 是可见的说明，不是只有 title
    expect(document.body.textContent).toMatch(/这一轮还在跑|先按「停止」/);
  });
});
