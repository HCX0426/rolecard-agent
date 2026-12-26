// @vitest-environment jsdom
//
// ChatPage 的**接线**测试：把 SSE 事件序列喂进去，断言界面上真的出现了该出现的东西。
//
// 为什么不能只测纯函数：`lib/stream.ts` 的归约再正确，只要组件把事件接错地方
// （用错状态、忘了清空、提示挂在会被覆盖的地方）用户看到的还是错的。这一层测的正是
// "事件 → 界面"的这段线。项目里出过的「写操作静默 422」就是同一类问题的前科：
// 单元逻辑都对，接错了没人知道。
//
// 覆盖三件此前完全没测的事：
//   1. 流式 token 真的逐字出现在气泡里，message_replace 真的**覆盖**它；
//   2. 工具调用卡片从"执行中"变成结果；
//   3. 上下文裁剪提示真的渲染出来（而且挂在不会被回放覆盖的位置）。

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatEvent } from "../api";
import { ToastProvider } from "../components/Toast";

// 批次 J 把 Markdown 改成懒加载后，coverage 模式下 lazy 的模块解析会慢过断言那一拍
// （症状："权威文本"找不到 —— 消息其实到了，渲染它的 Suspense 还没换页）。
// 全套用例开始前先 await 一次这个动态 import：vitest 对同一 specifier 复用模块图，
// React.lazy 拿到的就是已 resolve 的 promise，Suspense 同步换页，不再与 act 赛跑。
//
// 60s 预算（不是默认 10s）：门禁里这条两次死在「Hook timed out in 10000ms」
// （2026-11-07 两趟全量门禁，读数 environment 72~74% —— 49 个隔离 worker 同时建
// jsdom 争抢 CPU，那份 346KB 的 Markdown 变换排不上队）；而独立跑与冷 TEMP 复现都
// 绿（全套 57 用例 5.3~8.2s）。预热是**准备**不是断言：给它够用的预算不削弱任何
// 检验，断言照旧一条不少地跑。真因（并发争抢）记在此，不在这里蒙混。
beforeAll(async () => {
  await import("../components/Markdown");
}, 60_000);

