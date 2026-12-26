// @vitest-environment jsdom
//
// KnowledgeManager（资料页的「知识库管理」块）的接线测试。
//
// 这个块里有一批**只写在注释里、没有任何东西看着**的判据：默认选中首个库、导入轮询
// 180s 超时不静默、file input 用完要清空、卡片从 `role=button` 嵌套按钮改成单选语义。
// 纯逻辑对不证明接对了，这里逐条钉住"用户能不能照常操作"。

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: { get: vi.fn(), post: vi.fn(), del: vi.fn() },
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

import type { KnowledgeScope } from "../api";
import { KnowledgeManager } from "./KnowledgeManager";

const SCOPES: KnowledgeScope[] = [
  {
    scope: "trip_notes",
    chunks: 12,
    bytes: 2048,
    embedder: "bge-m3",
    sources: ["行程.md", "票据.pdf"],
  },
  {
    scope: "work_notes",
    chunks: 5,
    bytes: null,
    embedder: "bge-m3",
    sources: null,
  },
];

const METRICS_EMPTY = {
  samples: 0,
  rerank_enabled: false,
  embedder: "bge-m3",
  p50: { embed_ms: null, vector_ms: null, rerank_ms: null, total_ms: null },
  p95: { embed_ms: null, vector_ms: null, rerank_ms: null, total_ms: null },
  p99: { embed_ms: null, vector_ms: null, rerank_ms: null, total_ms: null },
};

/** 统一的接口桩：知识库清单 / 延迟指标 / 上传任务进度（默认"已收尾"）。 */
function stubApi(scopes: KnowledgeScope[] = SCOPES) {
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/knowledge") return scopes;
    if (url === "/api/rag/metrics") return METRICS_EMPTY;
    if (url.startsWith("/api/uploads/tasks/")) return { running: false, status: "ok", error: null };
    return {};
  });
}

beforeEach(() => {
  vi.clearAllMocks();
  stubApi();
  apiMock.post.mockResolvedValue({ task_id: "t_1", queued: true });
  apiMock.del.mockResolvedValue({ removed_chunks: 3 });
});

/** 卡片上的选择钮：原生 button + aria-pressed 承载选中态（单选语义）。 */
function scopeToggle(scope: string) {
  return screen.getByRole("button", { name: new RegExp(scope) });
}

function fileInput(container: HTMLElement) {
  return container.querySelector('input[type="file"]') as HTMLInputElement;
}

describe("默认选中首个知识库（未选库时「导入文档」可点但选完文件静默无反应）", () => {
  it("挂载后有库就选中第一个：唯一 aria-pressed=true，且导入落到它身上", async () => {
    const { container } = render(<KnowledgeManager />);
    await screen.findByText("trip_notes");

    const pressed = screen.getAllByRole("button", { pressed: true });
    expect(pressed).toHaveLength(1);
    expect(pressed[0]).toBe(scopeToggle("trip_notes"));
    expect(screen.getByText("已选中")).toBeTruthy();

    fireEvent.change(fileInput(container), {
      target: { files: [new File(["x"], "a.md", { type: "text/markdown" })] },
    });
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    expect(apiMock.post.mock.calls[0][0]).toBe("/api/knowledge/scopes/trip_notes/documents");
  });

  it("一个库都没有时：导入禁用，并说明怎么让它可用（禁用但不给原因 = 死控件）", async () => {
    stubApi([]);
    render(<KnowledgeManager />);
    await screen.findByText(/还没有知识库/);

    const btn = screen.getByRole("button", { name: /导入文档/ }) as HTMLButtonElement;
    expect(btn.disabled).toBe(true);
    expect(screen.getByText("先在下面点选一个知识库")).toBeTruthy();
    expect(screen.queryAllByRole("button", { pressed: true })).toHaveLength(0);
  });

  it("点了另一张卡就改选中它（单选：同时只有一个 pressed=true）", async () => {
    render(<KnowledgeManager />);
    await screen.findByText("trip_notes");
    fireEvent.click(scopeToggle("work_notes"));

    expect(scopeToggle("work_notes").getAttribute("aria-pressed")).toBe("true");
    expect(scopeToggle("trip_notes").getAttribute("aria-pressed")).toBe("false");
    expect(screen.getAllByRole("button", { pressed: true })).toHaveLength(1);
    expect(screen.getByRole("button", { name: /导入文档/ }).hasAttribute("disabled")).toBe(false);
  });
});

