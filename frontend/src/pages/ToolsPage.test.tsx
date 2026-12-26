// @vitest-environment jsdom
//
// 工具页接线测试（2026-12-26 界面优化批）：渠道的加载/失败/空态与按区块懒挂载。

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    del: vi.fn(),
  },
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

import ToolsPage from "./ToolsPage";

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/channels") return { channels: [] };
    if (url === "/api/settings/runtime") return { groups: [] };
    if (url === "/api/tools/catalog") return { kernel: [], domains: {} };
    if (url === "/api/domains") return [];
    if (url === "/api/mcp/servers") return { servers: [], effective_count: 0 };
    return {};
  });
});

describe("工具页（2026-12-26 优化批）", () => {
  it("渠道加载中显示加载态、不闪空态；加载成功后空列表才显示空态", async () => {
    let resolveChannels!: (value: unknown) => void;
    apiMock.get.mockImplementation((url: string) => {
      if (url === "/api/channels")
        return new Promise((res) => {
          resolveChannels = res;
        });
      if (url === "/api/settings/runtime") return Promise.resolve({ groups: [] });
      if (url === "/api/tools/catalog") return Promise.resolve({ kernel: [], domains: {} });
      if (url === "/api/domains") return Promise.resolve([]);
      return Promise.resolve({});
    });
    render(<ToolsPage />);
    expect(await screen.findByText("正在加载渠道…")).toBeTruthy();
    expect(screen.queryByText(/还没有配置任何渠道/)).toBeNull();
    await act(async () => resolveChannels({ channels: [] }));
    expect(await screen.findByText(/还没有配置任何渠道/)).toBeTruthy();
  });

  it("渠道加载失败给错误+重试、不显示空态；重试成功后显示渠道与可读状态", async () => {
    let fail = true;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/channels") {
        if (fail) {
          fail = false;
          throw new Error("boom");
        }
        return {
          channels: [
            {
              id: "qq",
              label: "QQ 官方机器人",
              enabled: true,
              running: false,
              blocked_reason: "未配置 AppID",
              role_id: "",
              inflight_turns: 0,
              messages_sent: 0,
            },
          ],
        };
      }
      if (url === "/api/settings/runtime")
        return {
          groups: [
            {
              items: [
                { field: "qq_app_id", value: "app-1" },
                { field: "qq_channel_role_id", value: "r1" },
              ],
            },
          ],
        };
      if (url === "/api/tools/catalog") return { kernel: [], domains: {} };
      if (url === "/api/domains") return [];
      return {};
    });
    render(<ToolsPage />);
    expect(await screen.findByText(/加载失败：/)).toBeTruthy();
    expect(screen.queryByText(/还没有配置任何渠道/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("QQ 官方机器人")).toBeTruthy();
    expect(screen.getByRole("img", { name: "未配置 AppID" })).toBeTruthy();
    expect((screen.getByLabelText("QQ 机器人 AppID") as HTMLInputElement).value).toBe("app-1");
  });

  it("区块首次激活才挂载：未点开 MCP 前不请求 /api/mcp/servers", async () => {
    render(<ToolsPage />);
    expect(await screen.findByText(/还没有配置任何渠道/)).toBeTruthy();
    expect(apiMock.get).not.toHaveBeenCalledWith("/api/mcp/servers");
    fireEvent.click(screen.getByRole("button", { name: "MCP 服务器" }));
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledWith("/api/mcp/servers"));
    expect(await screen.findByText(/还没有接入任何 MCP server/)).toBeTruthy();
  });
});