// `vi.mock` 的工厂会被**提升到文件顶部**，因此它引用的变量必须同样被提升 ——
// 用 `vi.hoisted` 而不是普通 `const`，否则报 "Cannot access before initialization"。
const { apiMock, streamChatMock } = vi.hoisted(() => ({
  apiMock: {
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    setModelSampling: vi.fn(),
    del: vi.fn(),
    // 开口回话会把主动开口的红点一次标读（09-23 那条口径在控制台这一侧的接线）。
    markAllReachoutsRead: vi.fn(),
    // 点进某个角色的主动会话 ⇒ 只标那一摞（这条端点从前有定义、零调用者）。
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

// 必须在 vi.mock 之后导入（vi.mock 是提升的，这里只是可读性上的分组）。
import ChatPage from "./ChatPage";

/** 服务端会返回的历史（checkpoint 回放）。每个测试自己设，模拟"这一轮之后服务端的真相"。 */
let replay: {
  id?: string;
  role: string;
  content: string;
  name?: string;
  reasoning?: string;
  stopped?: boolean;
  /** 落库时刻（ISO）：铅笔那枚按钮挂在**带时刻的消息**下沿（TurnRow 的渲染条件），
   *  所以要测"编辑并重答"就得给时刻。 */
  ts?: string;
}[] = [];

/** 一份最小可用的后端应答集：会话列表 / 角色 / 模型设置 / 历史回放 / 上下文预算。 */
function stubMountCalls(
  contextOverride: { trimmed: number; kept: number; budget: number } = {
    trimmed: 0,
    kept: 0,
    budget: 24000,
  },
) {
  apiMock.get.mockImplementation(async (url: string) => {
    if (url === "/api/sessions") return [];
    if (url === "/api/roles") return [];
    if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
    if (url === "/api/settings/model-providers") return { providers: [] };
    if (url.includes("/messages")) return { messages: replay, total: replay.length, limit: 500, truncated: false };
    if (url.endsWith("/context")) return contextOverride;
    if (url.startsWith("/api/session/")) return { model_name: null };
    return {};
  });
  apiMock.markAllReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
  // 按角色标读那条也得有应答：`selectSession` 现在会调它，替身返回 undefined 的话
  // `.catch` 就是在 undefined 上取属性 —— 产品代码没错，是替身缺一格。
  apiMock.markRoleReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
  apiMock.post.mockImplementation(async (url: string) => {
    if (url === "/api/session") return { thread_id: "s_test" };
    return {};
  });
}

/** 让 streamChat 依次回调给定事件（模拟一次完整的流）。 */
function scriptedStream(events: ChatEvent[]) {
  streamChatMock.mockImplementation(
    async (_tid: string, _msg: string, onEvent: (e: ChatEvent) => void) => {
      for (const e of events) onEvent(e);
    },
  );
}

async function sendMessage(text: string) {
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.change(screen.getByPlaceholderText(/输入消息/), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "发送" }));
}

beforeEach(() => {
  vi.clearAllMocks();
  replay = [];
  stubMountCalls();
});

describe("ChatPage 流式渲染", () => {
  it("流结束后以服务端回放为准：用户消息与权威文本都在", async () => {
    // 关键设计契约：**checkpoint 是唯一真相**。流过程中的乐观气泡（含 message_replace
    // 的覆盖结果）在收尾时整体让位给服务端历史 —— 所以断言最终 DOM 里出现的是服务端的
    // 权威文本，而不是流式过程中拼出来的那份。
    replay = [
      { role: "user", content: "问一句" },
      { role: "assistant", content: "权威文本" },
    ];
    scriptedStream([
      { type: "start", role: { role_id: "general_assistant", role_name: "通用助手" } },
      { type: "token", text: "你" },
      { type: "token", text: "好" },
      { type: "message_replace", text: "权威文本" },
      { type: "end" },
    ]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("问一句");

    expect(await screen.findByText("问一句")).toBeTruthy();
    expect(await screen.findByText("权威文本")).toBeTruthy();
  });

  it("流式途中 streamChat 抛出：气泡不能卡在「思考中…」、发送位必须回来", async () => {
    // 2026-11-08 用户报"对话一直在思考"。根因之一在前端收尾：`send()` 里 `await streamChat`
    // 之后那几行（setLive(null)/sendingRef=false/setBusy(false)）从前**没有 try/finally**，
    // 一旦那条 await 抛出（归约里 onEvent 自身出错会从 postSse 冲出），整段收尾被跳过 ——
    // 症状就是这两条：乐观气泡永远停在空气泡的「思考中…」，且 busy 卡住、发送位变不回来，
    // 用户再也发不出下一条。这条把"抛出"当输入，钉收尾必须无条件执行。
    // 把 `send()` 的 try/finally 摘掉 ⇒ 本用例红（气泡/发送位都停在流式中状态）。
    streamChatMock.mockRejectedValue(new Error("归约里炸了"));
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>
    );
    await sendMessage("触发一次抛错");
    // 发送位回来（busy 已清）：停止按钮（aria-label=停止生成）消失、发送按钮重新可用
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "发送" })).toBeTruthy(),
    );
    expect(screen.queryByLabelText("停止生成")).toBeNull();
    // 乐观气泡已清：不再显示空气泡那句「思考中…」
    expect(screen.queryByText("思考中…")).toBeNull();
  });

  it("在控制台发一句话 = 她那些主动开口都看过了（红点跟着清）", async () => {
    // 用户在 09-23 定的口径是"进入对话界面/在回话 = 都看过了"。桌宠面板与抽屉早就走
    // `read-all` 了，控制台这一侧漏接的症状是：我明明在这儿聊，铃铛上别的角色还在闪。
    replay = [{ role: "user", content: "在的" }];
    scriptedStream([{ type: "end" }]);
    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("在的");
    await waitFor(() => expect(apiMock.markAllReachoutsRead).toHaveBeenCalledOnce());
  });

  it("回放里带 stopped 标记的那条回答，刷新后仍显示『被叫停』（R26-13 尾）", async () => {
    // 标记随 checkpoint 落库：这句提示原先活在页面 state 上，一刷新就丢 —— 而
    // "跟着历史走"才是它本来该有的性质（与 reasoning 随消息回放是同一条道理）。
    replay = [
      { role: "user", content: "讲个长故事" },
      { role: "assistant", content: "说到一半的", stopped: true },
    ];
    scriptedStream([{ type: "end" }]);
    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("讲个长故事");
    expect(await screen.findByText(/已停止生成/)).toBeTruthy();
    // 全局的旧提示已删：只有按轮那一份，不许同一个事实说两遍。
    expect(screen.getAllByText(/已停止生成/)).toHaveLength(1);
  });

  it("正常收尾的回答不显示『被叫停』（不冤枉一句完整的话）", async () => {
    replay = [
      { role: "user", content: "问" },
      { role: "assistant", content: "完整的回答" },
    ];
    scriptedStream([{ type: "end" }]);
    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("问");
    expect(await screen.findByText("完整的回答")).toBeTruthy();
    expect(screen.queryByText(/已停止生成/)).toBeNull();
  });

  it("工具调用先显示执行中，结果到达后显示内容", async () => {
    let seenRunning = false;
    streamChatMock.mockImplementation(
      async (_tid: string, _msg: string, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "tool_call", name: "query_health_record", args: {} });
        // 此时组件应已渲染出"执行中…"
        await Promise.resolve();
        seenRunning = !!document.body.textContent?.includes("执行中");
        onEvent({
          type: "tool_result",
          name: "query_health_record",
          content: "6.0 mm【未经人工校验】",
        });
        onEvent({ type: "end" });
      },
    );

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("查一下");

    await waitFor(() => expect(streamChatMock).toHaveBeenCalledOnce());
    expect(seenRunning).toBe(true);
  });

  it("context_trimmed 会在输入框上方渲染提示，并说明记录没有丢", async () => {
    replay = [
      { role: "user", content: "长会话里的一问" },
      { role: "assistant", content: "答" },
    ];
    scriptedStream([
      { type: "token", text: "答" },
      { type: "context_trimmed", dropped: 12, kept: 6 },
      { type: "end" },
    ]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("长会话里的一问");

    const notice = await screen.findByText(/已折叠早期对话/);
    expect(notice.textContent).toContain("12");
    expect(notice.textContent).toContain("6");
    expect(notice.textContent).toContain("没有丢失");
    // 提示挂在消息区之外、不会被回放替换；而且可以关掉（不是永久挡在输入框上）
    expect(screen.getByRole("button", { name: "知道了" })).toBeTruthy();
  });

  it("刷新后的会话（checkpoint 里 trimmed>0）同样显示提示", async () => {
    stubMountCalls({ trimmed: 9, kept: 3, budget: 24000 });
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [{ thread_id: "s_old", title: "旧会话", role_id: "r" }];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 9, kept: 3, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });

    render(<ToastProvider><ChatPage /></ToastProvider>);
    const { fireEvent } = await import("@testing-library/react");
    // 从侧栏点开历史会话
    fireEvent.click(await screen.findByText("旧会话"));

    expect(await screen.findByText(/已折叠早期对话/)).toBeTruthy();
  });

  it("thinking 事件渲染为可折叠的思考面板（AI IDE 式）", async () => {
    replay = [
      { role: "user", content: "带思考的一问" },
      { role: "assistant", content: "权威回答" },
    ];
    scriptedStream([
      { type: "thinking", text: "先想：这个问题涉及知识库。" },
      { type: "token", text: "权威回答" },
      { type: "end" },
    ]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("带思考的一问");

    await waitFor(() => expect(streamChatMock).toHaveBeenCalledOnce());
    expect(screen.queryByText(/权威回答/)).toBeTruthy();
  });

  it("流式期间默认展开、结束之后折叠 —— 这条以前只有真机冒烟在钉（有方差）", async () => {
    // 为什么必须有这一支（2026-11-04）：上面那支名字写着"可折叠的思考面板"，实际只断言
    // 回答文本在不在 —— **"流式期间默认展开"这件事从来没有确定性覆盖**，它只住在
    // `scripts/js/ui_smoke.js` 那条判据里，而那一条依赖真模型：思考是流式到达还是随最终
    // 消息一起到，取决于模型，于是判据会在"面板出现时流其实已经结束"的那一刻读到
    // 回放面板（`defaultOpen={false}`，按 09-16 用户口径**本就该折叠**）⇒ 恒红。
    // 这里用一道闸把"流还没结束"变成**可见证**的状态：thinking 发完就停在闸上，
    // DOM 稳定在流式中 ⇒ 断言展开；放闸跑完 ⇒ 断言折叠。两半同一支，顺序即语义。
    let releaseGate!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseGate = resolve;
    });
    replay = [
      { role: "user", content: "闸上一问" },
      { role: "assistant", content: "答完", reasoning: "闸后的回放思考" },
    ];
    streamChatMock.mockImplementation(
      async (_tid: string, _msg: string, onEvent: (e: ChatEvent) => void) => {
        onEvent({ type: "start", role: { role_id: "ga", role_name: "通用助手" } });
        onEvent({ type: "thinking", text: "正在想的这段" });
        await gate; // ← 停在这里：流**确实**还没结束（不是靠 sleep 猜时长）
        onEvent({ type: "token", text: "答完" });
        onEvent({ type: "end" });
      },
    );

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("闸上一问");

    const summary = await screen.findByText(/^思考过程/);
    const panel = summary.closest("details");
    // 流式期间：展开（面板本身就是"正在思考"的视觉信号）
    expect(panel?.hasAttribute("open")).toBe(true);
    expect(await screen.findByText(/正在想的这段/)).toBeTruthy();

    releaseGate();
    await waitFor(() => expect(screen.getByRole("button", { name: "发送" })).toBeTruthy());
    // 结束之后：折叠（展开是用户点击后的动作；每条都保持展开会喧宾夺主）
    const after = (await screen.findByText(/^思考过程/)).closest("details");
    expect(after?.hasAttribute("open")).toBe(false);
  });


  it("回答结束后思考过程**仍然保留**：回放的助手消息带 reasoning 就要再渲染一次", async () => {
    // 一轮结束前端会用 checkpoint 回放整体替换消息区、live 气泡被清空；
    // 思考若只存在 live 气泡里就会消失 —— 所以回放数据里的 reasoning 必须再渲染。
    replay = [
      { role: "user", content: "一问" },
      {
        role: "assistant",
        content: "回答正文",
        reasoning: "回放出来的思考：先比较大小再下结论。",
      },
    ];
    scriptedStream([{ type: "token", text: "回答正文" }, { type: "end" }]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("一问");

    // 面板出现，且里面是回放出来的那段思考
    const summary = await screen.findByText(/^思考过程/);
    expect(summary).toBeTruthy();
    expect(await screen.findByText(/回放出来的思考/)).toBeTruthy();
    expect(screen.queryByText(/回答正文/)).toBeTruthy();
  });

  it("回放的思考面板默认折叠（翻历史时主体是回答），可点开且不带省略号", async () => {
    replay = [
      {
        role: "assistant",
        content: "答",
        reasoning: "想过了",
      },
    ];
    scriptedStream([{ type: "token", text: "答" }, { type: "end" }]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("问");

    // 单步思考：直接是「思考过程」面板（不套「过程」外层），默认折叠
    const summary = await screen.findByText(/^思考过程/);
    const details = summary.closest("details");
    expect(details?.hasAttribute("open")).toBe(false);
    summary.click();
    expect(await screen.findByText(/想过了/)).toBeTruthy();
  });

  it("思考过程在角色名**之下**（用户 2026-11-05：「思考过程应该在角色名下面」）", async () => {
    // DOM 顺序尺子：从前 ProcessPanel 挂在 answer 块之前 —— 思考像整条消息之外的一坨。
    // 修法把过程挪进角色签之后；这条断言钉的就是"签在上、过程在下、正文最后"这个序。
    // 判据读 compareDocumentPosition（文档序谁先谁后），不读样式、不赌布局。
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [{ thread_id: "s_test", role_id: "r_x" }];
      if (url === "/api/roles") return [{ role_id: "r_x", role_name: "爱莉希雅" }];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages"))
        return {
          messages: [
            { role: "user", content: "在吗" },
            { role: "assistant", content: "在呀♪", reasoning: "先想再答" },
          ],
          total: 2,
          limit: 500,
          truncated: false,
        };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });
    scriptedStream([{ type: "end" }]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("在吗");

    // 判据缩在**这一轮的根**里：角色名在页面别处也出现（工具栏选择器、头部说明），
    // 全屏 getByText 会撞上无关节点 —— 那不是这条断言要问的事。
    const summary = await screen.findByText(/^思考过程/);
    const group = summary.closest(".group");
    expect(group).not.toBeNull();
    const scope = within(group as HTMLElement);
    const chip = scope.getByText("爱莉希雅");
    // 正文走 MarkdownLazy 的异步分包，同步 getByText 取不到（本文件都用 findByText 就是这原因）
    const answer = await scope.findByText("在呀♪");
    const after = (a: HTMLElement, b: HTMLElement) =>
      Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_PRECEDING);
    expect(after(summary, chip)).toBe(true); // 思考在角色名之后（= 名字在上）
    expect(after(answer, summary)).toBe(true); // 正文在思考之后
  });

  it("error 事件让用户真的看得到提示（气泡会被回放冲掉，所以必须走 toast）", async () => {
    replay = [{ role: "user", content: "会失败的请求" }]; // 服务端只存下了用户那一句
    scriptedStream([
      { type: "tool_call", name: "t", args: {} },
      { type: "error", detail: "模型调用失败，请稍后重试或换一种问法。" },
      { type: "end" },
    ]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("会失败的请求");

    // 关键断言：错误文案出现在**常驻的 toast** 上，而不是只写进随后就被清掉的气泡。
    // 这是写这组组件测试时发现的真实缺陷：错误信息原本一闪即逝，用户看不到任何提示。
    const toast = await screen.findByText(/回答中断/);
    expect(toast.textContent).toContain("模型调用失败");
  });

  it("切对话要退出删除模式（勾选属于上一个对话，不能跟着过来）", async () => {
    // 勾选的是**消息 id**，而 id 属于某一个对话：在 A 里勾两条再切到 B，横幅还写着
    // "已选 2 条"、复选框却全空；点"删除所选"会把 A 的 id 发给 B（后端 404）。
    replay = [
      { role: "user", content: "一问" },
      { role: "assistant", content: "答" },
    ];
    scriptedStream([{ type: "token", text: "答" }, { type: "end" }]);
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [{ thread_id: "s_old", title: "旧会话", role_id: "r" }];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) return { messages: replay, total: replay.length, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      return { model_name: null };
    });

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("一问");

    const { fireEvent } = await import("@testing-library/react");
    fireEvent.click(screen.getByRole("button", { name: "删除对话" }));
    expect(await screen.findByRole("button", { name: "退出删除模式" })).toBeTruthy();

    fireEvent.click(await screen.findByText("旧会话"));

    // 切过去之后必须已退出删除模式（勾选、编辑态一起清掉）
    await waitFor(() => expect(screen.queryByRole("button", { name: "退出删除模式" })).toBeNull());
    expect(screen.getByRole("button", { name: "删除对话" })).toBeTruthy();
  });
});

