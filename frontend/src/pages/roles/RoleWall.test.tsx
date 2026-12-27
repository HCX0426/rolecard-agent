// @vitest-environment jsdom
//
// RoleWall（角色墙）自己的测试。
//
// 这块有两个容易搞反的判据，页面测试都够不到：
//  1. **三态**（加载 / 失败+重试 / 空）—— 它把三态全权交给 `LoadState`，自己只负责
//     传对 `loading` / `error` / `empty` 三个输入。传反了页面照样"能看"，只有这里能抓。
//  2. **失败优先**：失败时 roles 也常常是空（读失败当然一条都没有），如果 `empty`
//     传成 `roles.length === 0`，界面会在真失败时显示"还没有角色卡：点新建" ——
//     把"后端挂了"说成"你还没建"。`LoadState` 内部已是失败优先，本文件钉的是
//     这条链真的接到了。

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { RoleCard } from "../../api";
import RoleWall from "./RoleWall";

const ROLE = {
  role_id: "r1",
  role_name: "测试角色",
  system_prompt: "一个用来测试的角色",
  temperature: 0.7,
  model_name: "gpt-x",
  tool_whitelist: ["web_search"],
  knowledge_scopes: [],
  is_builtin: false,
  description: "",
  reachout_enabled: false,
} as unknown as RoleCard;

function props(over: Partial<Parameters<typeof RoleWall>[0]> = {}) {
  return {
    roles: [ROLE],
    editing: null,
    loading: false,
    loadErr: "",
    onRetry: () => {},
    onEdit: () => {},
    onTimeline: () => {},
    onExport: () => {},
    onDelete: () => {},
    ...over,
  };
}

const EMPTY_HINT = "还没有角色卡：点右上角「＋ 新建角色」创建一张，或「导入 ST 卡」。";

describe("RoleWall 三态", () => {
  it("加载中：只说正在加载，不出现空态", () => {
    render(<RoleWall {...props({ roles: [], loading: true })} />);
    expect(screen.getByText("正在加载角色卡…")).toBeTruthy();
    expect(screen.queryByText(EMPTY_HINT)).toBeNull();
  });

  it("失败：显示原因与「重试」，点了回 onRetry", () => {
    const onRetry = vi.fn();
    render(<RoleWall {...props({ roles: [], loadErr: "网络断了", onRetry })} />);
    expect(screen.getByText("加载失败：网络断了")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("失败时 roles 也是空 —— 仍然不渲染空态（失败优先）", () => {
    render(<RoleWall {...props({ roles: [], loadErr: "网络断了" })} />);
    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.queryByText(EMPTY_HINT)).toBeNull();
  });

  it("空：一条都没有时说清怎么建第一张", () => {
    render(<RoleWall {...props({ roles: [] })} />);
    expect(screen.getByText(EMPTY_HINT)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("RoleWall 卡片内容", () => {
  it("渲染名字、role_id、模型与白名单条数", () => {
    render(<RoleWall {...props()} />);
    expect(screen.getByText("测试角色")).toBeTruthy();
    expect(screen.getByText("r1")).toBeTruthy();
    expect(screen.getByText("模型：gpt-x")).toBeTruthy();
    expect(screen.getByText("工具：1 项")).toBeTruthy();
    expect(screen.getByText("自定义")).toBeTruthy();
  });

  it("tool_whitelist 缺失/null 说「全部」，空数组说「无」", () => {
    // `== null` 而非 `=== null`：生成类型允许这个键缺失，缺了就掉进 .length 那条 = 崩。
    const missing = { ...ROLE, role_id: "r2", role_name: "缺键", tool_whitelist: undefined };
    const empty = { ...ROLE, role_id: "r3", role_name: "空表", tool_whitelist: [] };
    render(<RoleWall {...props({ roles: [missing, empty] as unknown as RoleCard[] })} />);
    expect(screen.getByText("工具：全部")).toBeTruthy();
    expect(screen.getByText("工具：无")).toBeTruthy();
  });

  it("内置卡带「内置」标签且没有删除按钮", () => {
    const builtin = { ...ROLE, role_id: "general_assistant", is_builtin: true };
    render(<RoleWall {...props({ roles: [builtin] as unknown as RoleCard[] })} />);
    expect(screen.getByText("内置")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "删除" })).toBeNull();
    expect(screen.getByRole("button", { name: "编辑" })).toBeTruthy();
  });

  it("人设为空（或只有空白）时不渲染摘要段，也不留下空白行", () => {
    const blank = { ...ROLE, role_id: "r4", role_name: "空人设", system_prompt: "  \n " };
    const { container } = render(
      <RoleWall {...props({ roles: [blank] as unknown as RoleCard[] })} />,
    );
    expect(screen.queryByText("一个用来测试的角色")).toBeNull();
    expect(container.querySelectorAll("p.line-clamp-2")).toHaveLength(0);
  });

  it("人设里的换行与连续空白压成一行再截断", () => {
    const multi = { ...ROLE, role_id: "r5", system_prompt: "第一行\n\n  第二行" };
    render(<RoleWall {...props({ roles: [multi] as unknown as RoleCard[] })} />);
    expect(screen.getByText("第一行 第二行")).toBeTruthy();
  });

  it("model_name 为空说「跟随默认」（不是渲染成空白）", () => {
    const noModel = { ...ROLE, role_id: "r6", model_name: "" };
    render(<RoleWall {...props({ roles: [noModel] as unknown as RoleCard[] })} />);
    expect(screen.getByText("模型：跟随默认")).toBeTruthy();
  });
});

describe("RoleWall 四个动作回传", () => {
  it("点「编辑」「事件簿」「导出」各回那张角色本身", () => {
    const onEdit = vi.fn();
    const onTimeline = vi.fn();
    const onExport = vi.fn();
    render(<RoleWall {...props({ onEdit, onTimeline, onExport })} />);
    fireEvent.click(screen.getByRole("button", { name: "编辑" }));
    fireEvent.click(screen.getByRole("button", { name: "事件簿" }));
    fireEvent.click(screen.getByRole("button", { name: "导出" }));
    expect(onEdit).toHaveBeenCalledWith(ROLE);
    expect(onTimeline).toHaveBeenCalledWith(ROLE);
    expect(onExport).toHaveBeenCalledWith(ROLE);
  });

  it("点「删除」只回 role_id（二次确认在页面侧）", () => {
    const onDelete = vi.fn();
    render(<RoleWall {...props({ onDelete })} />);
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    expect(onDelete).toHaveBeenCalledWith("r1");
  });
});

describe("RoleWall 编辑态", () => {
  it("editing 非 null 时整面墙隐藏（编辑占满注意力）", () => {
    const { container } = render(<RoleWall {...props({ editing: "r1" })} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).toContain("hidden");
  });

  it("新建态（editing=null）不隐藏", () => {
    const { container } = render(<RoleWall {...props()} />);
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).not.toContain("hidden");
  });
});
