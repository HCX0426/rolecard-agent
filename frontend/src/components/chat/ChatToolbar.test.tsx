// @vitest-environment jsdom
//
// ChatToolbar 的接线测试（2026-12-27 补：审计量出这个文件全库零测试引用，461 行 / 15 个
// 可见行为一条尺子都没有）。只钉**已经写在注释里、却没东西看着**的那几条判据 ——
// 不为凑覆盖率去断言 className。
//
// 钉的四件事：
//   ① 搜索框门槛：角色 ≤6 个时**不出现**搜索框（"三五个的时候一个框只是多一个要看的控件"）；
//   ② 过滤大小写不敏感，且空结果要说出来（不是渲染一片空白）；
//   ③ 两个菜单互斥 —— 开角色菜单会关模型菜单（共用一把延时关闭定时器，拆开就取消不掉）；
//   ④ 菜单打开时 Esc 能关（键盘用户的第二条退路：菜单本来只靠鼠标移出关闭）。

import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    setModelContext: vi.fn(),
    setModelSampling: vi.fn(),
  },
}));

vi.mock("../../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api")>();
  return { ...actual, api: apiMock };
});

import type { RoleCard } from "../../api";
import ChatToolbar from "./ChatToolbar";

/** 造一张够用的角色卡：只填工具栏真会读的字段（`role_id` / `role_name` / `is_builtin`）。 */
function role(id: string, name: string, builtin = false): RoleCard {
  return { role_id: id, role_name: name, is_builtin: builtin } as RoleCard;
}

function makeProps(over: Partial<React.ComponentProps<typeof ChatToolbar>> = {}) {
  return {
    roles: [role("a", "阿离"), role("b", "白鹭")],
    currentRoleId: "a",
    displayRole: "a",
    unreadByRole: {},
    sessionId: null,
    selectionNonce: 0,
    busy: false,
    uploading: false,
    selectMode: false,
    sessionModel: null,
    onPickRole: vi.fn(),
    onSwitchModel: vi.fn().mockResolvedValue(true),
    onUpload: vi.fn(),
    onToggleSelectMode: vi.fn(),
    onStatus: vi.fn(),
    ...over,
  } satisfies React.ComponentProps<typeof ChatToolbar>;
}

beforeEach(() => {
  vi.clearAllMocks();
  // 工具栏挂载就拉一次模型设置；这里给一份"没有对话模型"的最小形状，
  // 让模型菜单走空态，而不是靠 catch 吞掉一个 reject 蒙混过去。
  apiMock.get.mockResolvedValue({ providers: [], default: "" });
});

describe("角色菜单的搜索框：角色少的时候不该出现", () => {
  it("2 个角色 ⇒ 没有搜索框", async () => {
    render(<ChatToolbar {...makeProps()} />);
    fireEvent.click(screen.getByRole("button", { name: /阿离/ }));
    const menu = await screen.findByTestId("role-menu");
    expect(within(menu).queryByLabelText("搜角色")).toBeNull();
  });

  it("7 个角色（> ROLE_SEARCH_FROM=6）⇒ 有搜索框，占位符报出总数", async () => {
    const roles = Array.from({ length: 7 }, (_, i) => role(`r${i}`, `角色${i}`));
    render(<ChatToolbar {...makeProps({ roles, currentRoleId: "r0", displayRole: "r0" })} />);
    fireEvent.click(screen.getByRole("button", { name: /角色0/ }));
    const menu = await screen.findByTestId("role-menu");
    const box = within(menu).getByLabelText("搜角色") as HTMLInputElement;
    expect(box.placeholder).toBe("搜角色（7 个）");
  });
});