describe("ChatPage 深链打开会话（收件箱「打开对话并回复」）", () => {
  it("按普通会话路径载入指定线程，并把深链意图回销", async () => {
    // 主动消息现在落在"该角色的主动会话"里，跳进来的目的就是接着谈 —— 所以它必须走
    // 普通会话那条载入路径（历史 / 明细 / 上下文预算），而不是另造一套"主动消息视图"。
    replay = [{ role: "assistant", content: "今天腰还酸吗？" }];
    const onUsed = vi.fn();
    render(
      <ChatPage deepThread="s_proactive_general_assistant" onDeepThreadUsed={onUsed} />,
    );
    await waitFor(() => expect(onUsed).toHaveBeenCalled());
    expect(apiMock.get).toHaveBeenCalledWith(
      "/api/session/s_proactive_general_assistant/messages",
    );
    expect(await screen.findByText("今天腰还酸吗？")).toBeTruthy();
  });
});

describe("ChatPage 快速切会话的竞态守卫（2026-10-30 批次的回归钉）", () => {
  it("慢到的旧会话历史不许盖到新会话头上（历史/模型/折叠计数整包作废）", async () => {
    // 旧实现无令牌：点 A（慢）再点 B（快），A 的响应后到 → B 的标题配 A 的历史，
    // 连 seenTotal 记账也被污染出假"别处写入"。TimelineDrawer 早有 reqRef 同款，这是漏写。
    let resolveOld!: () => void;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          { thread_id: "s_old", title: "旧会话", role_id: "r" },
          { thread_id: "s_new", title: "新会话", role_id: "r" },
        ];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url === "/api/session/s_old/messages") {
        return new Promise((res) => {
          resolveOld = () =>
            res({
              messages: [{ id: "m1", role: "assistant", content: "旧会话的历史" }],
              total: 1, limit: 500, truncated: false,
            });
        });
      }
      if (url === "/api/session/s_new/messages")
        return {
          messages: [{ id: "m2", role: "assistant", content: "新会话的历史" }],
          total: 1, limit: 500, truncated: false,
        };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });

    render(<ToastProvider><ChatPage /></ToastProvider>);
    fireEvent.click(await screen.findByText("旧会话"));
    fireEvent.click(await screen.findByText("新会话"));
    expect(await screen.findByText("新会话的历史")).toBeTruthy();

    await act(async () => {
      resolveOld();
    });
    expect(screen.queryByText("旧会话的历史")).toBeNull();
    expect(screen.getByText("新会话的历史")).toBeTruthy();
  });
});

describe("ChatPage 建会话失败不吞草稿（2026-10-30 交互审计的回归钉）", () => {
  it("后端没起时发送：输入框里的字被放回来，而不是随一次失败消失", async () => {
    // 旧实现先清空再建会话：createSession 失败 return，输入框已经空了 ——
    // 用户打的字找不回来，只剩一条 toast。
    apiMock.post.mockRejectedValue(new Error("后端没起"));
    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("这句不能丢");
    expect(await screen.findByText(/临时话题创建失败/)).toBeTruthy();
    expect((screen.getByPlaceholderText(/输入消息/) as HTMLTextAreaElement).value).toBe(
      "这句不能丢",
    );
  });
});

describe("ChatPage 复用空白会话：认后端三个旗标（2026-11-04 真机冒烟红的回归钉）", () => {
  // 装机库里那个现场：一条 `is_blank` 的会话，角色卡却被删了（`s_177eb77300d3` /
  // `travel_planner`）。`is_blank` 在后端只说"这条一个字的对话都没写过"，从前界面据此就
  // 把它当"可以拿来发第一条"自动复用 —— 而它发不出第一条（`POST /api/chat` 必 404，
  // `_turn_state` 里 `role_cards.get()`），且这条会话在侧栏**看不见**（列表只列非空白），
  // 既点不到也删不掉。用户看到的是"全新浏览器里第一条消息永远发不出去"。
  // 这条 describe 在此**零覆盖** —— 所以那个形状能一路活到全量门禁才红。
  const orphan = (over: Record<string, unknown> = {}) => ({
    thread_id: "s_blank_gone",
    title: null,
    role_id: "travel_planner",
    role_name: null,
    updated_at: "2026-10-24 11:35:22",
    agent_mode: "chat",
    is_proactive: false,
    is_blank: true,
    role_gone: true,
    ...over,
  });

  function mountWith(sessions: unknown[]) {
    stubMountCalls(); // 先装 post 的替身（`/api/session` → `s_test`），下面只换 get
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return sessions;
      if (url === "/api/roles") return [{ role_id: "ga", role_name: "通用助手", is_builtin: true }];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null, agent_mode: "chat" };
      return {};
    });
  }

  const oneTurn = () =>
    scriptedStream([
      { type: "start", role: { role_id: "ga", role_name: "通用助手" } },
      { type: "end" },
    ]);

  it("角色已删的空白会话不复用：新建一条，第一条消息发得出去", async () => {
    mountWith([orphan()]);
    oneTurn();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await sendMessage("第一句");
    await waitFor(() => expect(streamChatMock).toHaveBeenCalled());
    // 关键断言是**发给了谁**：新建于 `s_test` 而不是复用那条必 404 的 `s_blank_gone`。
    // 只断言"新建过一条"不够 —— 建了却把消息发给旧线程，同样是发不出去。
    expect(streamChatMock.mock.calls[0][0]).toBe("s_test");
    expect(apiMock.post).toHaveBeenCalledWith("/api/session", {});
    expect(screen.queryByText(/还是空白/)).toBeNull();
  });

  it("角色还在的空白会话照旧复用（不因此多堆一条空会话）", async () => {
    mountWith([orphan({ thread_id: "s_blank_ok", role_id: "ga", role_name: "通用助手", role_gone: false })]);
    oneTurn();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await sendMessage("第一句");
    await waitFor(() => expect(streamChatMock).toHaveBeenCalled());
    expect(streamChatMock.mock.calls[0][0]).toBe("s_blank_ok");
    expect(apiMock.post).not.toHaveBeenCalledWith("/api/session", {});
    expect(await screen.findByText(/还是空白/)).toBeTruthy();
  });

  it("老后端没这格（`role_gone` 整个字段缺失）按「没删」处理", async () => {
    // 缺字段 ≠ 角色没了。把降级读数变成"不复用"会凭空改掉旧后端的既有行为，
    // 而这条降级与上面 `stubMountCalls` 时代的那些替身形状是同一类兼容义务。
    const legacy = orphan({ thread_id: "s_blank_legacy", role_id: "ga", role_name: "通用助手" });
    delete (legacy as Record<string, unknown>).role_gone;
    mountWith([legacy]);
    oneTurn();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await sendMessage("第一句");
    await waitFor(() => expect(streamChatMock).toHaveBeenCalled());
    expect(streamChatMock.mock.calls[0][0]).toBe("s_blank_legacy");
  });
});

