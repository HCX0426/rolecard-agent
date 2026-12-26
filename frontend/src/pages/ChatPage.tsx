import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  streamChat,
  streamEdit,
  type MessagePage,
  type MessageRow,
  type RoleCard,
  type SessionContext,
  type ThreadRow,
} from "../api";
import Button from "../components/ui/Button";
import { Notice } from "../components/ui";
import { useConfirm } from "../hooks/useConfirm";
import { useToast, type Tone } from "../components/Toast";
import { answeredByHint, describeTrim, STOP_HINT, type StreamMeta } from "../lib/stream";
import { buildTurns, type BuiltTurn } from "../lib/turns";
import { useAutoScroll } from "../hooks/useAutoScroll";
import { useChatStream } from "../hooks/useChatStream";
import { useMessageSelection } from "../hooks/useMessageSelection";
import { useSessions } from "../hooks/useSessions";
import { publishCurrentRole } from "../lib/currentRole";
import { useSessionMirror } from "../hooks/useSessionMirror";
import { useUploadFlow } from "../hooks/useUploadFlow";
import ChatToolbar from "../components/chat/ChatToolbar";
import Composer from "../components/chat/Composer";
import ToolStepCard from "../components/chat/ToolStepCard";
import SessionSidebar from "../components/chat/SessionSidebar";
import TurnRow from "../components/chat/TurnRow";
import ThinkingPanel from "../components/chat/ThinkingPanel";
// Markdown 渲染栈经 components/MarkdownLazy 懒加载（审计 #3）：栈本体约占本 chunk
// 一半，只在第一条助手消息出现时才拉；这个页面不得再静态 import ../Markdown。
import { MarkdownLazy } from "../components/MarkdownLazy";
import { describeError } from '../lib/errors';

