// @vitest-environment jsdom
//
// LoadState 的判据测试：三态互斥、失败优先，失败时不许同时渲染空态。
// 这三条正是从前各页各写一套时漂掉的地方（失败被读成"你没有数据"）。

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import LoadState from "./LoadState";

describe("LoadState 三态互斥", () => {
  it("加载中只渲染加载占位，不渲染空态", () => {
    render(<LoadState loading empty loadingText="正在读…" emptyHint="还没有记录" />);
    expect(screen.getByRole("status")).toBeTruthy();
    expect(screen.getByText("正在读…")).toBeTruthy();
    expect(screen.queryByText("还没有记录")).toBeNull();
  });

  it("失败优先于一切：给原因与重试，且不渲染空态", () => {
    const onRetry = vi.fn();
    render(
      <LoadState loading={false} error="读台账炸了" onRetry={onRetry} empty emptyHint="还没有记录" />,
    );
    expect(screen.getByRole("alert").textContent).toContain("加载失败：读台账炸了");
    expect(screen.queryByText("还没有记录")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("前缀可换成本页的说法；不给重试就不画按钮", () => {
    render(<LoadState loading={false} error="连接被拒" errorPrefix="读运行环境失败" />);
    expect(screen.getByRole("alert").textContent).toContain("读运行环境失败：连接被拒");
    expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  });

  it("成功且为空才画空态；既不在读也没失败也不是空就什么都不画", () => {
    const { container, rerender } = render(<LoadState loading={false} empty emptyHint="还没有记录" />);
    expect(screen.getByText("还没有记录")).toBeTruthy();
    rerender(<LoadState loading={false} />);
    expect(container.firstChild).toBeNull();
  });
});