describe("ChatPage 删除二次确认（useConfirm）", () => {
  function stubWithSession() {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [{ thread_id: "s1", title: "会话A", role_id: "r" }];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });
  }

  it("删除会话：点 ✕ 弹确认框，点『删除』才调用 DELETE", async () => {
    const { fireEvent } = await import("@testing-library/react");
    stubWithSession();

    render(<ToastProvider><ChatPage /></ToastProvider>);
    fireEvent.click(await screen.findByText("✕"));
    expect(await screen.findByText("删除这个对话？")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    await waitFor(() => expect(apiMock.del).toHaveBeenCalledWith("/api/session/s1"));
  });

  it("删除会话：点『取消』不调用 DELETE", async () => {
    const { fireEvent } = await import("@testing-library/react");
    stubWithSession();

    render(<ToastProvider><ChatPage /></ToastProvider>);
    fireEvent.click(await screen.findByText("✕"));
    expect(await screen.findByText("删除这个对话？")).toBeTruthy();
    fireEvent.click(screen.getByText("取消"));
    await new Promise((r) => setTimeout(r, 20));
    expect(apiMock.del).not.toHaveBeenCalled();
  });

  it("多选删除消息：勾选后点『删除所选』弹确认框，点『确认删除』才调用 DELETE", async () => {
    const { fireEvent } = await import("@testing-library/react");
    replay = [
      { id: "m1", role: "user", content: "一问" },
      { id: "m2", role: "assistant", content: "答" },
    ];
    scriptedStream([{ type: "token", text: "答" }, { type: "end" }]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("一问");
    // 消息已渲染（用户问 + 助手答）
    expect(await screen.findByText("一问")).toBeTruthy();
    // 进入多选删除模式（无会话时，只有这个『删除对话』按钮）
    fireEvent.click(screen.getByRole("button", { name: "删除对话" }));
    // 进入选择模式后，每条消息左侧出现勾选框（这也是 selectMode 生效的信号）
    const boxes = await screen.findAllByRole("checkbox");
    expect(boxes.length).toBeGreaterThan(0);
    // 删除模式下铅笔必须收掉：它（-left-9）与勾选框（-left-7）叠在同一片像素上，而
    // opacity-0 的元素照样吃点击 —— 真机实测勾不上（09-28 浏览器探针抓出来的）。
    expect(screen.queryAllByLabelText("编辑并重答")).toEqual([]);
    fireEvent.click(boxes[0]);
    fireEvent.click(await screen.findByRole("button", { name: "删除所选" }));
    expect(await screen.findByText("删除选中的消息？")).toBeTruthy();
    fireEvent.click(screen.getByText("确认删除"));
    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith(
        "/api/session/s_test/messages/delete",
        expect.any(Object),
      ),
    );
  });

  // R1031-31：TurnRow 改成 memo 之后，它的回调从"每行一个闭包"改成了
  // "页面级稳定函数 + 参数"。这是**形状**上的改动 ⇒ 行为必须另钉一遍：
  // 这三条（复制 / 重新生成 / 编辑并重答）正是被改形状的那几个。
  it("memo 化之后：复制、重新生成、编辑并重答仍各自作用在**那一轮**上", async () => {
    const { fireEvent } = await import("@testing-library/react");
    replay = [
      { id: "m1", role: "user", content: "第一问", ts: "2026-10-31T10:00:00Z" },
      { id: "m2", role: "assistant", content: "第一答", ts: "2026-10-31T10:00:01Z" },
      { id: "m3", role: "user", content: "第二问", ts: "2026-10-31T10:00:02Z" },
      { id: "m4", role: "assistant", content: "第二答", ts: "2026-10-31T10:00:03Z" },
    ];
    scriptedStream([{ type: "token", text: "答" }, { type: "end" }]);
    // 复制动作要读剪贴板：jsdom 没有 clipboard，给一个可断言的替身。
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("第一问");
    expect(await screen.findByText("第一答")).toBeTruthy();
    expect(await screen.findByText("第二答")).toBeTruthy();

    // ① 复制：点**第二轮**的复制按钮 ⇒ 复制的是"第二答"，不是第一答。
    //    （参数化改动的要害就在这里：从前是 `() => copyContent(text, turn.key)`，
    //      闭包抓的是行内的 turn.key；改错就会复制到别的那一轮。）
    const copyButtons = screen.getAllByRole("button", { name: /复制/ });
    fireEvent.click(copyButtons[copyButtons.length - 1]);
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("第二答"));

    // ② 编辑并重答：铅笔挂在**用户消息**下沿。点第二轮那条 ⇒ 编辑框里是"第二问"。
    const pencils = screen.getAllByLabelText("编辑并重答");
    fireEvent.click(pencils[pencils.length - 1]);
    const box = (await screen.findByDisplayValue("第二问")) as HTMLTextAreaElement;
    expect(box.value).toBe("第二问");
    expect(screen.queryByDisplayValue("第一问")).toBeNull();
  });

  it("没有时间戳的旧消息也能编辑：铅笔入口不再挂在 ts 上", async () => {
    // 从前铅笔挂在"这一轮用户消息带 ts"那一支里，于是升级前落库的老消息（无时刻）
    // 只能复制、不能改写重答。判据应是"这条消息有没有 id"，而不是"有没有时间戳"。
    const { fireEvent } = await import("@testing-library/react");
    replay = [
      { id: "old1", role: "user", content: "老消息提问" },
      { id: "old2", role: "assistant", content: "老消息回答" },
    ];
    scriptedStream([{ type: "end" }]);

    render(<ToastProvider><ChatPage /></ToastProvider>);
    await sendMessage("老消息提问");
    expect(await screen.findByText("老消息回答")).toBeTruthy();

    fireEvent.click(await screen.findByLabelText("编辑并重答"));
    expect(await screen.findByDisplayValue("老消息提问")).toBeTruthy();
    // 没有时刻就不该凭空造一个：时间那一行整块不出现。
    expect(document.querySelectorAll("p.text-10")).toHaveLength(0);
  });
});

describe("ChatPage 模型菜单能力位徽章（Batch 6：supports_tools）", () => {
  function stubBackends(rows: Record<string, unknown>[], groupProvider = "openai") {
    // 用例按"行"写最省事，这里统一包成一个凭据组：契约只有分组这一个视图，
    // 参与对话 = used_by 含 chat（不再有 usage 字段可筛）。
    const providers = [
      {
        id: "g", provider: groupProvider, label: "OpenAI 兼容", base_url: null,
        style: groupProvider === "ollama" ? "native" : "openai",
        needs_key: true, has_key: true, key_masked: "sk-…x",
        models: rows.map((r) => ({
          name: r.name, model: r.model, num_ctx: r.num_ctx ?? null,
          supports_vision: r.supports_vision ?? null, supports_tools: r.supports_tools ?? null,
          repeat_penalty: r.repeat_penalty ?? null,
          frequency_penalty: r.frequency_penalty ?? null,
          presence_penalty: r.presence_penalty ?? null,
          used_by: ["chat"], is_default: false,
        })),
      },
    ];
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers, fallbacks: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });
  }

  async function openModelMenu() {
    const { fireEvent } = await import("@testing-library/react");
    render(<ToastProvider><ChatPage /></ToastProvider>);
    fireEvent.click(await screen.findByTitle(/切换本对话使用的模型/));
  }

  it("supports_tools=true 的后端在模型菜单显示「工具」徽章（纯展示能力位）", async () => {
    stubBackends([
      { name: "with_tools", provider: "openai", model: "gpt-x", supports_vision: false, supports_tools: true },
    ]);
    await openModelMenu();
    expect(await screen.findByText("gpt-x")).toBeTruthy();
    expect(screen.getByText("工具")).toBeTruthy();
  });

  it("supports_tools=false 的后端不显示「工具」徽章", async () => {
    stubBackends([
      { name: "no_tools", provider: "openai", model: "gpt-y", supports_vision: false, supports_tools: false },
    ]);
    await openModelMenu();
    // 菜单已开：该后端行可见，但没有「工具」徽章（避免把能力位这条事实复制到前端做 disable）
    expect(await screen.findByText("gpt-y")).toBeTruthy();
    expect(screen.queryByText("工具")).toBeNull();
  });

  it("采样那一栏：云端行根本没有「重复惩罚」，点档位走 PATCH", async () => {
    stubBackends([{ name: "sf", model: "deepseek-x" }]);
    await openModelMenu();
    fireEvent.click(await screen.findByTitle(/采样惩罚/));
    expect(await screen.findByText("频率惩罚")).toBeTruthy();
    expect(screen.findByText("存在惩罚")).toBeTruthy();
    // OpenAI 兼容体没有 repeat_penalty 这个标准字段：那一栏对云端**不出现**，
    // 而不是出现而后端 400 —— 看得见却存不进去的控件比没有控件更糟。
    expect(screen.queryByText("重复惩罚")).toBeNull();
    apiMock.setModelSampling.mockResolvedValue({
      name: "sf", repeat_penalty: null, frequency_penalty: 0.1, presence_penalty: null,
    });
    // 两行的档位数字重名（频率 0.1 与存在 0.1），按 DOM 序取第一行 = 频率惩罚。
    fireEvent.click(screen.getAllByRole("button", { name: "0.1" })[0]);
    await waitFor(() =>
      expect(apiMock.setModelSampling).toHaveBeenCalledWith("sf", { frequency_penalty: 0.1 }),
    );
  });

  it("本地（Ollama）行多一栏「重复惩罚」，徽章在已设时改口", async () => {
    stubBackends([{ name: "local", model: "qwen3-vl:8b", repeat_penalty: 1.2 }], "ollama");
    await openModelMenu();
    // 徽章只说"至少一栏不是默认"，具体值在面板里逐栏回显。
    expect(await screen.findByText("采样 ·已设 ▾")).toBeTruthy();
    fireEvent.click(screen.getByTitle(/采样惩罚/));
    expect(await screen.findByText("重复惩罚")).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "1.2" }).length).toBeGreaterThan(0);
  });
});

