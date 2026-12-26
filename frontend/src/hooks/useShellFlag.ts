import { useEffect, useRef } from "react";

import { shellBridge, type ShellBridge } from "../lib/shell";

/**
 * 托盘那几面"页面只读"的旗子的唯一样板（`petContentVisible` / `petVoiceEnabled` /
 * `petPanelAutoHideMs`，2026-12-27 从 PetPage 抽）。
 *
 * 为什么要有这一条：同形状的 effect 从前抄了三遍，而防错身的知识每一遍都只写了一半 ——
 * 少写一条就是"托盘改了、页面没变"，而它在开发机上永远不复现（托盘与页面同一个人点）。
 * 这里统一四件事，每一件都有它守着的具体故障：
 *
 *   · **首值要 pull**：push 早于监听就是丢消息，页面会一直停在默认值上；
 *   · **问不到就保持默认**（`fallback`）：旧壳没这条通道、或 IPC 抛错，都不该变成报错 ——
 *     这是"新界面跑在旧壳里"的常态，不是故障；
 *   · **卸载后不再写**（`alive` 旗）：React 严格模式下挂载两次，晚到的 promise 会把值
 *     写进已经卸掉的实例；
 *   · **注销传 null**：留着旧 handler 会把上一次的 setState 也带上。
 *
 * 值同时写进 ref：调用方多半要在事件回调/定时器里读它（那里读不到当帧的 state），
 * 两处各写一遍就是"界面显示开着、实际按关着办事"的来源。
 */
export function useShellFlag<T>(
  pick: (bridge: ShellBridge) => {
    read: () => Promise<T>;
    subscribe: (handler: ((value: T) => void) | null) => void;
  } | null,
  accept: (raw: T) => T,
  fallback: T,
  /** 值变了要重渲染时传 `setState`；只给事件回调/定时器读的话不传。 */
  onValue?: (value: T) => void,
): { current: T } {
  const ref = useRef<T>(fallback);
  // `pick` / `accept` 每次渲染都是新函数，但 effect 只在挂载时跑一次（壳能力不会中途换）；
  // 经 ref 取最新的那个，避免调用方被迫包 useCallback 才能避免重复订阅。
  // **在 effect 里同步、不在渲染期写 ref**：渲染期写 ref 是并发模式下会被 React 判错的那类
  // 副作用（`react-hooks` 的 refs-during-render 规则直接报 error），而这里晚一帧无所谓 ——
  // 首值那个 promise 至少要到微任务之后才 resolve。
  const latest = useRef({ pick, accept, onValue });
  useEffect(() => {
    latest.current = { pick, accept, onValue };
  });

  useEffect(() => {
    const bridge = shellBridge();
    if (!bridge) return;
    const channel = latest.current.pick(bridge);
    if (!channel) return; // 旧壳没这条通道：保持默认，不做事
    let alive = true;
    const write = (raw: T) => {
      if (!alive) return;
      const value = latest.current.accept(raw);
      ref.current = value;
      latest.current.onValue?.(value);
    };
    void channel
      .read()
      .then(write)
      .catch(() => undefined); // 问不到 = 保持默认（`fallback`），不是故障
    channel.subscribe(write);
    return () => {
      alive = false;
      channel.subscribe(null);
    };
  }, []);

  return ref;
}
