// @vitest-environment jsdom
//
// MemoryList（记忆页的逐条列表）自己的接线测试。
//
// 这个组件是从 `pages/MemoryPage.tsx` 里抽出来的（见组件文件头），抽出时只保住了
// 「页面测试 28 条不变」—— 页面测试顺带走到它，但**边界**（编辑态只开一行、字数上限、
// 在途全锁、空列表）一条都没钉。这里按组件自己的 props 契约钉住，不挂 MemoryPage：
// 它的 state 全留在页面（`editingId` / `editDraft` / `mergePick` / `itemBusy`），
// 组件只收 props 与回调，所以每条断言都是"点了/输入了 → 该回调收到什么"。
//
// 不 mock `api`：本组件不发请求（组件文件头「不管请求」一节）。

import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { MAX_FACT } from "../../lib/memoryLabels";
import type { MemoryItem } from "../../api";
import MemoryList from "./MemoryList";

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

const A = row({ id: 1, text: "叫我阿川", hit_count: 3, source: "chat" });
const B = row({ id: 2, text: "住在杭州", pinned: true, importance: 2 });

/** 收齐 props 的默认值，用例只覆盖自己关心的那几个。 */
function setup(over: Partial<Parameters<typeof MemoryList>[0]> = {}) {
  const props = {
    items: [A, B],
    editingId: null as number | null,
    editDraft: "",
    mergePick: [] as number[],
    itemBusy: false,
    onEditDraftChange: vi.fn(),
    onStartEdit: vi.fn(),
    onCancelEdit: vi.fn(),
    onSaveEdit: vi.fn(),
    onTogglePick: vi.fn(),
    onSetImportance: vi.fn(),
    onTogglePin: vi.fn(),
    onRemove: vi.fn(),
    ...over,
  };
  const view = render(<MemoryList {...props} />);
  return { props, view };
}

