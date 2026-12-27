// @vitest-environment jsdom
//
// ToolGroup（一组工具复选框）自己的测试。
//
// 为什么要有它：拆包前这些行住在 RolesPage 的 1016 行里，页面测试只渲染"默认的 all 模式"，
// 从没勾过一次复选框 —— 实测分支覆盖 0/6。勾选与回传名字是这块的**全部职责**，
// 分支全空就等于这块没有尺子。

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { ToolEntry } from "../../api";
import ToolGroup from "./ToolGroup";

const ENTRIES: ToolEntry[] = [
  { name: "web_search", description: "联网检索" },
  { name: "file_read", description: "读文件" },
];

describe("ToolGroup 渲染条目", () => {
  it("渲染分组标题、每个工具名与一句话说明", () => {
    render(<ToolGroup label="内核工具" entries={ENTRIES} selected={[]} onToggle={() => {}} />);
    expect(screen.getByText("内核工具")).toBeTruthy();
    expect(screen.getByText("web_search")).toBeTruthy();
    expect(screen.getByText("联网检索")).toBeTruthy();
    expect(screen.getByText("file_read")).toBeTruthy();
    expect(screen.getByText("读文件")).toBeTruthy();
  });

  it("勾选态只跟着 selected 走：包含的勾上，不包含的没勾", () => {
    render(
      <ToolGroup label="内核工具" entries={ENTRIES} selected={["file_read"]} onToggle={() => {}} />,
    );
    const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes).toHaveLength(2);
    expect(boxes[0].checked).toBe(false);
    expect(boxes[1].checked).toBe(true);
  });
});

describe("ToolGroup 点一下只回一个名字", () => {
  it("点未勾的条目回它的名字（调用方负责改 selected）", () => {
    const onToggle = vi.fn();
    render(<ToolGroup label="内核工具" entries={ENTRIES} selected={[]} onToggle={onToggle} />);
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    expect(onToggle).toHaveBeenCalledWith("web_search");
  });

  it("点已勾的条目同样回名字（取消勾选也走同一个回调）", () => {
    const onToggle = vi.fn();
    render(
      <ToolGroup
        label="内核工具"
        entries={ENTRIES}
        selected={["web_search"]}
        onToggle={onToggle}
      />,
    );
    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    expect(onToggle).toHaveBeenCalledWith("web_search");
  });
});

describe("ToolGroup 可空字段的边界", () => {
  it("description 为 null 时 title 是空串，不是字符串 \"null\"", () => {
    // 契约上 description 恒有，但生成类型里它可能缺省；`?? "null"` 这种写法会把
    // 悬浮提示变成四个字母，看着像后端坏了一半。
    const entries = [{ name: "no_desc", description: null } as unknown as ToolEntry];
    render(<ToolGroup label="内核工具" entries={entries} selected={[]} onToggle={() => {}} />);
    const row = screen.getByText("no_desc").closest("label") as HTMLLabelElement;
    expect(row.getAttribute("title")).toBe("");
    expect(screen.queryByTitle("null")).toBeNull();
  });

  it("name 为 null 时既不崩、也不把 \"null\" 当名字回传", () => {
    const onToggle = vi.fn();
    const entries = [{ name: null, description: "没名字的条目" } as unknown as ToolEntry];
    render(<ToolGroup label="内核工具" entries={entries} selected={[]} onToggle={onToggle} />);
    expect(screen.getByText("没名字的条目")).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox"));
    expect(onToggle).toHaveBeenCalledWith("");
  });
});