describe("选择器语义：原生 button + aria-pressed，不再是 role=button 里套按钮", () => {
  it("卡片选择钮是原生按钮、不带 role=button，也不把「重建（清空）」包在里面", async () => {
    const { container } = render(<KnowledgeManager />);
    await screen.findByText("trip_notes");

    const toggle = scopeToggle("trip_notes");
    expect(toggle.getAttribute("role")).toBeNull(); // 原生 <button>，role 由浏览器给
    expect(toggle.getAttribute("aria-pressed")).toBe("true"); // 选中态的唯一载体
    expect(container.querySelectorAll('[role="button"]')).toHaveLength(0);
    expect(toggle.querySelector("button")).toBeNull();
    expect(toggle.contains(screen.getAllByRole("button", { name: "重建（清空）" })[0])).toBe(false);
  });
});

describe("file input 用完必须清空（不重置则同一个文件第二次静默无反应）", () => {
  it("导入结束后 value 归空，同一个文件第二次选中照样发出 change 并再传一次", async () => {
    const { container } = render(<KnowledgeManager />);
    await screen.findByText("trip_notes");

    // jsdom 的 file input 不接受非空 value（规范只允许置空），所以这里给它装一个访问器，
    // 把"浏览器里 value 就是选中文件的显示名"这一半补上，并按浏览器规则模拟：
    // value 没被清掉时，再选同一个文件**不发** change。
    const input = fileInput(container);
    let picked: string | null = null;
    Object.defineProperty(input, "value", {
      configurable: true,
      get: () => picked ?? "",
      set: (v: string) => {
        picked = v === "" ? null : v;
      },
    });
    const pick = (file: File) => {
      if (picked === file.name) return false;
      picked = file.name;
      fireEvent.change(input, { target: { files: [file] } });
      return true;
    };

    const file = new File(["# 行程"], "行程.md", { type: "text/markdown" });
    expect(pick(file)).toBe(true);
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(input.value).toBe("")); // 收尾清空：第二次才发得出去

    expect(pick(file)).toBe(true);
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledTimes(2));
    expect(apiMock.post.mock.calls[1][0]).toBe("/api/knowledge/scopes/trip_notes/documents");
  });
});

