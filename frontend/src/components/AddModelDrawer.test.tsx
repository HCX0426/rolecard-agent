// @vitest-environment jsdom
//
// 添加抽屉里「magpie 档」三样东西的接线（P3-9，官方 integrating.md §1）：
//   1. 网关目录的副标题（显示名 · 上下文窗口 · 最大输出）**只做展示**，选中的值仍是 id；
//   2. `/api/hello` 说"我不是 magpie"时，抽屉要说出来 —— 但不拦着用户手填模型名；
//   3. 目录给了 `api_key_hint` 就预填 key（本机网关只认名字不校验），用户改过就不再覆盖。
// 非 magpie 档的响应里没有 catalog / online，下拉与提示必须与从前逐字一致（第三条）。

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), del: vi.fn() },
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

import { AddModelDrawer } from "./AddModelDrawer";

const PROVIDERS = [
  {
    id: "magpie",
    label: "magpie 网关",
    needs_key: true,
    api_key_hint: "magpie-rolecard",
    base_url_hint: "",
    default_base_url: "http://127.0.0.1:3425/v1",
    style: "openai",
  },
  {
    id: "siliconflow",
    label: "硅基流动",
    needs_key: true,
    api_key_hint: null,
    base_url_hint: "",
    default_base_url: "https://api.siliconflow.cn/v1",
    style: "openai",
  },
];

beforeEach(() => {
  vi.clearAllMocks();
});

function renderDrawer() {
  render(
    <AddModelDrawer
      open
      onClose={() => {}}
      groups={[]}
      catalog={PROVIDERS}
      onAdded={() => {}}
    />,
  );
}

async function pickProvider(id: string) {
  const select = screen.getByRole("combobox");
  fireEvent.change(select, { target: { value: `__new__${id}` } });
}

describe("magpie 档：目录副标题与探活提示", () => {
  it("网关多给的显示名与窗口做副标题，选中值仍是 id", async () => {
    apiMock.post.mockResolvedValue({
      models: ["gpt-5"],
      reachable: true,
      detail: "",
      catalog: [
        {
          id: "gpt-5",
          display_name: "GPT-5",
          context_window: 400000,
          max_output_tokens: 32000,
        },
      ],
      online: true,
    });
    renderDrawer();
    await pickProvider("magpie");
    fireEvent.click(screen.getByText("拉取模型列表"));

    expect(await screen.findByText("GPT-5 · 400K 上下文 · 最多 32K 输出")).toBeTruthy();
    // 主行还是 id（请求里发的也是它）
    const option = screen.getByText("gpt-5").closest("button")!;
    fireEvent.click(option);
    expect((screen.getByPlaceholderText(/qwen3-vl:8b/) as HTMLInputElement).value).toBe("gpt-5");
  });

  it("/api/hello 没答 magpie 时说出来，且不拦着手填", async () => {
    apiMock.post.mockResolvedValue({
      models: ["gpt-5"],
      reachable: true,
      detail: "magpie 网关未运行（/api/hello 没答 magpie）",
      catalog: [{ id: "gpt-5" }],
      online: false,
    });
    renderDrawer();
    await pickProvider("magpie");
    fireEvent.click(screen.getByText("拉取模型列表"));

    expect(
      await screen.findByText(/magpie 网关未运行.*可以照旧手填模型名/),
    ).toBeTruthy();
    expect(screen.getByText("gpt-5")).toBeTruthy();
  });

  it("目录给的 key 预填进输入框，且改过之后换供应商不再覆盖", async () => {
    renderDrawer();
    await pickProvider("magpie");
    const keyInput = () => screen.getByPlaceholderText(/api_key/) as HTMLInputElement;
    expect(keyInput().value).toBe("magpie-rolecard");

    // 用户自己改了：此后换到别的档再换回来，输入框归空而不是被 hint 顶掉。
    fireEvent.change(keyInput(), { target: { value: "my-own-key" } });
    expect(keyInput().value).toBe("my-own-key");
    await pickProvider("siliconflow");
    await pickProvider("magpie");
    expect(keyInput().value).toBe("");
  });

  it("没给 hint 的供应商：输入框保持空（不编一把假 key）", async () => {
    renderDrawer();
    await pickProvider("siliconflow");
    const keyInput = screen.getByPlaceholderText(/api_key/) as HTMLInputElement;
    expect(keyInput.value).toBe("");
  });

  it("别的供应商没有 catalog：下拉只有 id，不渲染空副标题", async () => {
    apiMock.post.mockResolvedValue({
      models: ["deepseek-ai/DeepSeek-V4-Flash"],
      reachable: true,
      detail: "",
    });
    renderDrawer();
    await pickProvider("siliconflow");
    fireEvent.click(screen.getByText("拉取模型列表"));

    const id = await screen.findByText("deepseek-ai/DeepSeek-V4-Flash");
    await waitFor(() => expect(id.closest("button")?.querySelectorAll("span").length).toBe(1));
    expect(screen.queryByText(/上下文/)).toBeNull();
  });
});