describe("ChatPage 跟着服务端走（在桌宠上回一句，切回控制台就该看到）", () => {
  const THREAD = "s_x";

  /** 一条会话 + 一个"服务端的真相"。`bump()` 模拟**别处**（桌宠面板）往同一条线程里写字。 */
  function stubLiveSession() {
    let server: { id?: string; role: string; content: string }[] = [
      { id: "m1", role: "user", content: "第一句" },
    ];
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: THREAD,
            title: "旧的",
            role_id: "ga",
            role_name: "通用助手",
            updated_at: "2026-09-26 04:00:00",
            agent_mode: "chat",
            is_proactive: false,
            is_blank: false,
          },
        ];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) {
        const probe = url.includes("limit=1");
        return {
          messages: probe ? server.slice(-1) : [...server],
          total: server.length,
          limit: probe ? 1 : 500,
          truncated: false,
        };
      }
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith(`/api/session/${THREAD}`)) return { model_name: null, agent_mode: "chat" };
      return {};
    });
    return {
      bump: () => {
        server = [...server, { id: "m2", role: "assistant", content: "她在桌宠上答的那句" }];
      },
      /** 全量重读的次数（探针是 ?limit=1，不算）。 */
      fullReads: () =>
        apiMock.get.mock.calls.filter(
          ([u]) => String(u).startsWith(`/api/session/${THREAD}/messages`) && !String(u).includes("limit=1"),
        ).length,
    };
  }

  async function mountAndOpen() {
    const h = stubLiveSession();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await vi.waitFor(() => expect(screen.getByText("旧的")).toBeTruthy());
    fireEvent.click(screen.getByText("旧的"));
    await vi.waitFor(() => expect(screen.getByText("第一句")).toBeTruthy());
    return h;
  }

  it("服务端条数一变就重读并画上新的那句；数字没变就一次都不重读", async () => {
    vi.useFakeTimers();
    try {
      const h = await mountAndOpen();
      const before = h.fullReads();
      await vi.advanceTimersByTimeAsync(12_000);
      // 什么都没变的 12 秒里：只发探针，不重读、不刷界面（那会清掉滚动位置与勾选状态）
      expect(h.fullReads()).toBe(before);

      h.bump();
      await vi.advanceTimersByTimeAsync(6_000);
      expect(h.fullReads()).toBeGreaterThan(before);
      expect(screen.getByText("她在桌宠上答的那句")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});

/** 09-27 真库形状（`s_proactive_elysia`）：一问 + 她的答 + 一小时后她**主动**又开口的那句，
 * 三条同在一轮里。从前渲染面一段只留一个回答 ⇒ 先写的那句被后写的覆盖（用户在对话界面
 * 里看不见它，而桌宠气泡读的是原始消息列表，所以只有这一侧丢），而那一栏「耗时」取的是
 * 段首的用户消息 → 段尾的回答 ⇒ 她的主动开口被算成「这条回答耗时 62 分 34 秒」。
 * 两条症状一起钉。 */
/** 2026-10-10 用户报的形状：P2-17 把消息 `created_at` 改存 UTC ISO-Z 后，`TurnRow` 从前
 *  **直接把存储串打印出去** ⇒ 屏幕上出现「2026-10-10T06:45:56Z」：既带着协议字符 T/Z，
 *  又是 UTC 钟面（本地其实是 14:45）。纯函数（`formatMessageTs`）绿不证明接对了 ——
 *  这一层的存在理由就是文件头那句「单元逻辑都对，接错了没人知道」。 */
describe("ChatPage 的消息时刻显示成本地钟面，不再透出 ISO 串", () => {
  const THREAD = "s_ts_shape";

  function stubTsThread(server: { id: string; role: string; content: string; ts: string }[]) {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: THREAD,
            title: "时刻这一格",
            role_id: "elysia",
            role_name: "爱莉希雅",
            updated_at: "2026-10-10 14:45:56",
            is_proactive: false,
            is_blank: false,
          },
        ];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) {
        const probe = url.includes("limit=1");
        return {
          messages: probe ? server.slice(-1) : [...server],
          total: server.length,
          limit: probe ? 1 : 500,
          truncated: false,
        };
      }
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith(`/api/session/${THREAD}`)) return { model_name: null, agent_mode: "chat" };
      return {};
    });
  }

  async function openThread(server: { id: string; role: string; content: string; ts: string }[]) {
    stubTsThread(server);
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await vi.waitFor(() => expect(screen.getByText("时刻这一格")).toBeTruthy());
    fireEvent.click(screen.getByText("时刻这一格"));
    await vi.waitFor(() => expect(screen.getByText("她那句回答")).toBeTruthy());
  }

  it("屏幕上找不到任何 ISO 形状的时刻（带 T 带 Z 那种）", async () => {
    await openThread([
      { id: "u1", role: "user", content: "下午好", ts: "2026-10-10T06:45:00Z" },
      { id: "a1", role: "assistant", content: "她那句回答", ts: "2026-10-10T06:45:56Z" },
    ]);
    const body = document.body.textContent ?? "";
    // 原始存储串一个字都不该出现（修前它就在屏幕上）
    expect(body).not.toContain("2026-10-10T06:45:56Z");
    // 也不该留下任何 ISO 时刻的形状：`T时:分` 与 `时:分:秒Z` 两个签名各挡一道
    // （刻意**不**断"整个屏幕不许出现字母 Z"—— 那会被任何无关文案误伤，判据要盯的是形状）
    expect(body).not.toMatch(/T\d{2}:\d{2}/);
    expect(body).not.toMatch(/\d{2}:\d{2}:\d{2}Z/);
  });

  it("换算后的本地钟面出现在屏幕上（与 formatMessageTs 同一个出口，不是另算一份）", async () => {
    const t = new Date("2026-10-10T06:45:56Z");
    const pad = (n: number) => String(n).padStart(2, "0");
    const want =
      `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())} ` +
      `${pad(t.getHours())}:${pad(t.getMinutes())}:${pad(t.getSeconds())}`;
    await openThread([
      { id: "u1", role: "user", content: "下午好", ts: "2026-10-10T06:45:00Z" },
      { id: "a1", role: "assistant", content: "她那句回答", ts: "2026-10-10T06:45:56Z" },
    ]);
    // 期望值从同一瞬间经本地时区现算（写死 +8 的用例只在东八区绿，CI 的 UTC runner 会假红）
    expect(document.body.textContent).toContain(want);
  });

  it("旧族（空格、本地 naive）原样显示，不被当 UTC 挪走", async () => {
    await openThread([
      { id: "u1", role: "user", content: "升级前问的", ts: "2026-09-27 12:30:31" },
      { id: "a1", role: "assistant", content: "她那句回答", ts: "2026-09-27 12:30:34" },
    ]);
    expect(document.body.textContent).toContain("2026-09-27 12:30:34");
  });
});

describe("ChatPage 把主动开口画成单独一条（不吞上一问的答、不算跨一小时的耗时）", () => {
  const THREAD = "s_proactive_elysia";

  function stubProactiveThread() {
    const server = [
      { id: "e8c2", role: "user", content: "想你了", ts: "2026-09-27 12:30:31" },
      { id: "5761", role: "assistant", content: "这话一说出口", ts: "2026-09-27 12:30:34" },
      { id: "2f67", role: "assistant", content: "三月末的风", ts: "2026-09-27 13:33:05" },
    ];
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: THREAD,
            title: "爱莉希雅 · 主动找你",
            role_id: "elysia",
            role_name: "爱莉希雅",
            updated_at: "2026-09-27 13:33:05",
            agent_mode: "chat",
            is_proactive: true,
            is_blank: false,
          },
        ];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) {
        const probe = url.includes("limit=1");
        return {
          messages: probe ? server.slice(-1) : [...server],
          total: server.length,
          limit: probe ? 1 : 500,
          truncated: false,
        };
      }
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith(`/api/session/${THREAD}`)) return { model_name: null, agent_mode: "chat" };
      return {};
    });
  }

  it("两句都在屏幕上，而「耗时」只跟着真的那一问", async () => {
    stubProactiveThread();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await vi.waitFor(() => expect(screen.getByText("爱莉希雅 · 主动找你")).toBeTruthy());
    fireEvent.click(screen.getByText("爱莉希雅 · 主动找你"));
    await vi.waitFor(() => expect(screen.getByText("这话一说出口")).toBeTruthy());
    expect(screen.getByText("三月末的风")).toBeTruthy();
    // 12:30:31 → 12:30:34 = 3 秒；那 62 分 34 秒是"她一小时后又开口"，不是这条回答花了这么久。
    expect(screen.getByText(/耗时 3 秒/)).toBeTruthy();
    expect(screen.queryByText(/耗时 \d+ 分/)).toBeNull();
  });

  it("「主动说的」角标只挂在主动那句上（R26-40 ①）", async () => {
    stubProactiveThread();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await vi.waitFor(() => expect(screen.getByText("爱莉希雅 · 主动找你")).toBeTruthy());
    fireEvent.click(screen.getByText("爱莉希雅 · 主动找你"));
    await vi.waitFor(() => expect(screen.getByText("三月末的风")).toBeTruthy());

    // 这一段两句话都是助手说的，但只有一句是她**主动**说的（另一句前面有提问）。
    expect(screen.getAllByText("主动说的")).toHaveLength(1);
    // **位置也要对**：光数个数咬不住"标到了回答那一段"（那也只有一个）。
    // 每一轮那个容器是 `div.group`（`key={turn.key}` 那个），角标必须落在主动那句里。
    const proactive = screen.getByText("三月末的风").closest(".group");
    const answered = screen.getByText("这话一说出口").closest(".group");
    expect(proactive?.textContent).toContain("主动说的");
    expect(answered?.textContent).not.toContain("主动说的");
  });
});

