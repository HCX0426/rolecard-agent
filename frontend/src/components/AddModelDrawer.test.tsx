// @vitest-environment jsdom
//
// 添加抽屉里「magpie 档」三样东西的接线（P3-9，官方 integrating.md §1）：
//   1. 网关目录的副标题（显示名 · 上下文窗口 · 最大输出）**只做展示**，选中的值仍是 id；
//   2. `/api/hello` 说"我不是 magpie"时，抽屉要说出来 —— 但不拦着用户手填模型名；
//   3. 目录给了 `api_key_hint` 就预填 key（本机网关只认名字不校验），用户改过就不再覆盖。
// 非 magpie 档的响应里没有 catalog / online，下拉与提示必须与从前逐字一致（第三条）。

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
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
