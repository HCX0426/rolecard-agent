// @vitest-environment jsdom
//
// DataPage（领域数据管理）接线测试。重点：删除报告/指标/记录是破坏性操作，
// 走 useConfirm 二次确认 —— 点确认才 DELETE，点取消不调（这里覆盖"删除当前域"那条）。

import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { apiMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    del: vi.fn(),
    listDomainRecords: vi.fn(),
    deleteDomainRecord: vi.fn(),
    patchDomainRecord: vi.fn(),
    addDomainRecord: vi.fn(),
  },
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

import DataPage from "./DataPage";

beforeEach(() => {
  vi.clearAllMocks();
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/domains") return [{ id: "notes", display_name: "笔记" }];
    return {};
  });
  apiMock.listDomainRecords.mockResolvedValue([]);
  apiMock.deleteDomainRecord.mockResolvedValue({});
});

describe("DataPage 领域列表的失败要有出口（2026-10-30 交互审计的回归钉）", () => {
  it("读不到报原因 + 给重试；『正在加载领域…』只在真的还在加载时出现", async () => {
    // 旧实现 catch(() => undefined)：失败后那行"正在加载领域…"成了永久文案，
    // 失败与"没数据"不可区分 —— 用户无从知道该等还是该修。
    apiMock.get.mockImplementation(async (url: string) => {
      // 两个域：域胶囊条只在 >1 个域时渲染，单域界面不出现域胶囊条。
      if (url === "/api/domains")
        return [
          { id: "notes", display_name: "笔记" },
          { id: "study", display_name: "学习" },
        ];
      return {};
    });
    apiMock.get.mockRejectedValueOnce(new Error("500")); // 只挂载那一趟失败
    apiMock.listDomainRecords.mockResolvedValue([]);
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    expect(await screen.findByText(/领域列表没读到：500/)).toBeTruthy();
    expect(screen.queryByText("正在加载领域…")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(await screen.findByText("笔记")).toBeTruthy();
    expect(screen.queryByText(/领域列表没读到/)).toBeNull();
  });
});

describe("记录编辑校验（2026-12-26：新建与修正共用同一把尺）", () => {
  const ROW = {
    id: "r1",
    domain: "notes",
    label: "体重",
    value_text: null,
    value_num: 70,
    unit: "kg",
    note: null,
    created_at: "2026-01-01 00:00:00",
  };

  it("坏数值 / 空标签 / 空值都不落库；合法值才 PATCH", async () => {
    apiMock.listDomainRecords.mockResolvedValue([ROW]);
    apiMock.patchDomainRecord.mockResolvedValue({});
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    fireEvent.click(await screen.findByRole("button", { name: "修正" }));

    fireEvent.change(screen.getByPlaceholderText("数值"), { target: { value: "abc" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText("数值必须是有效数字")).toBeTruthy();
    expect(apiMock.patchDomainRecord).not.toHaveBeenCalled();

    const labelInput = screen.getByDisplayValue("体重");
    fireEvent.change(screen.getByPlaceholderText("数值"), { target: { value: "" } });
    fireEvent.change(labelInput, { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText("标签必填")).toBeTruthy();
    expect(apiMock.patchDomainRecord).not.toHaveBeenCalled();

    fireEvent.change(labelInput, { target: { value: "体重" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByText("数值与文本至少填一个")).toBeTruthy();
    expect(apiMock.patchDomainRecord).not.toHaveBeenCalled();

    fireEvent.change(screen.getByPlaceholderText("数值"), { target: { value: "71.5" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() =>
      expect(apiMock.patchDomainRecord).toHaveBeenCalledWith("notes", "r1", {
        label: "体重",
        value_text: null,
        value_num: 71.5,
        unit: "kg",
        note: null,
      }),
    );
  });
});

describe("通用域分页（2026-10-30 交互审计的回归钉）", () => {
  it("多取一条探下一页：一屏 20 条、翻页带 offset、换域重挂翻页归零", async () => {
    // 后端 limit/offset 是加法（响应仍是数组）；前端拿 21 条探边界，整表渲染不再无限长。
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/domains")
        return [
          { id: "notes", display_name: "笔记" },
          { id: "study", display_name: "学习" },
        ];
      return {};
    });
    apiMock.listDomainRecords.mockImplementation(
      async (_domain: string, page?: { limit?: number; offset?: number }) => {
        const off = page?.offset ?? 0;
        const end = Math.min(off + (page?.limit ?? 10_000), 25);
        return Array.from({ length: Math.max(0, end - off) }, (_, i) => ({
          id: `r${off + i}`,
          domain: "study",
          label: `第 ${off + i} 条`,
          value_text: null,
          value_num: off + i,
          unit: null,
          note: null,
          created_at: "2026-01-01 00:00:00",
        }));
      },
    );
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    fireEvent.click(await screen.findByText("学习"));
    expect(await screen.findByText(/第 1–20 条/)).toBeTruthy();
    expect(screen.getByText(/还有更多/)).toBeTruthy();
    expect(screen.queryByText(/第 21–25 条/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));
    await waitFor(() =>
      expect(apiMock.listDomainRecords).toHaveBeenLastCalledWith("study", {
        limit: 21,
        offset: 20,
      }),
    );
    expect(await screen.findByText(/第 21–25 条/)).toBeTruthy();
    // 末页：下一页置灰（探不到第 26 条）。
    expect(
      (screen.getByRole("button", { name: "下一页" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it("末页最后一条删掉：退回第 1 页并重读，不残留「第 21–20 条」这种空页读数", async () => {
    // 钉的是末页删空后的落点：回到第 1 页、真的把那一页读回来，
    // 而不是停在一页空表上（分页器也不许出现「第 21–20 条」这种倒挂读数）。
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/domains") return [{ id: "notes", display_name: "笔记" }];
      return {};
    });
    // 第 21 条是"末页唯一那条"。删除后第 1 页仍会读到它 —— 这正是不重读时
    // 屏幕上会一直挂着它的原因（真实后端下一次读才会消失，而这里钉的是**这次**有没有重读）。
    apiMock.listDomainRecords.mockImplementation(
      async (_domain: string, q?: { offset?: number; limit?: number }) => {
        const off = q?.offset ?? 0;
        const total = 21;
        const end = Math.min(off + (q?.limit ?? 20), total);
        return Array.from({ length: Math.max(0, end - off) }, (_, i) => ({
          id: `r${off + i}`,
          domain: "notes",
          label: `第 ${off + i} 条`,
          value_text: null,
          value_num: off + i,
          unit: null,
          note: null,
          created_at: "2026-01-01 00:00:00",
        }));
      },
    );
    apiMock.deleteDomainRecord.mockResolvedValue({});
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    fireEvent.click(await screen.findByRole("button", { name: "下一页" }));
    expect(await screen.findByText("第 20 条")).toBeTruthy();

    // 末页只剩这一条：删完必须回到第 1 页，并真的把那一页读回来（不能停在空页上）。
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    fireEvent.click(await screen.findByText("确认删除"));
    await waitFor(() =>
      expect(apiMock.listDomainRecords).toHaveBeenLastCalledWith("notes", { limit: 21, offset: 0 }),
    );
    await waitFor(() => expect(screen.queryByText("第 20 条")).toBeNull());
    expect(screen.queryByText(/第 21–20 条/)).toBeNull();
  });
});

describe("DataPage 域本身的增删（用户自己决定有哪些域）", () => {
  it("写成功但刷新失败：说清『已写入』，不把它报成保存失败", async () => {
    // 从前刷新失败会冲进同一个 catch，把"已保存"盖成"保存失败：…"——
    // 用户以为写没落，于是再存一遍，反而多写一份。
    apiMock.listDomainRecords.mockResolvedValue([
      {
        id: "r1",
        domain: "notes",
        label: "体重",
        value_text: null,
        value_num: 70,
        unit: "kg",
        note: null,
        created_at: "2026-01-01 00:00:00",
      },
    ]);
    apiMock.patchDomainRecord.mockResolvedValue({});
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    fireEvent.click(await screen.findByRole("button", { name: "修正" }));

    // 首屏读过一次之后，下一次读失败 —— 正好落在"写成功、刷新失败"这条缝里。
    apiMock.listDomainRecords.mockRejectedValueOnce(new Error("刷新炸了"));
    fireEvent.change(screen.getByPlaceholderText("数值"), { target: { value: "71" } });
    fireEvent.click(screen.getByRole("button", { name: "保存" }));

    expect(await screen.findByText("已保存")).toBeTruthy();
    expect(await screen.findByText(/保存已写入，但列表没刷新出来/)).toBeTruthy();
    expect(screen.queryByText(/保存失败/)).toBeNull();
    expect(screen.getByRole("button", { name: "重新读取列表" })).toBeTruthy();
  });

  it("填名点『＋ 新建域』打 POST /api/settings/domains", async () => {
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    const box = await screen.findByPlaceholderText(/新域名/);
    fireEvent.change(box, { target: { value: "trip_notes" } });
    fireEvent.click(screen.getByRole("button", { name: "＋ 新建域" }));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/api/settings/domains", { id: "trip_notes" }),
    );
  });

  it("点『删除当前域』二次确认后才 DELETE，取消则不打", async () => {
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    // 默认选中 beforeEach 里那唯一一份域 notes。
    fireEvent.click(await screen.findByRole("button", { name: "删除当前域" }));
    expect(await screen.findByText("删除这个域？")).toBeTruthy();
    fireEvent.click(screen.getByText("确认删除"));
    await waitFor(() => expect(apiMock.del).toHaveBeenCalledWith("/api/settings/domains/notes"));
  });

  it("确认框点『取消』不删域", async () => {
    const { fireEvent } = await import("@testing-library/react");
    render(<DataPage />);
    fireEvent.click(await screen.findByRole("button", { name: "删除当前域" }));
    expect(await screen.findByText("删除这个域？")).toBeTruthy();
    fireEvent.click(screen.getByText("取消"));
    await new Promise((r) => setTimeout(r, 20));
    expect(apiMock.del).not.toHaveBeenCalled();
  });
});