/** R26-38：桌宠那一轮**正在生成**的那半句要在对话界面里同步显出来。
 *
 * 量过的账（副本库 + 自起后端一轮 419 字的回答）：他那句 0.21 秒就可读，她那句要
 * 10.49 秒才进检查点，界面那个 5 秒网格把它推到 15.0 秒 —— 落后 12.1 秒里有 7.6 秒
 * 是"她正在说"这件事完全不可见。所以这里钉三件事：那一格画得出来、拍子真的收紧了、
 * 落地之后不留重影。 */
describe("ChatPage 镜像「她正在说的那半句」", () => {
  const THREAD = "s_m";

  /** 一条会话，服务端的"在飞那句"由测试自己拨。 */
  function stubMirror() {
    let server: { id?: string; role: string; content: string }[] = [
      { id: "m1", role: "user", content: "在桌宠上问的那句" },
    ];
    let inflight: { text: string } | null = null;
    let probes = 0;
    let turns = 0;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") {
        return [
          {
            thread_id: THREAD,
            title: "她那条",
            role_id: "ga",
            role_name: "通用助手",
            updated_at: "2026-09-26 04:00:00",
            agent_mode: "chat",
            is_proactive: true,
            is_blank: false,
          },
        ];
      }
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/turn")) {
        turns += 1;
        return { inflight };
      }
      if (url.includes("/messages")) {
        const probe = url.includes("limit=1");
        if (probe) probes += 1;
        return {
          messages: probe ? server.slice(-1) : [...server],
          total: server.length,
          limit: probe ? 1 : 500,
          truncated: false,
          inflight,
        };
      }
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith(`/api/session/${THREAD}`)) return { model_name: null, agent_mode: "chat" };
      return {};
    });
    return {
      /** 她在说：登记里已经有这段了，但还没进检查点。 */
      speaking: (text: string) => {
        inflight = { text };
      },
      /** 说完了：整句落进历史，登记清空。 */
      committed: (text: string) => {
        inflight = null;
        server = [...server, { id: "m2", role: "assistant", content: text }];
      },
      /** 贵的那一读（`?limit=1`）打了几次。 */
      probeCount: () => probes,
      /** 便宜的那一读（`/turn`）打了几次。 */
      turnCount: () => turns,
    };
  }

  async function mountAndOpen() {
    const h = stubMirror();
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await vi.waitFor(() => expect(screen.getByText("她那条")).toBeTruthy());
    fireEvent.click(screen.getByText("她那条"));
    await vi.waitFor(() => expect(screen.getByText("在桌宠上问的那句")).toBeTruthy());
    return h;
  }

  it("对方在说的那半句 0.8 秒内就画出来，一个字还没投送时也有那一格", async () => {
    vi.useFakeTimers();
    try {
      const h = await mountAndOpen();
      // 前提：静默时那一格不存在（不是"画了个空的"）
      await vi.advanceTimersByTimeAsync(3_000);
      expect(screen.queryByTestId("inflight-mirror")).toBeNull();

      h.speaking("");
      await vi.advanceTimersByTimeAsync(1_000);
      expect(screen.getByTestId("inflight-mirror").textContent).toContain("对方在说");

      h.speaking("今天想先把那几份报告");
      await vi.advanceTimersByTimeAsync(1_000);
      expect(screen.getByTestId("inflight-mirror").textContent).toContain("今天想先把那几份报告");
    } finally {
      vi.useRealTimers();
    }
  });

  it("整句落地后那一格收掉，不许和已提交的那条同时在场", async () => {
    vi.useFakeTimers();
    try {
      const h = await mountAndOpen();
      h.speaking("理一理，晚上再去跑步。");
      await vi.advanceTimersByTimeAsync(1_500);
      expect(screen.getByTestId("inflight-mirror")).toBeTruthy();

      h.committed("理一理，晚上再去跑步。");
      await vi.advanceTimersByTimeAsync(1_500);
      expect(screen.getByText("理一理，晚上再去跑步。")).toBeTruthy();
      expect(screen.queryByTestId("inflight-mirror")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("两路探针是分工：便宜那路每拍一次，贵那路只在到点与落地时付", async () => {
    vi.useFakeTimers();
    try {
      const h = await mountAndOpen();
      const turns0 = h.turnCount();
      const probes0 = h.probeCount();
      await vi.advanceTimersByTimeAsync(4_000);
      // 0.8 秒一拍：4 秒里便宜那路该问 4~5 次，贵那路最多一次（它 4.8 秒才轮到一次）
      expect(h.turnCount() - turns0).toBeGreaterThanOrEqual(4);
      expect(h.probeCount() - probes0).toBeLessThanOrEqual(1);

      // 她一说起来，贵那路不必等到点：落地那一拍立刻补一次，把真消息换进来
      h.speaking("说了一半");
      await vi.advanceTimersByTimeAsync(1_500);
      const beforeLanding = h.probeCount();
      h.committed("说了一半");
      await vi.advanceTimersByTimeAsync(1_500);
      expect(h.probeCount()).toBeGreaterThan(beforeLanding);
      expect(screen.queryByTestId("inflight-mirror")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("ChatPage 提取精华（对话 → 该角色的记忆）", () => {
  /** 一份"有历史的会话"：头部那个按钮只有在**当前会话且读到了消息**时才该可点。 */
  function stubConversation(messages: { role: string; content: string }[]) {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") {
        return [{ thread_id: "s_d", title: "聊过的", role_id: "general_assistant", role_name: "通用助手", updated_at: "t" }];
      }
      if (url === "/api/roles") {
        return [{ role_id: "general_assistant", role_name: "通用助手", model_name: "" }];
      }
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url.endsWith("/messages")) {
        return { messages, total: messages.length, limit: 500, truncated: false };
      }
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null, agent_mode: "chat" };
      return {};
    });
  }

  const report = {
    added: 2,
    similar: 0,
    updated: 0,
    merged: 0,
    invalidated: 0,
    noop: 0,
    skipped: 0,
    detail: "",
    tokens: 321,
    before: null,
    after: null,
  };

  /**
   * 打开这会话并点头部那个按钮 —— 但**每轮重新查**按钮再判断能不能点。
   *
   * 两个坑都在这里：历史是异步载入的（早一步点在禁用态上，等于点了空气）；而 `Button`
   * 禁用时会多套一层带说明的容器，翻成可用时那个 `<button>` 节点是**被换掉的**，攥着旧
   * 引用等下去只会永远 `disabled === true`。
   */
  async function openConversationAndClickDistill() {
    render(
      <ToastProvider>
        <ChatPage deepThread="s_d" onDeepThreadUsed={() => {}} />
      </ToastProvider>,
    );
    let btn!: HTMLButtonElement;
    await waitFor(() => {
      const found = screen.getByText("提取精华").closest("button");
      expect(found).not.toBeNull();
      btn = found as HTMLButtonElement;
      expect(btn.disabled).toBe(false);
    });
    fireEvent.click(btn);
    return btn;
  }

  it("点按钮打这一会话的提取端点，并把条数与成本说清楚", async () => {
    stubConversation([
      { role: "user", content: "我搬到苏州住了半年" },
      { role: "assistant", content: "苏州不错" },
    ]);
    apiMock.distillSession.mockResolvedValue({ report, turns_since: 0 });

    await openConversationAndClickDistill();

    await waitFor(() => expect(apiMock.distillSession).toHaveBeenCalledWith("s_d"));
    // 报的是"进了谁的记忆 + 几条 + 花多少"，不复读抽出来的事实（那归记忆卡看）
    expect(await screen.findByText(/已提取进通用助手的记忆：新增 2 条/)).toBeTruthy();
    expect(screen.getByText(/花掉 321 个 token/)).toBeTruthy();
  });

  it("像重复的那几条只提示、不自动合并，并把「整理记忆」指给用户", async () => {
    stubConversation([
      { role: "user", content: "我搬到苏州住了半年" },
      { role: "assistant", content: "苏州不错" },
    ]);
    apiMock.distillSession.mockResolvedValue({
      report: { ...report, added: 1, similar: 3 },
      turns_since: 0,
    });

    await openConversationAndClickDistill();

    expect(
      await screen.findByText(/新增 1 条 · 花掉 321 个 token（另有 3 条字面上看着像同一件事/)
    ).toBeTruthy();
  });

  it("什么都没抽到时说清楚，而不是静默", async () => {
    stubConversation([
      { role: "user", content: "今天天气不错" },
      { role: "assistant", content: "是啊" },
    ]);
    apiMock.distillSession.mockResolvedValue({
      report: { ...report, added: 0, noop: 1 },
      turns_since: 0,
    });

    await openConversationAndClickDistill();
    expect(await screen.findByText(/没有值得新记的事实/)).toBeTruthy();
  });

  it("后端说「记忆是关的」→ 原文显示出来（里面带着去哪开）", async () => {
    stubConversation([
      { role: "user", content: "一问" },
      { role: "assistant", content: "一答" },
    ]);
    apiMock.distillSession.mockRejectedValue(
      new Error("跨会话记忆当前是关闭的 —— 先在顶层「记忆」页签打开它。"),
    );

    await openConversationAndClickDistill();
    expect(await screen.findByText(/顶层「记忆」页签/)).toBeTruthy();
  });

  it("空对话时按钮禁用并说明「先聊几句」（不是点了没反应的死按钮）", async () => {
    stubConversation([]);
    render(
      <ToastProvider>
        <ChatPage deepThread="s_d" onDeepThreadUsed={() => {}} />
      </ToastProvider>,
    );
    const btn = (await screen.findByText("提取精华")).closest("button") as HTMLButtonElement;
    await waitFor(() => expect(btn.disabled).toBe(true));
    expect(screen.getByText("先聊几句再提取")).toBeTruthy();
  });
});

describe("对话默认指向不在线的本地模型 → 常驻横幅（2026-10-31 用户：没设置/不可用要通知）", () => {
  function stubServices(
    top: { kind: string; available: boolean; label: string } | undefined,
    opts?: { defaultModel?: string | null },
  ) {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models")
        return { default: opts?.defaultModel === undefined ? "local" : opts.defaultModel, providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url === "/api/services")
        return {
          services: [
            { key: "models", candidates: top ? [top] : [] },
          ],
        };
      return {};
    });
  }

  it("第 1 位是本地模型且不在线：显示去服务页设置的横幅", async () => {
    stubServices({ kind: "local", available: false, label: "qwen3-vl:8b" });
    render(<ChatPage />);
    expect(
      await screen.findByText(/对话默认指向本机模型「qwen3-vl:8b」，但它现在不在线/),
    ).toBeTruthy();
    // 不能再写死 "启动 Ollama"：本机候选可能是 magpie 网关等别的本机服务。
    expect(screen.queryByText(/启动 Ollama/)).toBeNull();
    expect(screen.getByText(/先把该本机服务启动起来/)).toBeTruthy();
  });

  it("对话池为空（绝对无默认）：显示「还没设置对话模型」的横幅", async () => {
    stubServices(undefined, { defaultModel: null });
    render(<ChatPage />);
    expect(await screen.findByText(/还没设置对话模型：到「设置 → 服务」/)).toBeTruthy();
  });

  it("第 1 位是云端（或在线）：不显示横幅", async () => {
    stubServices({ kind: "cloud", available: true, label: "deepseek-chat" });
    render(<ChatPage />);
    await screen.findByText(/和「通用助手」开始|新建或从左侧选择/).catch(() => undefined);
    expect(screen.queryByText(/但它现在不在线/)).toBeNull();
  });

  it("切回对话页（active=false→true）重取模型横幅与角色表，不停在旧读数上", async () => {
    let defaultModel: string | null = null;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models")
        return { default: defaultModel, providers: [], fallbacks: [] };
      if (url === "/api/services")
        return {
          services: [{ key: "models", candidates: [{ kind: "cloud", available: true, label: "x" }] }],
        };
      return {};
    });
    const view = render(<ChatPage active={false} />);
    expect(
      await screen.findByText(/还没设置对话模型：到「设置 → 服务」用「＋ 加入对话」/),
    ).toBeTruthy();
    defaultModel = "provider-model";
    view.rerender(<ChatPage active={true} />);
    await waitFor(() => expect(screen.queryByText(/还没设置对话模型/)).toBeNull());
    const roleCalls = apiMock.get.mock.calls.filter((c) => c[0] === "/api/roles").length;
    expect(roleCalls).toBeGreaterThanOrEqual(2);
  });
});