describe("角色过滤", () => {
  const many = [
    role("a", "Alice"),
    role("b", "bob"),
    role("c", "Carol"),
    role("d", "Dave"),
    role("e", "Eve"),
    role("f", "Frank"),
    role("g", "Grace"),
  ];

  function openMenu() {
    render(<ChatToolbar {...makeProps({ roles: many, currentRoleId: "a", displayRole: "a" })} />);
    fireEvent.click(screen.getByRole("button", { name: /Alice/ }));
    return screen.getByTestId("role-menu");
  }

  it("大小写不敏感：输 al 能搜到 Alice", async () => {
    const menu = openMenu();
    fireEvent.change(within(menu).getByLabelText("搜角色"), { target: { value: "al" } });
    // 只剩 Alice 一个 —— 用名字断言，不数按钮（菜单里还有别的按钮）
    expect(within(menu).getByText("Alice")).toBeTruthy();
    expect(within(menu).queryByText("bob")).toBeNull();
  });

  it("搜不到时说出来，而不是留一片空白", async () => {
    const menu = openMenu();
    fireEvent.change(within(menu).getByLabelText("搜角色"), { target: { value: "zzz" } });
    expect(within(menu).getByText(/没有匹配「zzz」的角色/)).toBeTruthy();
  });

  it("重新打开时清掉上次的过滤词（否则看起来像角色变少了）", async () => {
    const menu = openMenu();
    fireEvent.change(within(menu).getByLabelText("搜角色"), { target: { value: "zzz" } });
    // 关掉再开
    fireEvent.click(screen.getByRole("button", { name: /Alice/ }));
    fireEvent.click(screen.getByRole("button", { name: /Alice/ }));
    const reopened = screen.getByTestId("role-menu");
    expect((within(reopened).getByLabelText("搜角色") as HTMLInputElement).value).toBe("");
    expect(within(reopened).getByText("bob")).toBeTruthy();
  });
});

describe("菜单互斥与 Esc", () => {
  it("开角色菜单后按 Esc ⇒ 菜单关掉", async () => {
    render(<ChatToolbar {...makeProps()} />);
    // 角色按钮的名字取的是 `displayRole` 那张卡的名字（默认 props 里是「阿离」）
    const btn = screen.getByRole("button", { name: /阿离/ });
    fireEvent.click(btn);
    expect(screen.queryByTestId("role-menu")).toBeTruthy();
    // Esc 挂在包住按钮的那层 span 上（不是 window）—— 对着按钮按，事件会冒泡上去
    fireEvent.keyDown(btn, { key: "Escape" });
    expect(screen.queryByTestId("role-menu")).toBeNull();
  });

  it("开角色菜单会关掉模型菜单（两个菜单互斥）", async () => {
    render(<ChatToolbar {...makeProps()} />);
    // 模型按钮：aria-haspopup + 文案带模型名或"模型"
    const modelBtn = screen.getByRole("button", { name: /模型|跟随/ });
    fireEvent.click(modelBtn);
    expect(modelBtn.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: /阿离/ }));
    expect(modelBtn.getAttribute("aria-expanded")).toBe("false");
  });
});

describe("角色行：未读角标与内置徽章", () => {
  it("未读 > 0 才画角标，数字就是未读数", async () => {
    // 角色 id 用默认那对（a=阿离 / b=白鹭）：按钮名字跟着 displayRole 走，
    // 这里要让未读落在 a 上，所以直接沿用默认 props 的角色。
    render(
      <ChatToolbar
        {...makeProps({
          unreadByRole: { a: 3, b: 0 },
        })}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /阿离/ }));
    const menu = screen.getByTestId("role-menu");
    expect(within(menu).getByText("3")).toBeTruthy();
    // 0 条不画 —— 一个写着 0 的红点只是噪音
    expect(within(menu).queryByText("0")).toBeNull();
  });

  it("内置角色才有「内置」徽章", async () => {
    render(
      <ChatToolbar
        {...makeProps({
          roles: [role("a", "Alice", true), role("b", "bob", false)],
        })}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Alice/ }));
    const menu = screen.getByTestId("role-menu");
    // 两个角色里只有一个是内置 ⇒ 徽章只出现一次
    expect(within(menu).getAllByText("内置")).toHaveLength(1);
  });
});
