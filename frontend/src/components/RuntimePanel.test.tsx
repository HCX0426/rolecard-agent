// @vitest-environment jsdom
//
// RuntimePanel（设置→运行环境）的接线测试：只读指针、首载失败重试、字段搜索与分组折叠。

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), put: vi.fn() },
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

import { RuntimePanel } from "./RuntimePanel";

const PAYLOAD = {
  note: "改了就热生效",
  groups: [
    {
      key: "reachout",
      label: "主动开口",
      items: [
        {
          key: "REACHOUT_ENABLED",
          field: "reachout_enabled",
          label: "全局总闸",
          value: "1",
          default: "1",
          changed: false,
          overridden: false,
          override_value: null,
          kind: "bool",
          choices: null,
        },
        {
          key: "REACHOUT_MERGE_DAYS",
          field: "reachout_merge_days",
          label: "收件箱合并窗口（天）",
          value: "3",
          default: "1",
          changed: true,
          overridden: true,
          override_value: "3",
          kind: "int",
          choices: ["1", "3"],
        },
      ],
    },
    {
      key: "net",
      label: "联网",
      items: [
        {
          key: "FASTSH_WEB_TIMEOUT",
          field: "fastsh_web_timeout",
          label: "网页抓取超时",
          value: "30",
          default: "30",
          changed: false,
          overridden: false,
          override_value: null,
          kind: "int",
          choices: null,
        },
      ],
    },
  ],
};

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/settings/runtime") return PAYLOAD;
    if (url === "/api/reachouts") return { quiet: [] };
    return {};
  });
});

describe("RuntimePanel", () => {
  it("主动开口两个只读项指向角色卡页的主动开口卡（不再是记忆页）", async () => {
    render(<RuntimePanel />);
    const hints = await screen.findAllByText("在「角色卡」页的主动开口卡修改");
    expect(hints).toHaveLength(2);
    expect(screen.queryByText("在「记忆」页签修改")).toBeNull();
  });

  it("首载失败给原因与重试，重试成功后渲染", async () => {
    let fail = true;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/settings/runtime") {
        if (fail) {
          fail = false;
          throw new Error("读运行环境炸了");
        }
        return PAYLOAD;
      }
      if (url === "/api/reachouts") return { quiet: [] };
      return {};
    });
    render(<RuntimePanel />);
    expect(await screen.findByText(/加载失败：.*读运行环境炸了/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("全局总闸")).toBeTruthy();
  });

  it("字段搜索按 label/key/说明过滤，分组可折叠展开", async () => {
    render(<RuntimePanel />);
    await screen.findByText("全局总闸");
    expect(screen.getByText("网页抓取超时")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("搜索运行环境字段"), {
      target: { value: "TIMEOUT" },
    });
    await waitFor(() => expect(screen.queryByText("全局总闸")).toBeNull());
    expect(screen.getByText("网页抓取超时")).toBeTruthy();
    expect(screen.getByText(/匹配 1 项/)).toBeTruthy();

    fireEvent.change(screen.getByLabelText("搜索运行环境字段"), { target: { value: "" } });
    const groupBtn = screen.getByRole("button", { name: /主动开口/ });
    expect(groupBtn.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(groupBtn);
    expect(groupBtn.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("全局总闸")).toBeNull();
    fireEvent.click(groupBtn);
    expect(await screen.findByText("全局总闸")).toBeTruthy();
  });

  it("改了未保存时 beforeunload 被拦截；保存后解除", async () => {
    apiMock.put.mockImplementation(
      async (_url: string, body: { values: Record<string, string | null> }) => ({
        ...PAYLOAD,
        groups: PAYLOAD.groups.map((g) => ({
          ...g,
          items: g.items.map((it) =>
            it.key in body.values
              ? { ...it, override_value: body.values[it.key], changed: true, overridden: true }
              : it,
          ),
        })),
      }),
    );
    render(<RuntimePanel />);
    const input = await screen.findByPlaceholderText(/未覆盖（当前 30）/);
    fireEvent.change(input, { target: { value: "45" } });
    const blocked = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(blocked);
    expect(blocked.defaultPrevented).toBe(true);

    fireEvent.click(screen.getByRole("button", { name: /保存（1 项修改）/ }));
    await waitFor(() => expect(apiMock.put).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByRole("button", { name: "保存" })).toBeTruthy());
    const after = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(after);
    expect(after.defaultPrevented).toBe(false);
  });
});
