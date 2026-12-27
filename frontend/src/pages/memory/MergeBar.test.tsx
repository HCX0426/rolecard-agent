// @vitest-environment jsdom
//
// MergeBar（记忆页的「合并工具条」）自己的接线测试。
//
// 它从 `pages/MemoryPage.tsx` 抽出时只被页面测试顺带跑到 —— 覆盖率看着满，但那是
// 「页面测试正好走到这条路」的运气，不是这里钉住的判据。这里按 props 契约补的是**边界**：
// 只选一条（不该出现草稿框与合并按钮）、选满两条、钉住顺序会掉档时的提示、在途锁定、
// 清空回交。组件不发请求、不持 state（`picked` / `draft` / `busy` 全由页面传入）。

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MAX_FACT } from "../../lib/memoryLabels";
import type { MemoryItem } from "../../api";
import MergeBar from "./MergeBar";

/** 一条记忆（`MemoryRowView` 13 键恒有）。 */
function row(over: Partial<MemoryItem> & { id: number; text: string }): MemoryItem {
  return {
    category: "longterm",
    created_at: "2026-12-01T00:00:00Z",
    hit_count: 0,
    importance: 1,
    invalidated_at: null,
    last_hit_at: null,
    pinned: false,
    role_id: "r1",
    source: "manual",
    superseded_by: null,
    uid: `uid-${over.id}`,
    user_id: "u1",
    ...over,
  };
}

const A = row({ id: 1, text: "叫我阿川" });
const B = row({ id: 2, text: "住在杭州" });
const B_PINNED = row({ id: 2, text: "住在杭州", pinned: true });

function setup(over: Partial<Parameters<typeof MergeBar>[0]> = {}) {
  const props = {
    picked: [A, B],
    draft: "叫我阿川；住在杭州",
    busy: false,
    onDraftChange: vi.fn(),
    onClear: vi.fn(),
    onMerge: vi.fn(),
    ...over,
  };
  const view = render(<MergeBar {...props} />);
  return { props, view };
}

describe("MergeBar 选几条", () => {
  it("一条都没选：整条工具条不渲染", () => {
    const { view } = setup({ picked: [] });
    expect(view.container.innerHTML).toBe("");
  });

  it("只选一条：说「再选一条就能合并」，且不出草稿框与合并按钮", () => {
    const { view } = setup({ picked: [A] });
    expect(view.container.textContent).toContain("已选 1 条");
    expect(view.container.textContent).toContain("再选一条就能合并");
    expect(screen.queryByLabelText("合并后的句子")).toBeNull();
    expect(screen.queryByRole("button", { name: /合并（留 1 条）/ })).toBeNull();
    // 取消选择仍然在 —— 选错了要先能退回来。
    expect(screen.getByRole("button", { name: "取消选择" })).toBeTruthy();
  });

  it("选满两条：预填的草稿上框、提示语不再出现、合并按钮可点", () => {
    const { view } = setup();
    expect(view.container.textContent).toContain("已选 2 条");
    expect(view.container.textContent).not.toContain("再选一条就能合并");
    const box = screen.getByLabelText("合并后的句子") as HTMLTextAreaElement;
    expect(box.value).toBe("叫我阿川；住在杭州");
    expect((screen.getByRole("button", { name: /合并（留 1 条）/ }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("MergeBar 草稿 / 在途 / 清空", () => {
  it("草稿输入原样回写 onDraftChange，字数上限与计数器同 MAX_FACT", () => {
    const { props, view } = setup({ draft: "叫我阿川；住在杭州" });
    const box = screen.getByLabelText("合并后的句子") as HTMLTextAreaElement;
    expect(box.maxLength).toBe(MAX_FACT);
    expect(view.container.textContent).toContain(`9/${MAX_FACT}`);
    fireEvent.change(box, { target: { value: "阿川住在杭州" } });
    expect(props.onDraftChange).toHaveBeenCalledWith("阿川住在杭州");
  });

  it("草稿为空也能合并（空 = 交给后端拼默认句），按钮不因此禁用", () => {
    const { props } = setup({ draft: "" });
    const btn = screen.getByRole("button", { name: /合并（留 1 条）/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    expect(props.onMerge).toHaveBeenCalledTimes(1);
  });

  it("busy（逐条操作在途）时合并按钮禁用，点了也不触发 onMerge", () => {
    const { props } = setup({ busy: true });
    const btn = screen.getByRole("button", { name: /合并（留 1 条）/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    fireEvent.click(btn);
    expect(props.onMerge).not.toHaveBeenCalled();
    // 清空不跟着锁：选错了随时能退。
    fireEvent.click(screen.getByRole("button", { name: "取消选择" }));
    expect(props.onClear).toHaveBeenCalledTimes(1);
  });

  it("「取消选择」回交 onClear", () => {
    const { props } = setup();
    fireEvent.click(screen.getByRole("button", { name: "取消选择" }));
    expect(props.onClear).toHaveBeenCalledTimes(1);
    expect(props.onMerge).not.toHaveBeenCalled();
  });
});

describe("MergeBar 钉住状态会掉档的提示", () => {
  it("先勾的没钉住、后勾的钉住了：给出「钉住状态不跟着搬」的提醒", () => {
    const { view } = setup({ picked: [A, B_PINNED] });
    expect(view.container.textContent).toContain("钉住状态不跟着搬");
  });

  it("先勾的那条已钉住（或两条都没钉）：不弹这条提醒", () => {
    const pinnedFirst = setup({ picked: [row({ id: 1, text: "叫我阿川", pinned: true }), B] });
    expect(pinnedFirst.view.container.textContent).not.toContain("钉住状态不跟着搬");
    pinnedFirst.view.unmount();
    const none = setup();
    expect(none.view.container.textContent).not.toContain("钉住状态不跟着搬");
  });
});