describe("MemoryList 编辑态", () => {
  it("只有 editingId 那一行变输入框，其余行仍是文本态", () => {
    const { view } = setup({ editingId: 2, editDraft: "住在杭州" });
    const rows = screen.getAllByRole("listitem");
    // 同一时刻只开一条：editingId=2 是第二行，它整行换成输入框……
    expect(rows[1].querySelector("input[aria-label='改这条记忆']")).not.toBeNull();
    expect(rows[0].querySelector("input[aria-label='改这条记忆']")).toBeNull();
    // ……另一行仍是原文本 + 「改」按钮。
    expect(screen.getAllByLabelText("改这条记忆")).toHaveLength(1);
    expect(rows[0].textContent).toContain("叫我阿川");
    expect(within(rows[0]).getAllByRole("button", { name: "改" })).toHaveLength(1);
    expect(view.container.querySelectorAll("input[aria-label='改这条记忆']")).toHaveLength(1);
  });

  it("编辑框的值就是 editDraft，输入原样回写 onEditDraftChange", () => {
    const { props } = setup({ editingId: 1, editDraft: "叫我阿川" });
    const box = screen.getByLabelText("改这条记忆") as HTMLInputElement;
    expect(box.value).toBe("叫我阿川");
    fireEvent.change(box, { target: { value: "叫我川川" } });
    expect(props.onEditDraftChange).toHaveBeenCalledWith("叫我川川");
  });

  it("回车=保存（回传那一行 item），Esc=取消", () => {
    const { props } = setup({ editingId: 2, editDraft: "住在杭州" });
    const box = screen.getByLabelText("改这条记忆");
    fireEvent.keyDown(box, { key: "Enter" });
    expect(props.onSaveEdit).toHaveBeenCalledWith(B);
    expect(props.onCancelEdit).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Escape" });
    expect(props.onCancelEdit).toHaveBeenCalledTimes(1);
    expect(props.onSaveEdit).toHaveBeenCalledTimes(1);
  });

  it("点「保存」/「取消」各回对应回调", () => {
    const { props } = setup({ editingId: 1, editDraft: "叫我阿川" });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(props.onSaveEdit).toHaveBeenCalledWith(A);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(props.onCancelEdit).toHaveBeenCalledTimes(1);
    expect(props.onSaveEdit).toHaveBeenCalledTimes(1);
  });

  it("草稿为空白（含只有空格）时「保存」禁用 —— 别把一条记忆改成空串", () => {
    setup({ editingId: 1, editDraft: "   " });
    expect((screen.getByRole("button", { name: "保存" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("非编辑行点「改」回 onStartEdit(那一行)", () => {
    const { props } = setup({ editingId: 2, editDraft: "住在杭州" });
    fireEvent.click(screen.getByRole("button", { name: "改" }));
    expect(props.onStartEdit).toHaveBeenCalledWith(A);
  });
});

describe("MemoryList 字数上限（MAX_FACT 边界）", () => {
  it("差 1 字不提示，正好打满才提示「再打会被截断」", () => {
    const { view } = setup({ editingId: 1, editDraft: "字".repeat(MAX_FACT - 1) });
    expect(view.container.textContent).toContain(`${MAX_FACT - 1}/${MAX_FACT}`);
    expect(view.container.textContent).not.toContain("再打会被截断");
  });

  it("正好等于上限：提示出现，且计数器与 maxLength 一致", () => {
    const { view } = setup({ editingId: 1, editDraft: "字".repeat(MAX_FACT) });
    expect(view.container.textContent).toContain(`${MAX_FACT}/${MAX_FACT}`);
    // 超上限后端是**截断**不是报错 —— 这句提示是用户唯一的预警。
    expect(view.container.textContent).toContain("再打会被截断");
    const box = screen.getByLabelText("改这条记忆") as HTMLInputElement;
    expect(box.maxLength).toBe(MAX_FACT);
  });
});

describe("MemoryList 勾选 / 在途锁定 / 空列表", () => {
  it("mergePick 里有的才勾上，点一下回 onTogglePick(那一行的 id)", () => {
    const { props } = setup({ mergePick: [2] });
    const boxes = screen.getAllByLabelText("选择这条记忆用于合并") as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([false, true]);
    fireEvent.click(boxes[0]);
    expect(props.onTogglePick).toHaveBeenCalledWith(1);
  });

  it("itemBusy 时整行锁死：勾选框 / 改 / 钉住 / 删除 / 要紧程度 / 编辑框 / 保存", () => {
    const { view } = setup({ editingId: 1, editDraft: "叫我阿川", itemBusy: true });
    const disabled = (el: HTMLElement) => (el as HTMLButtonElement | HTMLInputElement).disabled;
    const rows = screen.getAllByRole("listitem");
    expect(disabled(within(rows[0]).getByLabelText("选择这条记忆用于合并"))).toBe(true);
    expect(disabled(screen.getByLabelText("改这条记忆"))).toBe(true);
    expect(disabled(screen.getByRole("button", { name: "保存" }))).toBe(true);
    // 第二行（非编辑态）的三个按钮与要紧程度下拉同样锁定。
    expect(disabled(screen.getByLabelText("要紧程度"))).toBe(true);
    expect(disabled(within(rows[1]).getByRole("button", { name: "取消钉住" }))).toBe(true);
    expect(disabled(within(rows[1]).getByRole("button", { name: "删除" }))).toBe(true);
    expect(disabled(within(rows[1]).getByLabelText("要紧程度"))).toBe(true);
    // 例外只有「取消」：它不写库、只撤本地编辑态，锁了反而把人困在编辑行里。
    const clickable = [...view.container.querySelectorAll("button:not([disabled])")].map((b) => b.textContent);
    expect(clickable).toEqual(["取消"]);
  });

  it("空列表：一个 li 都没有，也不凭空长出一条", () => {
    const { view } = setup({ items: [] });
    expect(view.container.querySelector("ul")).not.toBeNull();
    expect(screen.queryAllByRole("listitem")).toHaveLength(0);
    expect(screen.queryAllByLabelText("选择这条记忆用于合并")).toHaveLength(0);
  });
});

describe("MemoryList 逐条操作回写", () => {
  it("要紧程度下拉回写档位数字（0 是真值，不是「没选」）", () => {
    const { props } = setup();
    const tier = screen.getAllByLabelText("要紧程度") as HTMLSelectElement[];
    expect(tier.map((s) => s.value)).toEqual(["1", "2"]);
    fireEvent.change(tier[0], { target: { value: "0" } });
    expect(props.onSetImportance).toHaveBeenCalledWith(A, 0);
  });

  it("钉住按钮的文案跟着 pinned 走，点击回 onTogglePin(那一行)", () => {
    const { props } = setup();
    // A 未钉住 → 「钉住」；B 已钉住 → 「取消钉住」。
    expect(screen.getAllByRole("button", { name: "钉住" })).toHaveLength(1);
    expect(screen.getAllByRole("button", { name: "取消钉住" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "取消钉住" }));
    expect(props.onTogglePin).toHaveBeenCalledWith(B);
  });

  it("删除回 onRemove(那一行)", () => {
    const { props } = setup();
    fireEvent.click(screen.getAllByRole("button", { name: "删除" })[0]);
    expect(props.onRemove).toHaveBeenCalledWith(A);
  });

  it("元信息：类别名常显、钉住的加「已钉住」、来源与命中次数收进悬停", () => {
    const { view } = setup();
    expect(view.container.textContent).toContain("长期记忆");
    expect(view.container.textContent).toContain("· 已钉住");
    expect(view.container.textContent).toContain("要紧");
    const title = view.container.querySelector("[title^='来源：']") as HTMLElement;
    expect(title.title).toBe("来源：对话 · 注入过 3 次");
  });
});