export default function ChatPage({
  deepThread = null,
  onDeepThreadUsed,
  unreadByRole = {},
  active = false,
}: {
  /** 深链要打开的会话（收件箱「打开对话并回复」；将来桌宠壳的通知点击同一个入口）。 */
  deepThread?: string | null;
  /** 消费完必须回销：留着不消，下次点同一条就不会再触发跳转。 */
  onDeepThreadUsed?: () => void;
  /** 这一页此刻是不是在前台。控制台里对话页是**常驻挂载**的（切页只加 `hidden`，否则一切页
   *  就把正在生成的回答与草稿全丢掉 —— 审查报告 P1-11），所以"进入对话界面"这件事组件自己
   *  感知不到，必须由 App 把当前页签递进来。缺省 false：不传就等于"没进过"，不清未读。 */
  active?: boolean;
  /** 每个角色还有几条没读的主动开口。侧栏「她们」那一栏的徽章用它 —— 数的是**铃铛那次
   *  轮询**拿到的同一份 `unread_by_role`（与桌宠红点同源），这里不再自己起一个轮询。 */
  unreadByRole?: Record<string, number>;
}) {
  const [roles, setRoles] = useState<RoleCard[]>([]);
  // 「临时话题」的批量清理：选中的线程 id 集合；null = 批量模式没开（那时不画复选框）。
  // 用户 09-26：临时话题攒了几十条，一条条删太麻烦。
  const [tempPick, setTempPick] = useState<Set<string> | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  /** 选中会话的计数。工具条拿它当「换了一条，把菜单收掉」的扳机：菜单开合是它的私事，
   *  而**哪一次算换会话**是页面的事 —— 发送时顺手新建一条不该收菜单（见 ChatToolbar）。 */
  const [selectionNonce, setSelectionNonce] = useState(0);
  const [messages, setMessages] = useState<MessageRow[]>([]);
  const [input, setInput] = useState("");
  // 这个 ref 留在页面：深链跳进一条会话时要把光标直接落在输入框。自适应高度归 Composer。
  const inputRef = useRef<HTMLTextAreaElement>(null);
  // 多模态传图（2026-09-18）：待发送的图片（data URL），附件就绪后随消息一起发。
  const [pendingImage, setPendingImage] = useState<string | null>(null);
  const confirm = useConfirm();

  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  // 菜单开合与模型行（供应商分组 / 上下文窗口 / 采样惩罚）都在 ChatToolbar 里：那两个菜单
  // 互斥、共用一把「鼠标移出后延时关闭」的定时器，拆成两处就守不住这个不变式。
  const [sessionModel, setSessionModel] = useState<string | null>(null);
  // 会话模式（对话/智能体）**不再由界面切换**（2026-10-10 用户拍板：统一走智能体）——
  // 有效值由后端 `agent_default_mode`（现为 "agent"）与会话覆盖列决定，前端不持有它。
  // 上下文预算事实（H3 的界面部分）：>0 时提示"早期对话已折叠"。
  // 单独放在 state 而不是气泡里，是因为气泡在流结束时会被 checkpoint 回放**整体替换** ——
  // 挂在气泡上的提示会在回答刚结束时消失，用户根本来不及看到。
  const [trim, setTrim] = useState<{ dropped: number; kept: number } | null>(null);
  // 历史消息被分页截断时**还差多少条更早的**（0 = 全部都在）。
  // 为什么要显示：不说的话，用户看到的"最近 500 条"会被当成全部历史。
  const [historyTruncated, setHistoryTruncated] = useState(0);
  // 编辑重生成：正在编辑的那条消息（id + 草稿 + 原图，图随编辑保留）
  const [editing, setEditing] = useState<{ id: string; text: string; image?: string } | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null); // 复制反馈（按轮 key）
  // 复制反馈的计时器：卸载或换行复制时先清掉，避免组件销毁后还在调 setState。
  const copiedTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // `editing` 的活引用：需要**稳定身份**的回调要读"当下那一份"（R1031-31）。
  // 赋值放 effect 而非渲染期：渲染期改 ref 是 React 明令禁止的（react-hooks/refs）。
  const editingRef = useRef<{ id: string; text: string; image?: string } | null>(null);
  useEffect(() => {
    editingRef.current = editing;
  });
  const [enhancing, setEnhancing] = useState(false); // 增强提示词进行中
  const [distilling, setDistilling] = useState(false); // 提取精海中（一次真模型调用，本地卡上要几十秒）
  const [ctxBudget, setCtxBudget] = useState(0); // 上下文字符预算（后端 context 端点）
  // 多选删除（勾选自动扩展到整轮）抽到 hooks/useMessageSelection。

  const {
    selectMode,
    setSelectMode,
    selected,
    setSelected,
    clearSelection,
    toggleSelect,
  } = useMessageSelection(messages, () => setEditing(null));

  /**
   * "这条会话不再显示在对话区"的三处入口共用的最小清理（报告 P2-1）：
   * 单条删、临时话题批量删、新建会话。三处从前各写各的，`historyTruncated` 在
   * 单删里重置、批量删里漏掉，`tempPick` 反过来 —— 差哪格全靠人记，漏一格就是
   * "删完还留着上一次的某个状态"。
   *
   * **只放三处都该做的那几格**：`sessionId` / 消息 / 折叠计数。其余状态是
   * 刻意有别的：建会话还要清模型覆盖、上下文预算、探针游标和 `liveRef`（它没有
   * `selectSession` 那一步兜底）；批量删还要清 `tempPick` 并刷新侧栏。把那些也塞进
   * 这里会让"新的会话带着上一条的模型覆盖"这类差别被抹平。
   */
  const resetSessionView = useCallback((nextId: string | null = null) => {
    setSessionId(nextId);
    setMessages([]);
    setHistoryTruncated(0);
  }, []);

  // 本轮是否收到过 error 事件（详情留到收尾时统一提示，见 applyMeta 的说明）。
  const errorRef = useRef<string>("");
  // 当前选中会话的活引用：上传收尾的回读要拿它比对"这条历史还属于现在的屏幕吗"
  // （闭包里的 sessionId 是发起上传那一刻的，切走会话后它是旧的）。
  // 用 effect 统一同步，覆盖 selectSession/createSession/删除清空全部四个写点。
  const activeSessionRef = useRef<string | null>(null);
  useEffect(() => {
    activeSessionRef.current = sessionId;
  }, [sessionId]);

  /** 把事件的旁路信息落到对应的界面状态上（气泡正文之外的信息）。 */
  const applyMeta = useCallback((meta: StreamMeta) => {
    if (meta.trimmed && meta.trimmed.dropped > 0) setTrim(meta.trimmed);
    // "被叫停"不再走这里：前台那份由 live 气泡的 `stopped` 显示，回放那份由落库的
    // `MessageRow.stopped` 按轮显示（R26-13 尾）—— 页面 state 里存一份一刷新就丢。
    // 错误详情必须**攒起来留到流结束后再说**：气泡会在收尾时被 checkpoint 回放整体替换，
    // 挂在气泡上的 `[错误] …` 跟着一起消失 —— 用户实际上看不到任何提示。
    if (meta.errored) errorRef.current = meta.errorDetail || "模型调用失败";
  }, []);

  // 流式对话的生命周期（busy/live 气泡/发送闸门/abort + SSE 归约）抽到 hooks/useChatStream。
  const {
    busy,
    setBusy,
    live,
    setLive,
    liveRef,
    sendingRef,
    abortRef,
    onEvent,
    startBubble,
    stop,
  } = useChatStream(applyMeta);
  // `busy` 的活引用：需要**稳定身份**的回调要读"当下那一份"（R1031-31）。
  // 赋值放 effect 而非渲染期：渲染期改 ref 是 React 明令禁止的（react-hooks/refs）。
  const busyRef = useRef(busy);
  useEffect(() => {
    busyRef.current = busy;
  });

  // 状态提示统一走 toast（可叠加、自动消失、带语气）—— 一行 status 会被后来的消息覆盖，
  // 上一个操作的结果还没看清就没了。保留 setStatus 这个名字，既有调用点无需改动。
  const { push: pushToast } = useToast();
  // useCallback：push 在 Toast provider 里是稳定引用，所以 setStatus 也稳定 ——
  // 下面那个挂载 effect 才能把它诚实写进依赖（ESLint exhaustive-deps 报的就是漏它）。
  const setStatus = useCallback((text: string, tone: Tone = "info") => {
    if (text) pushToast(text, tone);
  }, [pushToast]);

  // 会话列表（含移动端抽屉开关）抽到 hooks/useSessions。
  const { sessions, sessionsOpen, setSessionsOpen, refreshSessions } = useSessions();

  // 头部的角色选择跟随当前会话（切会话时显示该会话自己的角色）。
  // 是**派生值**不是 state：从前用 useState + 一个只写它的 effect（React 那条
  // "you-might-not-need-an-effect" 的 lint 就钉在这里）—— 派生走 effect 会多一帧
  // "旧角色配新会话"的中间态，且每次 sessions 刷新都白重渲染一遍。
  const currentRole = useMemo(
    () => sessions.find((s) => s.thread_id === sessionId)?.role_id || "",
    [sessions, sessionId],
  );

  useEffect(() => {
    refreshSessions().catch((e) => setStatus(`加载对话失败：${describeError(e)}`, "warn"));
  }, [refreshSessions, setStatus]);

  // 角色表：挂载读一次，之后**每次切回对话页**再读（App 把常驻页签的可见性 `active` 递进来）。
  // 只在挂载时读一次的话，去设置页改完模型/角色再回来，这里还挂着旧读数（空模型横幅、
  // 角色菜单都会骗人）。首次挂载无论是否 active 都要读 —— 页面是常驻挂载的。
  const rolesLoadedRef = useRef(false);
  useEffect(() => {
    if (!active && rolesLoadedRef.current) return;
    rolesLoadedRef.current = true;
    api
      .get<RoleCard[]>("/api/roles")
      .then(setRoles)
      // 失败要出声：静默的话"没角色"与"没读到"不可区分，用户只会觉得角色菜单坏了。
      .catch((e) => setStatus(`角色列表加载失败：${describeError(e)}（先用兜底开场白）`, "warn"));
  }, [active, setStatus]);

  /* 对话默认（服务页第 1 位）若是**本地模型且不在线** → 常驻横幅（2026-10-31 用户：
     "不该有默认设置，如果我没设置模型……你该通知我"）。出厂默认指向本机 Ollama；没装/没开
     的机器上它是一具幽灵 —— 从前发送失败只弹一句通用的"请稍后重试"，没人知道该去哪儿。
     只探第 1 位：云端后端的 available 有别的语义（深度检测才填），别误报。 */
  const [modelNotice, setModelNotice] = useState<string | null>(null);
  const noticeLoadedRef = useRef(false);
  useEffect(() => {
    if (!active && noticeLoadedRef.current) return;
    noticeLoadedRef.current = true;
    let cancelled = false;
    type ModelsPayload = { default?: string | null };
    type ServicesPayload = {
      services?: { key: string; candidates?: { kind: string; available: boolean; label: string }[] }[];
    };
    (async () => {
      // 绝对无默认（2026-10-31 用户拍板）两形态：
      //  ① 压根没设置（对话池空）→ "还没设置对话模型"，告诉去哪里设置；
      //  ② 设置的是本机模型但它不在线 → 说清先启动本机服务或去服务页换一个模型。
      // 从前①是一具幽灵：发送失败只弹通用的"请稍后重试"，没人知道该去哪儿。
      const models = await api.get<ModelsPayload>("/api/settings/models");
      if (cancelled) return;
      if (!models.default) {
        setModelNotice(
          "还没设置对话模型：到「设置 → 服务」用「＋ 加入对话」排一个模型（第 1 位生效）。",
        );
        return;
      }
      const d = await api.get<ServicesPayload>("/api/services");
      if (cancelled) return;
      const modelsCat = (d.services ?? []).find((c) => c.key === "models");
      const top = modelsCat?.candidates?.[0];
      setModelNotice(
        top && top.kind === "local" && top.available === false
          ? `对话默认指向本机模型「${String(top.label)}」，但它现在不在线 —— 先把该本机服务启动起来，或到「设置 → 服务」换一个模型排到第 1 位。`
          : null,
      );
    })().catch(() => {
      if (!cancelled) setModelNotice(null);
    });
    return () => {
      cancelled = true;
    };
  }, [active]);

  // 进入对话界面 = 那些主动消息都看过了。口径不是今天定的：`api/index.ts` 的
  // `markAllReachoutsRead` 与后端
  // `/api/reachouts/read-all` 的 docstring 都写着"进入对话界面"，可前端原先只在 `send()`
  // 里调过一次 —— R26-40 尾当年记的就是"进入那一半从来没接线"。
  // 只在**由不可见变可见**那一下清：人一直停在页里时新到的消息不该被顺手清掉，
  // 那正是未读存在的意义（下一次进来看见的是"这一摞我确实没看过"）。
  const wasActiveRef = useRef(false);
  useEffect(() => {
    if (!active) {
      wasActiveRef.current = false;
      return;
    }
    if (wasActiveRef.current) return;
    wasActiveRef.current = true;
    void api.markAllReachoutsRead().catch(() => undefined); // 清不掉不算故障：轮询下一轮还会看见
  }, [active]);

  // 「别处那一轮正在说的半句」与两路探针（跟着服务端走）抽到 hooks/useSessionMirror。
  // 调用必须留在 `useAutoScroll` 之前：滚动要跟的是镜像这一格涨字。
  const { mirror, seenTotalRef, reloadMessages } = useSessionMirror({
    sessionId,
    sendingRef,
    selectSession,
    setMessages,
  });

  const scrollRef = useAutoScroll(sessionId, [messages, live, mirror]);

  // 快速连点两条会话的竞态守卫：两个 selectSession 都在途时，慢到的旧响应不许把
  // 旧会话的历史/模型/折叠计数盖到新会话头上（同仓库 TimelineDrawer 的 reqRef 同款）。
  const selectSeqRef = useRef(0);

  /** `force`：绕过"生成中不切会话"那道闸门。
   *  只给 `createSession` 用 —— `send()` 在建会话之前就把 `sendingRef` 竖起来了（防连点），
   *  而那时**还没有任何内容在流**，这道闸门挡的是一轮半截的回答，不该把"换到刚拿到的那条
   *  会话上"也挡掉：挡掉的话消息写进 A、屏幕停在 B，用户看到的是自己那句话凭空消失。 */
  async function selectSession(threadId: string, opts?: { force?: boolean }) {
    if (sendingRef.current && !opts?.force) return;
    const seq = ++selectSeqRef.current;
    setSessionId(threadId);
    // 点进某个角色的「主动会话」= 那一摞看过了（`api/index.ts` 的 `markRoleReachoutsRead`
    // 这条端点一直有定义、零调用者）。
    // 只认 `is_proactive` 的行：普通话题会话不欠谁一个已读。
    const row = sessions.find((s) => s.thread_id === threadId);
    if (row?.is_proactive && row.role_id) {
      void api.markRoleReachoutsRead(row.role_id).catch(() => undefined);
    }
    setSelectionNonce((n) => n + 1); // 收菜单：这一步原先直接写在这里
    clearSelection(); // 勾选 / 编辑态属于上一个对话，不能跟着过来
    setLive(null);
    setSessionsOpen(false); // 移动端选中后收起抽屉（菜单的开合由 ChatToolbar 跟着会话变化收掉）
    try {
      const [page, detail, ctxInfo] = await Promise.all([
        // 分页响应：只取最近 N 条（默认 500），太长的一次性全量返回既慢也没用。
        api.get<MessagePage>(`/api/session/${threadId}/messages`),
        api.get<{ model_name: string | null }>(`/api/session/${threadId}`),
        // 上下文预算事实：刷新页面后「早期对话已折叠」这条提示同样要能显示出来
        // （它不是一次性的 SSE 事件，而是一个持续为真的状态）。
        api
          .get<SessionContext>(`/api/session/${threadId}/context`)
          .catch(() => ({ trimmed: 0, kept: 0, budget: 0 }) as SessionContext),
      ]);
      if (seq !== selectSeqRef.current) return; // 已切到别的会话：这份旧历史整包作废
      setMessages(page.messages);
      // 被截断时要如实说明：否则用户以为看到的是全部历史（审查报告 P2）。
      setHistoryTruncated(page.truncated ? page.total - page.messages.length : 0);
      seenTotalRef.current = page.total; // 记账：别处的写入靠这个数与探针比对
      setSessionModel(detail.model_name);
      // 生成契约把这几个数字放宽成 number | null（样本证明不了"永远有值"）：
      // 读不到就按 0 —— 0 正是"没裁过 / 没预算"的既有语义，不发明第三种状态。
      const trimmed = ctxInfo.trimmed ?? 0;
      setTrim(trimmed > 0 ? { dropped: trimmed, kept: ctxInfo.kept ?? 0 } : null);
      setCtxBudget(ctxInfo.budget ?? 0);
      setStatus("");
    } catch (e) {
      setStatus(`加载历史失败：${describeError(e)}`, "warn");
    }
  }

  async function newSession() {
    if (sendingRef.current) return;
    await createSession();
  }

  // 深链打开会话：收件箱「打开对话并回复」（将来桌宠壳的系统通知点击也走这一个入口）。
  // 放在 selectSession 之后，是因为它要复用同一条载入路径（历史 / 角色 / 模型 / 上下文预算）。
  useEffect(() => {
    if (!deepThread) return;
    if (deepThread === sessionId) {
      onDeepThreadUsed?.();
      return;
    }
    if (sendingRef.current) {
      // 生成中切会话会被 selectSession 挡下（防半截回答串台）。与其"点了没反应"，说清原因。
      setStatus("这条回答还没生成完，等它结束再点一次就切过去", "warn");
      onDeepThreadUsed?.();
      return;
    }
    void selectSession(deepThread);
    onDeepThreadUsed?.();
    inputRef.current?.focus(); // 跳进来的目的是回话：光标直接落在输入框
  }, [deepThread, sessionId]); // eslint-disable-line react-hooks/exhaustive-deps

  /** 创建会话；上一次那条**一个字的对话都没写过、且角色还在**的空白会话 → 直接打开它，
   *  不堆叠空会话。角色是可选的：不指定即用默认角色（内置「通用助手」），之后随时在功能行切换。
   *  返回可用的 thread_id（新建或复用的），失败返回 null。
   *
   *  ⚠ 从前这段的注释写着"无标题 = 空白"，而代码读的是后端旗标 `is_blank` —— 那句是旧实现
   *  的遗言（`SessionSidebar.tsx` 头部记着"靠有没有标题判会被骗"这条已经修过的理由）。
   *  注释与代码各说一件事就是本轮在清的那类债，顺手改成与代码一致。
   */
  async function createSession(): Promise<string | null> {
    // thread_id 是寻址键；生成契约放宽成 string | null 后，没带 id 的行**不是**可复用的
    // 空白会话（点不开也删不掉）—— 条件里一并滤掉，走新建那条路。
    // `role_gone` 那一格是 2026-11-04 真机冒烟红的根因：一条 `is_blank` 但指向**已删角色**
    // 的行两样都占 —— 空白 ⇒ 被这里自动复用；角色没了 ⇒ 它发不出第一条消息
    // （`POST /api/chat` 必 404，`_turn_state` 里 `role_cards.get()`）。用户看到的是"全新
    // 浏览器里第一条消息永远发不出去"，而这条会话在侧栏**根本看不见**（列表只列非空白的），
    // 所以既点不到也删不掉。库里那个现场 `s_177eb77300d3`。
    // 判据取后端旗标而不是在这里看 `role_name == null` 猜：同一个"角色还在不在"的问题
    // 不该有两处回答（`features/reachout/inbox.py` 与 `storage/threads` 的线程 id 形状
    // 是同一条纪律的两半）。`null`（老后端没这格）按"没删"处理 —— 不因此拦住复用，
    // 免得把一次降级读数变成新的行为变化。
    const empty = sessions.find(
      (s): s is ThreadRow & { thread_id: string } =>
        Boolean(s.is_blank && !s.is_proactive && !s.role_gone && s.thread_id),
    );

    if (empty) {
      setStatus("上一次的对话还是空白，已直接为你打开");
      if (sessionId !== empty.thread_id) await selectSession(empty.thread_id, { force: true });
      return empty.thread_id;
    }
    try {
      const s = await api.post<ThreadRow>("/api/session", {});
      // **先让在途的 `selectSession` 作废，再换 id**。从前这里没有这一步：慢到的那份旧响应
      // 回来时 `seq` 与 `selectSeqRef.current` 还相等（新建这条路从没递增过它），于是
      // 上一条会话的历史 / 模型 / 折叠计数被整包盖到这条刚建好的空会话上 —— 用户看到的是
      // "新会话里冒出别人那段对话"。
      // 不走 `selectSession` 而是就地清，是因为建会话常发生在 `send()` 里：那一下**不该收菜单**
      // （`ChatToolbar` 的 `selectionNonce` 注释写着这条口径），而 `selectSession` 会自增它。
      ++selectSeqRef.current;
      resetSessionView(s.thread_id); // 三处共用的最小清理：换 id、清消息、折叠计数归零
      clearSelection();
      setLive(null);
      liveRef.current = null;
      setTrim(null); // 新会话没有历史，也就谈不上"折叠"
      // 这三格跟着会话走，而这条路径没经过 `selectSession`：不在这里归零的话，上一条会话的
      // 模型覆盖、上下文预算、探针记账会原样留在新会话上（探针会把"别处写了字"判反）。
      setSessionModel(null);
      setCtxBudget(0);
      seenTotalRef.current = 0;
      setStatus("");
      await refreshSessions();
      return s.thread_id;
    } catch (e) {
      setStatus(`临时话题创建失败：${describeError(e)}`, "warn");
      return null;
    }
  }

  /** 拿到一个会话 id：已选就用，没有就先建一个（默认角色 = 通用助手）。
   *  让「进入时就能选角色/模型」成为可能 —— 选中即开会话，不用先点「＋ 开一个临时话题」。 */
  async function ensureSession(): Promise<string | null> {
    if (sessionId) return sessionId;
    return createSession();
  }

  /**
   * 打开**那个角色的固定线**（`s_proactive_<role>`）：不存在就幂等 ensure 出来。
   * 这是"选角色"与侧栏「她们」那一栏共用的唯一入口 —— 两处各写一遍就会有一处忘了 ensure。
   *
   * 为什么不再用"把当前线程改挂到另一个角色名下"（旧写法，`PATCH role_id`）：一条线程的
   * 历史只属于一个说话人。旧实现把"历史保留"当卖点，实际是把她的话和别人的话混进同一份
   * 上下文 —— 模型下一轮读到的是前一个角色说的句子，而记忆按新角色写，两头都错。
   * 现在控制台、桌宠、收件箱点条目，三个入口落的是同一条线（用户 09-26："这应该是一起的啊"）。
   *
   * **这一轮还在跑就不切**：切线程会把 live 气泡清掉，那一轮在屏幕上就什么都没有了
   *（库里其实有），那是"话丢了"的错觉，不该由一次换人制造。
   */
  async function openLane(roleId: string): Promise<string | null> {
    if (sendingRef.current) {
      setStatus("这一轮还在跑 —— 先按「停止」或等这一轮说完再换人", "warn");
      return null;
    }
    try {
      const ensured = await api.post<{ thread_id: string }>("/api/session/proactive", {
        role_id: roleId,
      });
      await selectSession(ensured.thread_id);
      await refreshSessions();
      return ensured.thread_id;
    } catch (e) {
      setStatus(`打开那条主动会话失败：${describeError(e)}`, "warn");
      return null;
    }
  }

  async function switchRole(roleId: string) {
    const name = roles.find((r) => r.role_id === roleId)?.role_name || roleId;
    const tid = await openLane(roleId);
    if (tid) setStatus(`已切到${name}那条对话（原来那条留在左侧）`, "ok");
  }

  /**
   * 清空她这条线的消息，**线程留着**。固定栏只给清空、不给删除（用户 09-26 拍的）：
   * 删线程会让收件箱里那些行的跳转目标变空（§7.2.2 那张表就是为这件事写的），
   * 而"清空"抹掉的只是这段对话本身 —— 她的角色、她的记忆、她哪天找过你都照旧。
   */
  async function clearLane(threadId: string, name: string) {
    const ok = await confirm({
      title: `清空与${name}的对话？`,
      body: `这条对话的消息会全部删除，不可恢复。${name} 的角色卡、记忆与收件箱记录都不动，`
        + "哪天主动找过你那些记录也不动。",
      confirmText: "清空",
      danger: true,
    });
    if (!ok) return;
    try {
      const page = await api.get<MessagePage>(`/api/session/${threadId}/messages`);
      const ids = page.messages
        .map((m) => m.id)
        .filter((x): x is string => typeof x === "string" && x !== "");
      if (!ids.length) {
        setStatus("这条对话本来就是空的", "ok");
        return;
      }
      const r = await api.post<{ deleted: number }>(
        `/api/session/${threadId}/messages/delete`,
        { message_ids: ids },
      );
      setStatus(`已清空（删掉 ${r.deleted} 条消息）`, "ok");
      if (sessionId === threadId) await selectSession(threadId);
      await refreshSessions();
    } catch (e) {
      setStatus(`清空失败：${describeError(e)}`, "warn");
    }
  }

  /**
   * 批量删临时话题：**逐条走已有的 `DELETE /api/session/{tid}`**，不新开后端口子。
   * 那条路径已经把该做的事做了（checkpoint 一起清、按《主动消息与记忆设计稿》§7.2.2 留下
   * 收件箱那几行、进审计），批量只是省用户的手，不该顺手换一套语义。
   */
  async function deleteTemporaries(ids: string[]) {
    if (!ids.length) return;
    const ok = await confirm({
      title: `删除 ${ids.length} 个临时话题？`,
      body: "这些对话及其全部消息会被永久删除，不可恢复。「角色」那一栏里每个角色的固定对话"
        + "不在这批里，删不到。",
      confirmText: "删除",
      danger: true,
    });
    if (!ok) return;
    let done = 0;
    const failed: string[] = [];
    for (const id of ids) {
      try {
        await api.del(`/api/session/${id}`);
        done += 1;
      } catch {
        failed.push(id);
      }
    }
    setStatus(
      failed.length ? `删了 ${done} 条，${failed.length} 条没删掉` : `已删除 ${done} 个临时话题`,
      failed.length ? "warn" : "ok",
    );
    // 正在看的那条被删掉了：清空对话区，别把屏幕上还留着的历史当成它还存在于库里
    if (sessionId && ids.includes(sessionId)) {
      resetSessionView();
    }
    setTempPick(null);
    await refreshSessions();
  }

  async function doDelete(threadId: string) {
    try {
      await api.del(`/api/session/${threadId}`);
      if (sessionId === threadId) {
        resetSessionView();
      }
      await refreshSessions();
    } catch (e) {
      setStatus(`删除失败：${describeError(e)}`, "warn");
    }
  }

  // 按轮分组（用户提问 → 过程步骤 → 最终回答）：切分逻辑在 lib/turns（与后端同规则）。
  // memo：数百条历史时每个 token 都会触发渲染，重跑切分是纯浪费（审查报告 P2）。
  const turns = useMemo(() => buildTurns(messages), [messages]);

  // ---- 给 TurnRow 的**稳定**回调（R1031-31）-----------------------------------------
  //
  // 为什么这一组要存在：TurnRow 现在是 memo 的，而 memo 比的是 **props 身份**。从前的
  // 写法在 map 里给每行塞内联闭包（`() => toggleSelect(selectId)` 等），每一次父组件
  // 重渲都产出**全新**的函数对象 ⇒ memo 永远判定"props 变了"⇒ 历史那几百行每收到
  // 一个 token 就重渲一遍。实测（`src/bench/streaming.bench.test.tsx`，2026-10-31）：
  // 每提交耗时随历史长度**线性涨**（10 轮 1.79ms vs 200 轮 11.51ms，比值 6.4×），
  // 500 轮（后端硬顶）外推约 26.9ms/提交 ⇒ 一句话的纯渲染开销上到秒级。
  //
  // 修法不是"给 memo 加例外"，而是**把数据从闭包里拿出来当参数**：回调本身在页面级
  // 只创建一次（身份稳定），每行要用的东西（selectId / turn / key）由行内自己带上。
  // 这样 memo 才真的拦得住 —— 而"拦得住"是可以用上面那个基准量出来的。

  /** 勾选这一轮：勾选位是一问一答共用的（后端也按整轮删），所以传的是那一轮的用户 id。 */
  const onToggleSelect = useCallback(
    (selectId: string) => {
      toggleSelect(selectId);
    },
    [toggleSelect],
  );

  const onStartEdit = useCallback((id: string, text: string, image?: string) => {
    setEditing({ id, text, image });
  }, []);

  const onEditChange = useCallback((text: string) => {
    setEditing((cur) => (cur ? { ...cur, text } : cur));
  }, []);

  const onEditCancel = useCallback(() => setEditing(null), []);

  /** 保存编辑 = 从该条重新生成（与「重新生成」同一条通道）。 */
  const onSaveEdit = useCallback(() => {
    void saveEditRef.current();
  }, []);

  /** 复制这一轮的回答：文本与轮 key 由行内带上来（否则每行都要一个新闭包）。 */
  const onCopy = useCallback((text: string, key: string) => {
    if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current);
    navigator.clipboard
      ?.writeText(text)
      .then(() => {
        setCopiedKey(key);
        copiedTimerRef.current = setTimeout(
          () => setCopiedKey((c) => (c === key ? null : c)),
          1500,
        );
      })
      .catch(() => setStatus("复制没成功：剪贴板被拦了", "warn"));
  }, [setStatus]);

  useEffect(() => () => {
    if (copiedTimerRef.current) clearTimeout(copiedTimerRef.current);
  }, []);

  /** 重新生成这一轮：丢弃该回答及其后的历史，用触发本轮的用户消息原样重问。 */
  const onRegenerate = useCallback(
    (turn: BuiltTurn<MessageRow>) => {
      const uid = turn.user?.id;
      const content = turn.user?.content ?? "";
      if (!uid || busyRef.current || (!content && !turn.user?.image)) return;
      // 多模态：原消息带图时随重问一起保图（重新生成保留上下文完整性，2026-09-18）
      void saveEditRef.current(uid, content, turn.user?.image ?? null);
    },
    [],
  );

  // 上下文使用率：已用字符按当前消息估算（展示口径，随消息实时更新），上限来自后端配置。
    const ctxUsed = useMemo(
    () =>
      messages.reduce((n, m) => n + (m.content?.length ?? 0) + (m.reasoning?.length ?? 0), 0),
    [messages],
  );
  const ctxPct = ctxBudget > 0 ? Math.min(100, Math.round((ctxUsed / ctxBudget) * 100)) : 0;

  /** 增强提示词：一次纯改写模型调用，结果替换草稿（紧凑 IDE 式）。 */
  async function enhance() {
    const draft = input.trim();
    if (!draft || busy || enhancing) return;
    setEnhancing(true);
    try {
      const r = await api.enhancePrompt(draft);
      setInput(r.text);
    } catch (e) {
      setStatus(`增强提示词失败：${describeError(e)}`, "warn");
    } finally {
      setEnhancing(false);
    }
  }

  /**
   * 提取精华：把**这段对话**抽成该角色的记忆条目（一次真模型调用，用户点才跑）。
   *
   * 结果只说条数与成本，不把抽出来的事实复读一遍 —— 那是模型对用户的理解，界面上要看的
   * 地方是记忆卡（那里还能逐条钉住/删除）。记忆总闸关着时后端回 400，文案里带着"去哪开"。
   */
  async function distillNow() {
    if (!sessionId || busy || distilling) return;
    setDistilling(true);
    try {
      const { report } = await api.distillSession(sessionId);
      const parts = [
        report.added && `新增 ${report.added} 条`,
        report.updated && `更新 ${report.updated} 条`,
        report.skipped && `${report.skipped} 条没读懂，没有写入`,
      ].filter(Boolean);
      const cost = report.tokens ? ` · 花掉 ${report.tokens} 个 token` : "";
      // 像重复的只**报数**、不自动合并：字面度量分不清"换个说法"与"换个值"（实测
      // 「住在上海」与「住在苏州」比两条真同义还像），所以合并留在记忆卡的「整理记忆」里。
      const hint = report.similar
        ? `（另有 ${report.similar} 条字面上看着像同一件事，可在记忆卡点「整理记忆」核对合并）`
        : "";
      if (parts.length) setStatus(`已提取进${roleLabel}的记忆：${parts.join("、")}${cost}${hint}`);
      else setStatus(report.detail || "这段对话里没有值得新记的事实。", "info");
    } catch (e) {
      setStatus(`提取失败：${describeError(e)}`, "warn");
    } finally {
      setDistilling(false);
    }
  }

  async function send(preset?: string) {
    const text = (preset ?? input).trim();
    if ((!text && !pendingImage) || sendingRef.current) return;
    sendingRef.current = true;
    setBusy(true);
    setInput("");
    const image = pendingImage;
    setPendingImage(null);
    // 没有会话就先建一个（角色可选，用默认）；用局部 tid 而非 state（setState 异步）
    let tid = sessionId;
    if (!tid) {
      tid = await createSession();
      if (!tid) {
        // 建会话失败：把刚清掉的草稿放回输入框 —— 那是用户打的字，不该被一次失败吞掉。
        setInput(text);
        if (image) setPendingImage(image);
        sendingRef.current = false;
        setBusy(false);
        return;
      }
    }
    setMessages((m) => [...m, { role: "user", content: text || "（图片）", ...(image ? { image } : {}) }]);
    // 在控制台开口回话 = 她那些主动开口"我看见了"（用户 09-23 定的口径）。桌宠面板、点气泡、
    // 抽屉里点任意一条早就都走这一条了，只有这一处漏接 —— 漏的症状是"我明明在回话，
    // 铃铛上别的角色还在闪"。清失败不碍这一轮：红点没清是可恢复的小毛病，答不回来才是大事。
    void api.markAllReachoutsRead().catch(() => undefined);
    const controller = startBubble(tid);
    let aborted = false;
    try {
      await streamChat(tid, text, onEvent, controller.signal, image);
      aborted = controller.signal.aborted;
      // 流结束：checkpoint 是唯一真相，回放覆盖乐观状态（中断时同样回放，拿到已生成的部分）
      try {
        await reloadMessages(tid);
      } catch {
        /* 会话已被删等极端情况：保留现有气泡 */
      }
    } catch (e) {
      // 兜底：`streamChat` 正常不抛（错误都走 onEvent 的 error 帧），但若归约里 onEvent
      // 自身抛错，异常会从这里冲出。落一条可读的话，别让 send() 变成一个未处理的拒绝。
      errorRef.current ||= (e as Error).message || "对话流异常中断";
    } finally {
      // 收尾必须**无条件执行**。从前这几行跟在 `await streamChat` 之后却没有 try/finally：
      // 一旦那条 await 抛出（`onEvent` 归约里 applyMeta 出错时，`postSse` 的 catch 会再调一次
      // onEvent 发 error 帧、若又抛就冲出整条流），整段收尾被跳过 —— 症状是气泡永远停在
      // 「思考中…」、`sendingRef` 卡在 true，用户再也发不出下一条（正是 PetPage 注释记过的
      // "气泡一辈子不消失"那一类缺陷，这里补齐）。
      abortRef.current = null;
      setLive(null);
      liveRef.current = null;
      // 出错必须让用户看到：气泡被回放替换后，挂在气泡上的错误文案会一起消失。
      if (errorRef.current) {
        setStatus(`回答中断：${errorRef.current}`, "warn");
        errorRef.current = "";
      }
      sendingRef.current = false;
      setBusy(false);
    }
    if (aborted) setStatus("已停止生成（已生成的内容已保留）", "warn");
    await refreshSessions();
  }

  // 停止生成（abortRef.current?.abort()）与流式生命周期一并由 hooks/useChatStream 的 stop() 提供。

  const { uploading, handleUpload } = useUploadFlow({
    sessionId,
    ensureSession: createSession,
    reloadMessages: async (tid) => {
      // 上传期间允许切会话（不像发送那样被 sendingRef 挡住），所以收尾回读前先比对：
      // 目标会话已不是当前屏幕上的那条，就不许把它的历史整屏写进来（旧响应盖新会话）。
      if (tid !== activeSessionRef.current) return;
      try {
        await reloadMessages(tid);
      } catch {
        /* 会话可能已被删除 */
      }
    },
    onStatus: setStatus,
  });

  /** 编辑保存 = 从该条重新生成：SSE 与普通对话完全一致，结束后回放刷新历史。
   *  override* 供「重新生成」按钮复用同一通道（不经过编辑表单）。 */
  async function saveEdit(overrideId?: string, overrideText?: string, overrideImage?: string | null) {
    // override：直接指定要重新生成的用户消息（消息行「重新生成」按钮复用同一通道）
    const mid = overrideId ?? editingRef.current?.id;
    const content = (overrideText ?? editingRef.current?.text ?? "").trim();
    if (!mid || !sessionId || sendingRef.current) return;
    const image = overrideImage ?? editingRef.current?.image ?? null;
    if (!content && !image) return;
    sendingRef.current = true;
    setBusy(true);
    const controller = startBubble(sessionId);
    setEditing(null);
    try {
      await streamEdit(sessionId, mid, content, onEvent, controller.signal, image);
    } catch (e) {
      // 与 `send()` 同一条兜底：归约里 onEvent 抛错时别让 saveEdit 变成未处理拒绝。
      errorRef.current ||= (e as Error).message || "重新生成异常中断";
    } finally {
      // 与 `send()` 同一条收尾纪律：`await streamEdit` 抛出也不能把气泡留在「思考中…」。
      setLive(null);
      liveRef.current = null;
      if (errorRef.current) {
        setStatus(`重新生成失败：${errorRef.current}`, "warn");
        errorRef.current = "";
      }
      sendingRef.current = false;
      setBusy(false);
    }
    if (sessionId) {
      try {
        await reloadMessages(sessionId);
      } catch {
        /* 会话可能已删除 */
      }
    }
  }

  /** `saveEdit` 的活引用版：给需要**稳定身份**的调用方用（R1031-31）。
   *
   * 为什么要活引用：`saveEdit` 读 `editing`（当前正在编辑的那条）与 `sessionId`，
   * 这两个值每轮都在变；若把它包成 `useCallback` 并把这两个值列进依赖，函数身份
   * 就跟着变 —— 每行 TurnRow 的 memo 又被打穿。用 ref 读"当下那一份"，回调本身
   * 只创建一次，语义不变（读的一定是**调用那一刻**的值，不是创建那一刻的）。
   *
   * 赋值放在 **effect** 里而不是渲染里：渲染期改 ref 是 React 明令禁止的
   * （react-hooks/refs 尺子会判红，理由是渲染可能被丢弃/重放，副作用不该在那儿发生）。
   * 代价是"本次渲染后、effect 跑前"这一小段里 ref 还是上一版 —— 那段窗口里没有
   * 用户交互（effect 在同一次提交后立刻跑），所以读到的仍是"当下那一份"。 */
  const saveEditRef = useRef(saveEdit);
  useEffect(() => {
    saveEditRef.current = saveEdit;
  });

  /** 删除所选（后端按整轮扩展并写审计语义上的不可恢复操作）。 */
  async function deleteSelected() {
    if (!sessionId || selected.length === 0) return;
    try {
      await api.post<{ deleted: number }>(`/api/session/${sessionId}/messages/delete`, {
        message_ids: selected,
      });
      setSelected([]);
      setSelectMode(false);
      setStatus(`已删除所选对话`, "ok");
      await reloadMessages(sessionId);
    } catch (e) {
      setStatus(`删除失败：${describeError(e)}`, "warn");
    }
  }

  /** 切本对话的模型覆盖。返回**是否换成**：没换成时那一侧菜单要保持打开，让失败看得见。 */
  async function switchModel(name: string | null): Promise<boolean> {
    const tid = await ensureSession();
    if (!tid) return false;
    try {
      await api.patch(`/api/session/${tid}`, { model_name: name });
      setSessionModel(name);
      setStatus(
        name ? `本对话已切换模型 → ${name}（下一轮生效）` : "已清除本对话的模型覆盖（下一轮生效）",
        "ok",
      );
      await refreshSessions();
      return true;
    } catch (e) {
      setStatus(`切换模型失败：${describeError(e)}`, "warn");
      return false;
    }
  }

  const current = sessions.find((s) => s.thread_id === sessionId);
  // 进入时还没有会话：角色下拉默认停在「通用助手」，让用户一眼看到默认角色且可直接选。
  const defaultRoleId =
    roles.find((r) => r.role_id === "general_assistant")?.role_id || roles[0]?.role_id || "";
  const displayRole = currentRole || defaultRoleId;
  // 提取精华的归属说明：写进的是**这个角色**的记忆桶，所以提示里要念出它的名字。
  const roleLabel =
    roles.find((r) => r.role_id === (current?.role_id || displayRole))?.role_name || "当前角色";
  // 空白态的开场白 = 当前角色人设的第一行（去掉 Markdown 标题与列表符号）。
  // 为什么用它：空白页现在是"说明书"，换成角色自己的第一句话才是"她在等你"——
  // 角色化产品的第一眼该看见人，不是说明（2026-10-25 玻璃重设计）。
  const roleGreeting = (() => {
    const role = roles.find((r) => r.role_id === (current?.role_id || displayRole));
    const first = (role?.system_prompt || "")
      .split("\n")
      .map((l) => l.trim())
      .find(Boolean);
    return first ? first.replace(/^#+\s*/, "").replace(/^[-*]\s*/, "").slice(0, 120) : "";
  })();
  // 当前角色写进共享 store：强调色（雾底/侧栏块/气泡签）跟着它走（2026-10-25 玻璃重设计）。
  const activeRoleId = current?.role_id || displayRole;
  const activeRole = roles.find((r) => r.role_id === activeRoleId);
  useEffect(() => {
    if (activeRoleId) {
      publishCurrentRole(activeRoleId, activeRole?.role_name || activeRoleId, activeRole?.accent);
    }
  }, [activeRoleId, activeRole?.role_name, activeRole?.accent]);

  async function renameSession() {
    const title = titleDraft.trim();
    setEditingTitle(false);
    if (!sessionId || !title) return;
    try {
      await api.patch(`/api/session/${sessionId}`, { title });
      setStatus("已重命名", "ok");
      await refreshSessions();
    } catch (e) {
      setStatus(`重命名失败：${describeError(e)}`, "warn");
    }
  }

  return (
    <div className="relative flex h-full">
      <SessionSidebar
        roles={roles}
        sessions={sessions}
        unreadByRole={unreadByRole}
        sessionId={sessionId}
        busy={busy}
        sessionsOpen={sessionsOpen}
        onCloseDrawer={() => setSessionsOpen(false)}
        tempPick={tempPick}
        setTempPick={setTempPick}
        onNewSession={() => {
          if (sendingRef.current) {
            setStatus("这一轮还没生成完 —— 先按「停止」或等它说完再开新话题", "warn");
            return;
          }
          void newSession();
        }}
        onOpenLane={(roleId) => void openLane(roleId)}
        onSelectSession={(threadId) => {
          if (sendingRef.current) {
            setStatus("这一轮还没生成完 —— 先按「停止」或等它说完再切会话", "warn");
            return;
          }
          void selectSession(threadId);
        }}
        onClearLane={(threadId, name) => void clearLane(threadId, name)}
        onDeleteOne={(threadId) => void doDelete(threadId)}
        onDeleteMany={(ids) => void deleteTemporaries(ids)}
      />

      {/* 对话区 */}
      <section className="flex min-w-0 flex-1 flex-col">
        {modelNotice && (
          <Notice className="mx-4 mt-3" tone="warn">
            {modelNotice}
          </Notice>
        )}
        <header className="glass border-b border-white/40 px-5 py-3">
          {editingTitle && current ? (
            <div className="flex items-center gap-2">
              <input
                autoFocus
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.nativeEvent.isComposing) renameSession();
                  if (e.key === "Escape") setEditingTitle(false);
                }}
                maxLength={100}
                className="w-72 rounded-lg border border-blue-300 px-2.5 py-1 text-sm outline-none focus-visible:border-2"
              />
              <Button variant="primary" size="sm" type="button" className="px-2.5 py-1 text-xs" onClick={renameSession}>
                保存
              </Button>
              <Button variant="ghost" size="sm" type="button" className="px-2 py-1 text-xs" onClick={() => setEditingTitle(false)}>
                取消
              </Button>
            </div>
          ) : (
            <div className="group/title flex items-center gap-2">
              <Button
                variant="outline"
                type="button"
                className="px-2 py-0.5 md:hidden"
                aria-label="打开对话列表"
                title="打开对话列表"
                onClick={() => setSessionsOpen(true)}
              >
                {/* 文字职责在旁边的标题上：移动端 390px 实测「对话/对话」叠两行，
                    按钮只留图标语义（aria-label 已给屏幕阅读器）。 */}
                ☰
              </Button>
              <h2 className="truncate text-sm font-medium text-slate-900">
                {current ? current.title || "新对话" : "对话"}
              </h2>
              {current && (
                <button
                  type="button"
                  onClick={() => {
                    setTitleDraft(current.title || "");
                    setEditingTitle(true);
                  }}
                  className="rounded px-1.5 py-0.5 text-xs text-slate-300 opacity-0 transition-opacity hover:bg-slate-100 hover:text-slate-600 focus-visible:opacity-100 group-hover/title:opacity-100"
                  title="重命名对话"
                  aria-label="重命名对话"
                >
                  ✎
                </button>
              )}
              {/* 提取精华：输入是**这段对话**，所以按钮在对话页；记忆卡上那个是另一件事
                  （「整理记忆」，输入是已有条目）。两个按钮各自只需要自己那份输入。 */}
              {current && (
                <div className="ml-auto shrink-0">
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={distillNow}
                    disabled={busy || distilling || messages.length === 0}
                    disabledHint={
                      messages.length === 0
                        ? "先聊几句再提取"
                        : distilling
                          ? "正在提取（本地模型可能要几十秒）"
                          : "等这轮回答完再提取"
                    }
                    title={`把这段对话里关于你的事实抽进「${roleLabel}」的记忆（一次模型调用；逐条核对在「记忆」页签）`}
                  >
                    {distilling ? "提取中…" : "提取精华"}
                  </Button>
                </div>
              )}
            </div>
          )}
          <p className="mt-0.5 text-xs text-slate-400">
            {current
              ? `当前角色：${currentRole ? roles.find((r) => r.role_id === currentRole)?.role_name || currentRole : "默认"} · 切换角色会打开该角色自己的对话`
              : "新建或从左侧选择一个对话开始"}
          </p>
        </header>

        <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
          {!sessionId && messages.length === 0 && !live && (
            <div className="glass mx-auto mt-8 max-w-xl rounded-xl p-5">
              {/* 空白态是一句**邀请**，不是说明书（2026-10-25 玻璃重设计）：
                  角色名 + 它的口吻开场白（role 首行 system_prompt），下面才是操作提示。 */}
              <div className="flex items-center gap-2">
                <span
                  className="h-2.5 w-2.5 rounded-full"
                  style={{ background: "var(--accent)" }}
                  aria-hidden="true"
                />
                <h3 className="text-sm font-medium text-slate-800">
                  {roleLabel ? `和「${roleLabel}」开始` : "开始一次对话"}
                </h3>
              </div>
              <p className="mt-1.5 text-xs text-slate-500">
                {roleGreeting ||
                  "直接在下方输入即可（会自动创建对话），或点左上角「＋ 开一个临时话题」。"}
              </p>
              <ul className="mt-3 space-y-1.5 text-xs leading-relaxed text-slate-500">
                <li>· 传文件 / 图片会自动解析并入检索索引</li>
                <li>· 需要专业能力就切换角色 —— 每个角色只调自己白名单内的工具</li>
              </ul>
            </div>
          )}
          <div className="mx-auto flex max-w-3xl flex-col gap-6">
            {/* 按轮渲染（紧凑 IDE 式）：用户气泡 → 一个「过程」折叠面板（思考/工具同框）
                → 最终回答 + 操作行。逐条渲染会把一轮散成三个突兀的框（用户反馈）。 */}
            {turns.map((turn) => {
              // 勾选位：一问一答共用一个（后端也按整轮删），所以取用户那条优先。
              const selectId = turn.user?.id ?? turn.answer?.id ?? "";
              return (
                <TurnRow
                  key={turn.key}
                  turn={turn}
                  roleName={roleLabel}
                  busy={busy}
                  selectMode={selectMode}
                  checked={selectMode && !!selectId && selected.includes(selectId)}
                  editing={editing}
                  copied={copiedKey === turn.key}
                  onToggleSelect={onToggleSelect}
                  onStartEdit={onStartEdit}
                  onEditChange={onEditChange}
                  onEditCancel={onEditCancel}
                  onSaveEdit={onSaveEdit}
                  onRegenerate={onRegenerate}
                  onCopy={onCopy}
                />
              );
            })}
            {live && (
              <div className="w-full">
                {/* 角色签与回放同构（TurnRow 修正同轮）：流式这半句也要先有名字、
                    思考过程在名字之下 —— 从前 live 整块没有签，思考像挂在消息之外。 */}
                {roleLabel && (
                  <div className="mb-1 flex items-center gap-1.5">
                    <span
                      className="h-2 w-2 shrink-0 rounded-full"
                      style={{ background: "var(--accent)" }}
                      aria-hidden="true"
                    />
                    <span className="text-11 text-slate-500">{roleLabel}</span>
                  </div>
                )}
                <ThinkingPanel text={live.thinking} />
                {live.tools.length > 0 && (
                  <div className="mb-2 space-y-1.5">
                    {live.tools.map((t) => (
                      <ToolStepCard key={t.id} step={t} />
                    ))}
                  </div>
                )}
                <div className={live.streaming ? "caret" : ""}>
                  {live.text ? <MarkdownLazy text={live.text} /> : "思考中…"}
                </div>
                {/* 被叫停的半句在前台的那份：reload 接棒前它先顶上；reload 失败（会话被删等
                    极端情况）时它就是唯一的提示 —— 落库的标记靠回放，回放失败就没有了。 */}
                {live.stopped && (
                  <p className="mt-1 text-xs text-slate-400">{STOP_HINT}</p>
                )}
                {live.answeredBy && (
                  <p className="mt-1 text-xs text-amber-600 dark:text-amber-400">
                    {answeredByHint(live.answeredBy)}
                  </p>
                )}
              </div>
            )}
            {/* 别处（桌宠）那一轮**正在生成**的那半句（R26-38）。
                判据只有一个：后端的在飞登记非空。不在这扇窗自己流的时候才画 —— 那时
                `live` 已经承载同一段字了，两处都画就是重影。
                空串显的是"对方在说"而不是空白：那一段里唯一的事实就是有人在打字。 */}
            {!live && mirror !== null && (
              <div className="w-full" data-testid="inflight-mirror">
                <div className="caret">
                  {mirror ? <MarkdownLazy text={mirror} /> : "对方在说…"}
                </div>
                <p className="mt-1 text-xs text-slate-400">
                  正在生成 · 不是这里发起的
                </p>
              </div>
            )}
            {/* 「这一轮是被叫停的」不再挂在这份列表的尾部：它随半句一起落了 checkpoint
                （R26-13 尾），由回放按轮显示 —— 页面 state 里存一份一刷新就丢，而
                "跟着历史走"才是这句提示本来就该有的性质。 */}
          </div>
        </div>

        <div className="border-t border-slate-200 bg-surface p-4">
          {/* 多选删除：确认条出现时输入框让位，避免"边打字边误删" */}
          {selectMode && selected.length > 0 && (
            <div className="mx-auto mb-2 flex max-w-3xl items-center gap-2 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-3 py-2 text-xs text-amber-700 dark:text-amber-300">
              <span className="flex-1">
                已选 <b>{selected.length}</b> 条消息（勾选一侧会带上配对的问答）。删除不可恢复。
              </span>
              <Button
                variant="danger"
                size="sm"
                type="button"
                className="px-2.5 py-1"
                onClick={async () => {
                  if (await confirm({ title: "删除选中的消息？", body: `将删除 ${selected.length} 条消息（整轮），不可恢复。`, confirmText: "确认删除", danger: true })) deleteSelected();
                }}
              >
                删除所选
              </Button>
              <Button variant="ghost" size="sm" type="button" className="px-2 py-1" onClick={clearSelection}>
                退出选择
              </Button>
            </div>
          )}
          {selectMode && selected.length === 0 && (
            <div className="mx-auto mb-2 max-w-3xl rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-500">
              删除模式：勾选任意一问或一答，会自动带上配对的另一侧；选好后点右下「删除所选」。
            </div>
          )}
          {historyTruncated > 0 && (
            <div className="mx-auto mb-2 max-w-3xl rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-500">
              当前只显示这个对话的<b>最近 {messages.length} 条</b>消息
              （还有 {historyTruncated} 条更早的未加载）。
            </div>
          )}
          {/* 上下文预算提示（H3）：模型这轮只看到了最近 N 条历史。
              为什么值得占一行位置：不说的话，用户遇到"它怎么忘了我前面说的"时只会
              归因于"模型不行"，而实际原因是可解释、可预期的行为。措辞在 lib/stream.ts
              里与测试共用一份（describeTrim），避免界面文案与断言各说各话。 */}
          {trim && trim.dropped > 0 && (
            <div className="mx-auto mb-2 flex max-w-3xl items-start gap-2 rounded-lg border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-amber-900/20 px-3 py-2 text-xs leading-relaxed text-amber-700 dark:text-amber-300">
              <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400" />
              <span className="flex-1">{describeTrim(trim.dropped, trim.kept)}</span>
              <Button
                variant="ghost"
                type="button"
                className="shrink-0 px-1 text-amber-500 hover:bg-amber-100 dark:hover:bg-amber-900/40"
                title="知道了（下次仍会在需要时提示）"
                onClick={() => setTrim(null)}
              >
                知道了
              </Button>
            </div>
          )}
          {/* 输入框 + 附图 + 上下文使用率：components/chat/Composer（自适应高度与附图
              大小判据〔/api/health 现读〕都在那里）。发送/停止/增强仍然由页面执行 —— 它们要动会话与流。 */}
          <Composer
            input={input}
            setInput={setInput}
            busy={busy}
            enhancing={enhancing}
            pendingImage={pendingImage}
            setPendingImage={setPendingImage}
            ctxUsed={ctxUsed}
            ctxBudget={ctxBudget}
            ctxPct={ctxPct}
            droppedThisTurn={trim ? trim.dropped : null}
            inputRef={inputRef}
            hostRef={scrollRef}
            onSubmit={() => void send()}
            onStop={stop}
            onEnhance={() => void enhance()}
            onStatus={setStatus}
          />
          {/* 功能行（角色 / 模式 / 模型 / 上传 / 删除模式）—— 菜单开合与模型行的读写
              都在 components/chat/ChatToolbar 里，这里只给数据与回调。 */}
          <ChatToolbar
            roles={roles}
            currentRoleId={currentRole}
            displayRole={displayRole}
            unreadByRole={unreadByRole}
            sessionId={sessionId}
            selectionNonce={selectionNonce}
            busy={busy}
            uploading={uploading}
            selectMode={selectMode}
            sessionModel={sessionModel}
            onPickRole={switchRole}
            onSwitchModel={switchModel}
            onUpload={handleUpload}
            onToggleSelectMode={() => {
              // 进出删除模式都要清掉勾选：退出去再进来时，上一轮的勾选不该还留着。
              if (selectMode) clearSelection();
              else setSelectMode(true);
            }}
            onStatus={setStatus}
          />
        </div>
      </section>
    </div>
  );
}