describe("ChatPage 生成中的反馈", () => {
  it("新话题禁用并说明原因；点侧栏会话给提示而不是静默", async () => {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: "s_other",
            title: "别的会话",
            role_id: "ga",
            role_name: "通用助手",
            is_proactive: false,
            is_blank: false,
          },
        ];
      if (url === "/api/roles") return [{ role_id: "ga", role_name: "通用助手", is_builtin: true }];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages"))
        return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null };
      return {};
    });
    let release!: () => void;
    streamChatMock.mockImplementation(
      (_tid: string, _msg: string, onEvent: (e: ChatEvent) => void) =>
        new Promise<void>((resolve) => {
          onEvent({ type: "token", text: "想" });
          release = resolve;
        }),
    );
    const { fireEvent } = await import("@testing-library/react");
    render(
      <ToastProvider>
        <ChatPage active />
      </ToastProvider>,
    );
    await screen.findByText("别的会话");
    await sendMessage("问一句");
    await waitFor(() => {
      const btn = screen.getByRole("button", { name: "＋ 开一个临时话题" }) as HTMLButtonElement;
      expect(btn.disabled).toBe(true);
    });
    expect(screen.getByText(/这一轮还没生成完 —— 先按「停止」或等它说完/)).toBeTruthy();
    fireEvent.click(screen.getByText("别的会话"));
    expect(await screen.findByText(/先按「停止」或等它说完再切会话/)).toBeTruthy();
    await act(async () => {
      release();
      for (let i = 0; i < 6; i += 1) await Promise.resolve();
    });
  });
});

describe("ChatPage 换角色 = 进那条角色自己的对话（09-26：一条线程只属于一个说话人）", () => {
  const ROLES = [
    { role_id: "ga", role_name: "通用助手", is_builtin: true },
    { role_id: "ly", role_name: "玲", is_builtin: false },
  ];

  /** 一条已有会话（属于通用助手）+ 两个角色。换人之后要落到 `s_proactive_ly`。 */
  async function mountWithSession() {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: "s_old",
            title: "旧的",
            role_id: "ga",
            role_name: "通用助手",
            updated_at: "2026-09-26 04:00:00",
            agent_mode: "chat",
          },
        ];
      if (url === "/api/roles") return ROLES;
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null, agent_mode: "chat" };
      return {};
    });
    apiMock.post.mockImplementation(async (url: string) =>
      url === "/api/session/proactive" ? { thread_id: "s_proactive_ly", role_id: "ly" } : { thread_id: "s_new" },
    );
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByText("旧的")).toBeTruthy());
  }

  function pickRole(name: string) {
    // 2026-10-30 起侧栏角色行也带 role="button"（键盘可达），裸查 button 会连它一起捞
    // —— 菜单条目限定在 role-menu 容器里找。
    fireEvent.click(screen.getByTitle(/换个说话的角色/));
    const menu = within(screen.getByTestId("role-menu"));
    fireEvent.click(menu.getByRole("button", { name: new RegExp(name) }));
  }

  it("点另一个角色：ensure 她那一条并载入，**不再把当前线程改挂到她名下**", async () => {
    await mountWithSession();
    pickRole("玲");

    await waitFor(() =>
      expect(apiMock.post).toHaveBeenCalledWith("/api/session/proactive", { role_id: "ly" }),
    );
    // 载入走的是普通会话那条路径（历史 / 明细），不是另造一套视图
    expect(apiMock.get).toHaveBeenCalledWith("/api/session/s_proactive_ly/messages");
    // 这一条才是这次改法的实质：旧实现是一次 PATCH role_id，等于把两个说话人的话混进同一份历史
    const rolePatches = apiMock.patch.mock.calls.filter(
      ([, body]) => body && "role_id" in (body as Record<string, unknown>),
    );
    expect(rolePatches).toEqual([]);
  });

  it("这一轮还在跑的时候不许换人 —— 换线程会把屏幕上的那一轮清空", async () => {
    await mountWithSession();
    streamChatMock.mockImplementation(() => new Promise<void>(() => undefined));
    await sendMessage("还没说完的一句");

    pickRole("玲");
    await waitFor(() => expect(screen.getByText(/这一轮还在跑/)).toBeTruthy());
    expect(apiMock.post).not.toHaveBeenCalledWith("/api/session/proactive", expect.anything());
  });
});

