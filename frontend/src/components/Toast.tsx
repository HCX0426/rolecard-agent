import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

/** 状态提示的语气：成功=绿、告警=琥珀、中性=灰。 */
export type Tone = "info" | "ok" | "warn";

interface Toast {
  id: number;
  text: string;
  tone: Tone;
}

const LIFETIME_MS = 6000;

interface ToastApi {
  /** 当前所有可见 toast（仅供 ToastStack 内部渲染用）。 */
  toasts: Toast[];
  /** 弹一条 toast；空文本被忽略。tone 默认 info。 */
  push: (text: string, tone?: Tone) => void;
  /** 手动关掉某条（点击 toast 即触发）。 */
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

/**
 * 全局 toast 栈：挂在 App 根（见 App.tsx），整个应用（含所有 lazy 页）共享同一个栈，
 * 视口级 `fixed` 定位、不要求调用方容器 `relative`。
 *
 * 用法：任意组件 `const { push } = useToast();` 然后 `push("已保存", "ok")`。
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  // 每条 toast 的自动消失定时器：卸载时统一清掉。
  // 不清的话，Provider 卸载（路由切换 / 测试销毁 DOM）后定时器仍会回调 setToasts ——
  // 那时 `window` 可能已经不存在，抛出的是一句 `window is not defined` 的未捕获异常，
  // 而它来自一个早已消失的组件，读日志的人只会看到测试变红却找不到被测逻辑的问题。
  const timers = useRef(new Map<number, number>());

  useEffect(() => {
    const pending = timers.current;
    return () => {
      for (const handle of pending.values()) window.clearTimeout(handle);
      pending.clear();
    };
  }, []);

  const push = useCallback((text: string, tone: Tone = "info") => {
    if (!text) return;
    const id = Date.now() + Math.random();
    setToasts((ts) => [...ts, { id, text, tone }]);
    const handle = window.setTimeout(() => {
      timers.current.delete(id);
      setToasts((ts) => ts.filter((t) => t.id !== id));
    }, LIFETIME_MS);
    timers.current.set(id, handle);
  }, []);

  const dismiss = useCallback((id: number) => {
    const handle = timers.current.get(id);
    if (handle !== undefined) {
      window.clearTimeout(handle);
      timers.current.delete(id);
    }
    setToasts((ts) => ts.filter((t) => t.id !== id));
  }, []);

  return (
    <ToastContext.Provider value={{ toasts, push, dismiss }}>
      {children}
      <ToastStack toasts={toasts} onDismiss={dismiss} />
    </ToastContext.Provider>
  );
}

// 兜底：未挂载 Provider 时（如单测直接渲染子组件）返回 no-op，避免崩溃；
// 真实应用总在 App 根挂 ToastProvider（见 App.tsx），不会出现无意义静默。
const NOOP_TOAST: ToastApi = { toasts: [], push: () => {}, dismiss: () => {} };

/** 取全局 toast API；Provider 外返回 no-op（见上）。 */
export function useToast(): ToastApi {
  return useContext(ToastContext) ?? NOOP_TOAST;
}

// 修深色态下的对比冲突（这条缺陷最早由那份已归档的 UI 整改稿点名，编号不再挂在这里：
// 那份文档本身已作废，留着编号只会把人引向一份 superseded 的规划）。
// 原本 `text-slate-600` 两个 dark 段重复且末尾把
// 字色压成 slate-600（暗底上看不清），统一成单一 dark 段。
const TONE_CLS: Record<Tone, string> = {
  info: "border-slate-200 bg-surface text-slate-600",
  ok: "border-green-200 bg-green-50 dark:bg-green-900/30 text-green-700 dark:text-green-300",
  warn: "border-amber-200 bg-amber-50 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300",
};

export function ToastStack({
  toasts,
  onDismiss,
}: {
  toasts: Toast[];
  onDismiss?: (id: number) => void;
}) {
  if (toasts.length === 0) return null;
  // 视口级 fixed：不依赖调用方容器 relative，整站只在这里渲染一次。
  return (
    <div className="pointer-events-none fixed top-4 right-4 z-[60] flex w-80 flex-col gap-2">
      {toasts.map((t) => (
        <button
          key={t.id}
          onClick={() => onDismiss?.(t.id)}
          title="点击关闭"
          // 辅助技术也要听得见反馈：warn 用 alert/assertive，其余 polite（2026-10-30 交互审计）。
          role={t.tone === "warn" ? "alert" : "status"}
          aria-live={t.tone === "warn" ? "assertive" : "polite"}
          className={`pointer-events-auto rounded-xl border px-3 py-2 text-left text-xs leading-relaxed shadow-sm ${TONE_CLS[t.tone]}`}
        >
          {t.text}
        </button>
      ))}
    </div>
  );
}
