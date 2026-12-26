// @vitest-environment jsdom
//
// 只钉**一条不变式**：编辑某一行时，其余行不许跟着重渲。
//
// 为什么单开一个文件而不是塞进 `ChatPage.test.tsx`：这里要在模块级 `vi.mock` 掉
// `TurnRow`，给每一行挂一个渲染计数器。那个替身会把"聊天区长什么样"整个换掉，
// 而 `ChatPage.test.tsx` 里的大量用例正是靠真实 TurnRow 的文本/按钮做断言 ——
// 同一个文件里换不掉替身（`vi.mock` 是提升的、按文件生效）。分开两个文件，两边都不将就。

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatEvent } from "../api";
import { ToastProvider } from "../components/Toast";

// `vi.mock` 的工厂会被**提升到文件顶部**，它引用的变量必须同样被提升 —— 用
// `vi.hoisted` 而不是普通 `const`，否则报 "Cannot access before initialization"。
const { apiMock, streamChatMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    setModelSampling: vi.fn(),
    del: vi.fn(),
    markAllReachoutsRead: vi.fn(),
    markRoleReachoutsRead: vi.fn(),
    extractRecord: vi.fn(),
    distillSession: vi.fn(),
  },
  streamChatMock: vi.fn(),
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock, streamChat: streamChatMock };
});

// 替身必须保留 memo：这条不变式的载体就是"父级重渲 + props 身份不变 ⇒ 子组件不渲染"。
// 写成普通函数会每键都重渲，测试就变成在测替身而不是产品代码。
vi.mock("../components/chat/TurnRow", async () => {
  const { memo, createElement } = await import("react");
  const { renderCounts: counts } = await import("./turnRowRenderCounts");
  const TurnRow = memo(function TurnRow({
    turn,
    editingThis,
    editingText,
    onStartEdit,
    onEditChange,
  }: {
    turn: { user?: { id?: string; content: string } | null };
    editingThis: boolean;
    editingText: string;
    onStartEdit: (id: string, text: string) => void;
    onEditChange: (text: string) => void;
  }) {
    const mid = turn.user?.id ?? "";
    counts.set(mid, (counts.get(mid) ?? 0) + 1);
    return createElement(
      "div",
      { "data-testid": `row-${mid}` },
      createElement("span", null, turn.user?.content),
      editingThis
        ? createElement("textarea", {
            "aria-label": `编辑 ${mid}`,
            value: editingText,
            onChange: (e: { target: { value: string } }) => onEditChange(e.target.value),
          })
        : createElement(
            "button",
            { "aria-label": "编辑并重答", onClick: () => onStartEdit(mid, turn.user!.content) },
            "编辑并重答",
          ),
    );
  });
  return { default: TurnRow };
});

import { renderCounts } from "./turnRowRenderCounts";

import ChatPage from "./ChatPage";

const replay = [
  { id: "m1", role: "user", content: "第一问", ts: "2026-10-31T10:00:00Z" },
  { id: "m2", role: "assistant", content: "第一答", ts: "2026-10-31T10:00:01Z" },
  { id: "m3", role: "user", content: "第二问", ts: "2026-10-31T10:00:02Z" },
  { id: "m4", role: "assistant", content: "第二答", ts: "2026-10-31T10:00:03Z" },
];

beforeEach(() => {
  vi.clearAllMocks();
  renderCounts.clear();
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/sessions") return [];
    if (url === "/api/roles") return [];
    if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
    if (url === "/api/settings/model-providers") return { providers: [] };
    if (url.includes("/messages"))
      return { messages: replay, total: replay.length, limit: 500, truncated: false };
    if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
    if (url.startsWith("/api/session/")) return { model_name: null };
    return {};
  });
  apiMock.markAllReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
  apiMock.markRoleReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
  apiMock.post.mockImplementation(async (url: string) =>
    url === "/api/session" ? { thread_id: "s_test" } : {},
  );
  streamChatMock.mockImplementation(
    async (_tid: string, _msg: string, onEvent: (e: ChatEvent) => void) => {
      onEvent({ type: "end" });
    },
  );
});

describe("TurnRow memo：编辑态不许击穿其他行", () => {
  it("编辑第 1 行的文本时，第 2 行不重渲", async () => {
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    fireEvent.change(screen.getByPlaceholderText(/输入消息/), { target: { value: "第一问" } });
    fireEvent.click(screen.getByRole("button", { name: "发送" }));

    // 回放后两轮都在屏上（行计数就位）
    await waitFor(() => expect(screen.getByTestId("row-m3")).toBeTruthy());
    const secondBefore = renderCounts.get("m3") ?? 0;
    expect(secondBefore).toBeGreaterThan(0);

    // 进编辑态：点第 1 行的铅笔，然后在编辑框里连敲 5 个字
    fireEvent.click(screen.getAllByLabelText("编辑并重答")[0]);
    const box = (await screen.findByDisplayValue("第一问")) as HTMLTextAreaElement;
    for (const text of ["第一问a", "第一问ab", "第一问abc", "第一问abcd", "第一问abcde"]) {
      fireEvent.change(box, { target: { value: text } });
    }
    expect((screen.getByDisplayValue("第一问abcde") as HTMLTextAreaElement).value).toBe(
      "第一问abcde",
    );

    // 核心断言：正在编辑的那一行重渲了，另一行一次都没重渲。
    // （从前把同一个 `editing` 对象发给所有行 ⇒ 每敲一个键这里就 +5，消息硬顶 500 条时
    //   等于每键重渲 500 行 —— 这条测试就是那个缺陷的回归闸。）
    expect(renderCounts.get("m3")).toBe(secondBefore);
  });
});