describe("导入轮询到全部收尾就报数；180s 到点不静默", () => {
  it("任务都收尾时报「已导入 N 个文档」，并重读概览", async () => {
    const { container } = render(<KnowledgeManager />);
    await screen.findByText("trip_notes");
    apiMock.post
      .mockResolvedValueOnce({ task_id: "t_a", queued: true })
      .mockResolvedValueOnce({ task_id: "t_b", queued: true });

    fireEvent.change(fileInput(container), {
      target: {
        files: [
          new File(["a"], "a.md", { type: "text/markdown" }),
          new File(["b"], "b.md", { type: "text/markdown" }),
        ],
      },
    });

    expect(await screen.findByText("已导入 2 个文档到 trip_notes")).toBeTruthy();
    const knowledgeReads = apiMock.get.mock.calls.filter(([u]) => u === "/api/knowledge");
    expect(knowledgeReads).toHaveLength(2); // 挂载一次 + 导入后刷新一次
  });

  it("180s 还没跑完：给「仍在后台」的提示、不谎报失败、也不把按钮永久锁住", async () => {
    vi.useFakeTimers();
    try {
      apiMock.get.mockImplementation(async (url: string) => {
        if (url === "/api/knowledge") return SCOPES;
        if (url === "/api/rag/metrics") return METRICS_EMPTY;
        if (url.startsWith("/api/uploads/tasks/")) {
          return { running: true, status: "running", error: null }; // 一直没跑完
        }
        return {};
      });
      const { container } = render(<KnowledgeManager />);
      const flush = async (ms: number) => {
        await act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      };
      await flush(0);
      expect(screen.getByText("trip_notes")).toBeTruthy();

      fireEvent.change(fileInput(container), {
        target: { files: [new File(["x"], "a.md", { type: "text/markdown" })] },
      });
      await flush(180_000); // 走满轮询窗口（600ms 一拍 ⇒ 300 拍）

      expect(screen.getByText(/导入仍在后台处理，稍后刷新查看/)).toBeTruthy();
      expect(screen.queryByText(/已导入/)).toBeNull();
      expect(screen.queryByText(/失败/)).toBeNull();
      const polls = apiMock.get.mock.calls.filter(([u]) =>
        String(u).startsWith("/api/uploads/tasks/"),
      );
      expect(polls.length).toBeGreaterThan(100);
      const importBtn = screen.getByRole("button", { name: /导入文档/ }) as HTMLButtonElement;
      expect(importBtn.disabled).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("破坏性操作先问再下刀", () => {
  it("「重建（清空）」点取消不发 DELETE；确认后才删并把段数写进提示", async () => {
    render(<KnowledgeManager />);
    await screen.findByText("trip_notes");

    fireEvent.click(screen.getAllByRole("button", { name: "重建（清空）" })[0]);
    expect(await screen.findByRole("dialog")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(apiMock.del).not.toHaveBeenCalled();

    fireEvent.click(screen.getAllByRole("button", { name: "重建（清空）" })[0]);
    fireEvent.click(await screen.findByRole("button", { name: "确认清空" }));
    await waitFor(() => expect(apiMock.del).toHaveBeenCalledTimes(1));
    expect(apiMock.del.mock.calls[0][0]).toBe("/api/knowledge/trip_notes");
    expect(
      await screen.findByText("已清空作用域 trip_notes（移除 3 段，写入审计）"),
    ).toBeTruthy();
  });
});

describe("写成功但刷新失败的那条提示（2026-12-27 实测的缺陷）", () => {
  it("点它自己给的「重新读取列表」，读成功之后提示必须消失", async () => {
    // 从前 `load()` 只清 `loadErr`、不清 `refreshErr`：提示条上写着「点这里重试」，
    // 点完列表确实刷新了，提示却还挂着，只有下一次写操作才会覆盖它 ——
    // 一个不响应自身按钮的提示比不给提示更糟，用户会以为刷新又失败了。
    //
    // 造法：第 1 次读成功（首载）→ 第 2 次读抛错（写后的刷新失败）→ 之后都成功。
    let listCalls = 0;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/knowledge") {
        listCalls += 1;
        if (listCalls === 2) throw new Error("刷新炸了");
        return SCOPES;
      }
      if (url === "/api/rag/metrics") return METRICS_EMPTY;
      if (url.startsWith("/api/uploads/tasks/")) return { running: false, status: "ok", error: null };
      return {};
    });
    render(<KnowledgeManager />);
    await screen.findByText("trip_notes");

    // 触发一次写（新建作用域）：写本身成功，随后的刷新失败
    // 新建输入框只有 placeholder，没有 aria-label —— 按 placeholder 取
    fireEvent.change(screen.getByPlaceholderText(/新知识库名/), {
      target: { value: "new_notes" },
    });
    fireEvent.click(screen.getByRole("button", { name: /新建知识库/ }));
    const tip = await screen.findByText(/列表没刷新出来/);
    expect(tip).toBeTruthy();

    // 点它自己给的那个按钮 —— 读成功，提示必须消失
    fireEvent.click(screen.getByRole("button", { name: /重新读取列表/ }));
    await waitFor(() => expect(screen.queryByText(/列表没刷新出来/)).toBeNull());
  });
});