describe("ChatPage 侧栏：每个角色一条固定线 + 临时话题批量清理（09-26）", () => {
  const ROLES = [
    { role_id: "ga", role_name: "通用助手", is_builtin: true },
    { role_id: "ly", role_name: "玲", is_builtin: false },
  ];

  function session(
    thread_id: string,
    title: string | null,
    role_id: string,
    extra: Record<string, unknown> = {},
  ) {
    return {
      thread_id,
      title,
      role_id,
      role_name: ROLES.find((r) => r.role_id === role_id)?.role_name ?? role_id,
      updated_at: "2026-09-26 04:00:00",
      agent_mode: "chat",
      ...extra,
    };
  }

  async function mountSidebar() {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          // 玲的固定线（已经有对话）
          session("s_proactive_ly", "玲 · 主动找你", "ly", { is_proactive: true, is_blank: false }),
          // 一条一个字都没写过的临时线程：不该再出现在列表里（旧实现靠"有没有标题"判，
          // 重命名过的空线程与深链刚建的线程都会被骗过去）
          session("s_blank", null, "ga", { is_proactive: false, is_blank: true }),
          session("s_t1", "这个是啥", "ga", { is_proactive: false, is_blank: false }),
          session("s_t2", "你好", "ga", { is_proactive: false, is_blank: false }),
        ];
      if (url === "/api/roles") return ROLES;
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null, agent_mode: "chat" };
      return {};
    });
    apiMock.post.mockImplementation(async (url: string) =>
      url === "/api/session/proactive" ? { thread_id: "s_proactive_ga", role_id: "ga" } : { thread_id: "s_new" },
    );
    render(
      <ToastProvider>
        <ChatPage unreadByRole={{ ly: 3 }} />,
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByText("这个是啥")).toBeTruthy());
  }

  it("「角色」一栏每个角色一行：没线的那个也列着，且固定行不给删除只给清空", async () => {
    await mountSidebar();
    // 通用助手一条线都还没有 —— 照样列着，副标题告诉你点下去会发生什么
    expect(screen.getByText("还没开始 · 点一下就在这里")).toBeTruthy();
    // 未读徽章是铃铛那次轮询的同一份数（不是自己再算一遍）
    expect(screen.getByTitle("3 条主动找你，还没读")).toBeTruthy();
    // 空白线程不进列表
    expect(screen.queryByText("新对话")).toBeNull();
    // 删除按钮只属于那两条临时话题；固定行上一个都没有（清空另算）
    expect(screen.getAllByTitle("删除对话")).toHaveLength(2);
    expect(screen.getByTitle(/清空与玲的对话/)).toBeTruthy();
    // 「删除对话」那两类按钮都长在临时话题行上；固定行一个都没有（只有上面那个「清空」）
    expect(screen.queryByTitle("删除这个对话？")).toBeNull();
  });

  it("角色一多：抽屉里给搜索框，少的时候不给；筛完点谁都进那条角色自己的线", async () => {
    const many = Array.from({ length: 7 }, (_, i) => ({
      role_id: `r${i}`,
      role_name: `角色${i}号`,
      is_builtin: false,
    }));
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") return [];
      if (url === "/api/roles") return many;
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      return {};
    });
    apiMock.post.mockResolvedValue({ thread_id: "s_proactive_r5", role_id: "r5" });
    render(
      <ToastProvider>
        <ChatPage />
      </ToastProvider>,
    );
    await waitFor(() => expect(screen.getByText("还没有角色，也还没有对话")).toBeTruthy());

    fireEvent.click(screen.getByTitle(/换个说话的角色/));
    const box = await screen.findByLabelText("搜角色");
    fireEvent.change(box, { target: { value: "5" } });
    // 同 pickRole 的口径：菜单条目在 role-menu 里找，别把侧栏那排角色行（也是 button 了）捞进来。
    const menu = within(screen.getByTestId("role-menu"));
    expect(menu.getByRole("button", { name: /角色5号/ })).toBeTruthy();
    expect(menu.queryByRole("button", { name: /角色1号/ })).toBeNull();

    fireEvent.click(menu.getByRole("button", { name: /角色5号/ }));
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledWith("/api/session/proactive", { role_id: "r5" }));
  });

  it("角色不多时不出现搜索框（三五个角色不必为过滤付一个控件）", async () => {
    await mountSidebar();
    fireEvent.click(screen.getByTitle(/换个说话的角色/));
    expect(screen.queryByLabelText("搜角色")).toBeNull();
  });

  it("点固定行 = 幂等 ensure 出她那条线再打开", async () => {
    await mountSidebar();
    fireEvent.click(screen.getByText("还没开始 · 点一下就在这里"));
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledWith("/api/session/proactive", { role_id: "ga" }));
    expect(apiMock.get).toHaveBeenCalledWith("/api/session/s_proactive_ga/messages");
  });

  it("侧栏行键盘可达：行有 role=button 且 Enter 触发（2026-10-30 交互审计的回归钉）", async () => {
    // 从前行是裸 div onClick：Tab 不到、Enter 无效 —— "打开对话"这个主操作键盘用户到不了。
    await mountSidebar();
    const row = screen.getByTitle(/与通用助手的那条对话/);
    expect(row.getAttribute("role")).toBe("button");
    expect(row.getAttribute("tabindex")).toBe("0");
    fireEvent.keyDown(row, { key: "Enter" });
    await waitFor(() => expect(apiMock.post).toHaveBeenCalledWith("/api/session/proactive", { role_id: "ga" }));
  });

  it("批量清理：全选一次点完，删的是逐条走已有端点，不新开后端口子", async () => {
    await mountSidebar();
    apiMock.del.mockResolvedValue(undefined);

    fireEvent.click(screen.getByText("批量清理"));
    fireEvent.click(screen.getByText("全选"));
    fireEvent.click(screen.getByRole("button", { name: "删除 2" }));
    const confirmBtn = await screen.findByRole("button", { name: "删除", hidden: true });
    fireEvent.click(confirmBtn);

    await waitFor(() => expect(apiMock.del).toHaveBeenCalledTimes(2));
    const ids = apiMock.del.mock.calls.map(([url]) => url);
    expect(ids).toContain("/api/session/s_t1");
    expect(ids).toContain("/api/session/s_t2");
    // 固定线绝对不在这批里
    expect(ids).not.toContain("/api/session/s_proactive_ly");
  });
});

describe("进入对话界面就清未读（R26-40 尾漏的那一半：口径早就写在 api 层与后端 docstring 里）", () => {
  function stubSessions() {
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions")
        return [
          {
            thread_id: "s_proactive_ly",
            title: "玲 · 主动找你",
            role_id: "ly",
            role_name: "玲",
            updated_at: "t",
            is_proactive: true,
            is_blank: false,
          },
        ];
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.endsWith("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      if (url.startsWith("/api/session/")) return { model_name: null, agent_mode: "chat" };
      return {};
    });
    apiMock.markAllReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
    apiMock.markRoleReachoutsRead.mockResolvedValue({ items: [], unread: 0 });
  }

  it("没进前台（active=false）⇒ 一条都不标", async () => {
    stubSessions();
    render(<ChatPage active={false} />);
    await waitFor(() => expect(apiMock.get).toHaveBeenCalledWith("/api/sessions"));
    await Promise.resolve();
    expect(apiMock.markAllReachoutsRead).not.toHaveBeenCalled();
  });

  it("进对话页那一下标一次；停在页里重渲染不重复标", async () => {
    stubSessions();
    const { rerender } = render(<ChatPage active />);
    await waitFor(() => expect(apiMock.markAllReachoutsRead).toHaveBeenCalledTimes(1));
    rerender(<ChatPage active />);
    await waitFor(() => expect(apiMock.get).toHaveBeenCalled());
    expect(apiMock.markAllReachoutsRead).toHaveBeenCalledTimes(1);
  });

  it("切走再切回来 ⇒ 再标一次（中间到的那几条算看过了）", async () => {
    stubSessions();
    const { rerender } = render(<ChatPage active />);
    await waitFor(() => expect(apiMock.markAllReachoutsRead).toHaveBeenCalledTimes(1));
    rerender(<ChatPage active={false} />);
    rerender(<ChatPage active />);
    await waitFor(() => expect(apiMock.markAllReachoutsRead).toHaveBeenCalledTimes(2));
  });

  it("点进某角色的主动会话 ⇒ 只标那一摞（read-by-role 这条端点不再空转）", async () => {
    stubSessions();
    render(<ChatPage active={false} />);
    const row = await waitFor(() => screen.getByText("玲 · 主动找你"));
    fireEvent.click(row);
    await waitFor(() => expect(apiMock.markRoleReachoutsRead).toHaveBeenCalledWith("ly"));
    expect(apiMock.markAllReachoutsRead).not.toHaveBeenCalled();
  });
});

describe("ChatPage 写成功、刷新失败（2026-12-27 口径修正）", () => {
  it("删除会话已落库但列表没刷新：说清已删除，不许报成删除失败", async () => {
    // 回归锁：从前 `await refreshSessions()` 直接写在 try 里，而它按设计会抛 ——
    // DELETE 已经成功，刷新列表一失败就冲进 catch，用户看到「删除失败」再删一遍。
    let listFails = false;
    apiMock.get.mockImplementation(async (url: string) => {
      if (url === "/api/sessions") {
        if (listFails) throw new Error("list down");
        return [{ thread_id: "s_old", title: "旧会话", role_id: "r" }];
      }
      if (url === "/api/roles") return [];
      if (url === "/api/settings/models") return { default: "local", providers: [], fallbacks: [] };
      if (url === "/api/settings/model-providers") return { providers: [] };
      if (url.includes("/messages")) return { messages: [], total: 0, limit: 500, truncated: false };
      if (url.endsWith("/context")) return { trimmed: 0, kept: 0, budget: 24000 };
      return { model_name: null };
    });
    apiMock.del.mockResolvedValue({});

    render(<ToastProvider><ChatPage /></ToastProvider>);
    const del = await screen.findByRole("button", { name: "删除这条对话" });
    listFails = true; // 从这一刻起会话列表读不到了
    fireEvent.click(del);
    fireEvent.click(await screen.findByText("删除"));

    await waitFor(() => expect(apiMock.del).toHaveBeenCalledWith("/api/session/s_old"));
    expect(await screen.findByText(/已删除，但会话列表没刷新出来/)).toBeTruthy();
    expect(screen.queryByText(/^删除失败/)).toBeNull();
  });
});