function DrawerHarness({ onAdded }: { onAdded: (name: string) => void }) {
  const [open, setOpen] = useState(true);
  return (
    <>
      <button type="button" onClick={() => setOpen(true)}>
        重开
      </button>
      <AddModelDrawer
        open={open}
        onClose={() => setOpen(false)}
        groups={[]}
        catalog={PROVIDERS}
        onAdded={onAdded}
      />
    </>
  );
}

function mockAddFlow() {
  apiMock.post.mockImplementation(async (url: string, body?: Record<string, unknown>) => {
    if (url === "/api/settings/models/probe") {
      const capability = Boolean(body && ("test_tools" in body || "test_vision" in body));
      return {
        reachable: true,
        detail: "",
        model_listed: true,
        tools: capability ? true : null,
        vision: null,
        vision_source: "not-tested",
        calls_used: 1,
        models: [],
      };
    }
    if (url === "/api/settings/models") return { added: { name: "magpie-gpt-5" } };
    return {};
  });
}

describe("加入后的状态复位与部分成功", () => {
  it("加入成功后关闭再打开，抽屉仍可用（busy 必须复位）", async () => {
    const onAdded = vi.fn();
    mockAddFlow();
    render(<DrawerHarness onAdded={onAdded} />);
    fireEvent.change(screen.getByPlaceholderText(/qwen3-vl:8b/), {
      target: { value: "gpt-5" },
    });
    fireEvent.click(screen.getByText("测试连接"));
    await screen.findByText(/连接通过/);
    fireEvent.click(screen.getByText("加入"));
    await waitFor(() => expect(onAdded).toHaveBeenCalledWith("magpie-gpt-5"));

    fireEvent.click(screen.getByText("重开"));
    expect(screen.queryByText("加入中…")).toBeNull();
    expect(
      (screen.getByRole("button", { name: "拉取模型列表" }) as HTMLButtonElement).disabled,
    ).toBe(false);
  });

  it("模型已加入但能力标记 PATCH 失败：提示部分成功，不报整笔加入失败", async () => {
    const onAdded = vi.fn();
    mockAddFlow();
    apiMock.patch.mockRejectedValue(new Error("PATCH 炸了"));
    render(<DrawerHarness onAdded={onAdded} />);
    fireEvent.change(screen.getByPlaceholderText(/qwen3-vl:8b/), {
      target: { value: "gpt-5" },
    });
    fireEvent.click(screen.getByText("测试连接"));
    await screen.findByText(/连接通过/);
    // 两个能力位换成 <Switch>（role="switch"）后，取法从 checkbox 改成 switch。
    // **断言意图不变**：仍然拿第一个（"测工具调用"）去切，再验 PATCH 里的能力标记。
    const [toolsBox] = screen.getAllByRole("switch");
    fireEvent.click(toolsBox);
    fireEvent.click(screen.getByText("开始探测"));
    await screen.findByText(/工具：✓/);

    fireEvent.click(screen.getByText("加入"));
    expect(await screen.findByText(/已加入，但能力标记没写上.*PATCH 炸了/)).toBeTruthy();
    expect(onAdded).toHaveBeenCalledWith("magpie-gpt-5");
    expect(screen.queryByText(/加入失败/)).toBeNull();
    const applied = screen.getByRole("button", { name: "已加入" }) as HTMLButtonElement;
    expect(applied.disabled).toBe(true);
    expect(
      apiMock.post.mock.calls.filter((c: unknown[]) => c[0] === "/api/settings/models").length,
    ).toBe(1);
  });
});
