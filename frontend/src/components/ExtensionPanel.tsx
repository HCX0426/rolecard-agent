// 「扩展」子页签（设置页）：本系统对外部世界的连接集中在这里。
//   ① MCP server 接入（架构计划 C·§6.1，operator 主动接入；仅 http）
//   ② 模型后端连通性自检（复用既有 POST /api/services/check）
// 对齐主流 AI-IDE 的 MCP 界面惯例：每 server 一行 + 交通灯状态 + 可展开看工具 + 表单/粘贴 JSON
// 两种接入。安全红线：这是 operator 动作，绝不暴露成 LLM 自助安装；URL 过 SSRF 边界（后端校验）；
// headers 只写不回读（后端掩码，编辑留空=保留）。
import { Button, Notice, Switch } from "../components/ui";
import { useCallback, useEffect, useState } from "react";
import {
  api,
  type ConnectivityResult,
  type McpServer,
  type McpServersView,
  type McpTestResult,
} from "../api";
import { useConfirm } from "../hooks/useConfirm";
import { describeError, failureStatus } from "../lib/errors";

/** 每行的连接态：交通灯 + 展开时显示的工具/错误。 */
type RowTest = { phase: "idle" } | { phase: "testing" } | { phase: "done"; result: McpTestResult };

interface Draft {
  id: string;
  display_name: string;
  url: string;
  headers: [string, string][];
  enabled: boolean;
}

const EMPTY: Draft = { id: "", display_name: "", url: "", headers: [], enabled: true };

function headersToMap(rows: [string, string][]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of rows) if (k.trim()) out[k.trim()] = v;
  return out;
}

function StatusDot({ test }: { test: RowTest }) {
  const map = {
    idle: { cls: "bg-slate-300", title: "未测试" },
    testing: { cls: "bg-amber-400 animate-pulse", title: "测试中…" },
  } as const;
  let cls: string = map.idle.cls;
  let title: string = map.idle.title;
  if (test.phase === "testing") {
    cls = map.testing.cls;
    title = map.testing.title;
  } else if (test.phase === "done") {
    cls = test.result.ok ? "bg-emerald-500" : "bg-red-500";
    title = test.result.ok
      ? `已连接 · ${test.result.tool_count} 个工具`
      : `失败：${test.result.error ?? "未知错误"}`;
  }
  return (
    <span
      role="img"
      aria-label={title}
      title={title}
      className={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ${cls}`}
    />
  );
}

export function ExtensionPanel() {
  const [servers, setServers] = useState<McpServer[]>([]);
  const [effective, setEffective] = useState(0);
  const [tests, setTests] = useState<Record<string, RowTest>>({});
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [status, setStatus] = useState<{ ok: boolean; msg: string } | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [loadErr, setLoadErr] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [form, setForm] = useState<Draft | null>(null); // null=收起；编辑时 form.id 锁定
  const [editingId, setEditingId] = useState<string | null>(null);
  const [headersTouched, setHeadersTouched] = useState(false);
  const [pasteOpen, setPasteOpen] = useState(false);
  const [pasteText, setPasteText] = useState("");
  const confirm = useConfirm();
  const [conn, setConn] = useState<ConnectivityResult | null>(null);
  const [connBusy, setConnBusy] = useState(false);

  /** 读服务器表。**返回是否读成功**：写操作之后要据此把"写成功、刷新失败"分开说 ——
   *  从前它把异常抛给调用方，于是 `await load()` 一失败就冲进写操作的 catch，
   *  把已经落库的保存报成"保存失败"，用户会再存一遍。 */
  const load = useCallback(async (): Promise<boolean> => {
    try {
      const v = await api.get<McpServersView>("/api/mcp/servers");
      setServers(v.servers ?? []);
      setEffective(v.effective_count ?? 0);
      setLoaded(true);
      return true;
    } catch (e) {
      setLoadErr(failureStatus("加载", e));
      return false;
    }
  }, []);

  useEffect(() => {
    // 失败原因已由 `load` 自己写进 `loadErr`（它不再抛）。
    void load();
  }, [load]);

  function retryLoad() {
    setLoadErr("");
    void load(); // 失败原因由 `load` 自己写进 `loadErr`
  }

  function openAdd() {
    setEditingId(null);
    setHeadersTouched(true);
    setForm({ ...EMPTY, headers: [] });
  }
  function openEdit(s: McpServer) {
    setEditingId(s.id);
    setHeadersTouched(false); // 默认保留原 headers
    setForm({ id: s.id ?? "", display_name: s.display_name ?? "", url: s.url ?? "", headers: [], enabled: s.enabled ?? false });
  }
  function closeForm() {
    setForm(null);
    setEditingId(null);
  }

  async function submit() {
    if (!form) return;
    setBusy("form");
    setStatus(null);
    try {
      let saved: McpServer;
      if (editingId) {
        const body: Record<string, unknown> = {
          display_name: form.display_name.trim() || editingId,
          url: form.url.trim(),
          enabled: form.enabled,
        };
        if (headersTouched) body.headers = headersToMap(form.headers); // 省略=保留
        saved = await api.patch<McpServer>(`/api/mcp/servers/${encodeURIComponent(editingId)}`, body);
      } else {
        saved = await api.post<McpServer>("/api/mcp/servers", {
          id: form.id.trim(),
          display_name: form.display_name.trim() || form.id.trim(),
          url: form.url.trim(),
          headers: headersToMap(form.headers),
          enabled: form.enabled,
        });
      }
      // 写成功但刷新失败要分开说：冲进下面的 catch 会让人以为没存上，再存一遍。
      const fresh = await load();
      closeForm();
      setStatus({
        ok: true,
        msg: `已保存并热生效；正在自动测试连接…${fresh ? "" : "（列表没刷新出来，见上方红条）"}`,
      });
      void test(saved); // 添加即自动测；连不上保留该行、交通灯标红
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("保存", e) });
    } finally {
      setBusy(null);
    }
  }

  async function toggle(s: McpServer) {
    setBusy(s.id);
    try {
      await api.patch(`/api/mcp/servers/${encodeURIComponent(s.id ?? "")}`, { enabled: !s.enabled });
      if (!(await load())) setStatus({ ok: true, msg: "开关已切换，但列表没刷新出来（见上方红条）" });
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("操作", e) });
    } finally {
      setBusy(null);
    }
  }

  async function test(s: McpServer) {
    const id = s.id ?? "";
    setTests((t) => ({ ...t, [id]: { phase: "testing" } }));
    setExpanded((e) => ({ ...e, [id]: true }));
    try {
      const r = await api.post<McpTestResult>(`/api/mcp/servers/${encodeURIComponent(id)}/test`);
      setTests((t) => ({ ...t, [id]: { phase: "done", result: r } }));
    } catch (e) {
      setTests((t) => ({
        ...t,
        [id]: { phase: "done", result: { id, ok: false, tool_count: 0, tools: [], error: describeError(e) } },
      }));
    }
  }

  async function remove(s: McpServer) {
    setBusy(s.id);
    try {
      await api.del(`/api/mcp/servers/${encodeURIComponent(s.id ?? "")}`);
      const fresh = await load();
      setStatus({
        ok: true,
        msg: fresh ? `已移除 ${s.display_name}。` : `已移除 ${s.display_name}，但列表没刷新出来（见上方红条）`,
      });
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("删除", e) });
    } finally {
      setBusy(null);
    }
  }

  /** 粘贴 mcp.json 片段批量接入：兼容 {mcpServers:{...}} 与扁平 {id:{url,headers}} 两种形状。 */
  async function submitPaste() {
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(pasteText) as Record<string, unknown>;
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("JSON 解析", e) });
      return;
    }
    const map = (parsed.mcpServers ?? parsed) as Record<string, { url?: string; headers?: Record<string, string>; name?: string }>;
    const entries = Object.entries(map).filter(([, cfg]) => cfg && typeof cfg === "object" && cfg.url);
    if (!entries.length) {
      setStatus({ ok: false, msg: "没解析到带 url 的 MCP server（支持 {mcpServers:{id:{url,headers}}} 或扁平结构）。" });
      return;
    }
    setBusy("paste");
    const errs: string[] = [];
    const failed: [string, (typeof entries)[number][1]][] = [];
    let n = 0;
    try {
      for (const [id, cfg] of entries) {
        try {
          await api.post("/api/mcp/servers", {
            id,
            display_name: cfg.name || id,
            url: cfg.url as string,
            headers: cfg.headers || {},
            enabled: true,
          });
          n += 1;
        } catch (e) {
          errs.push(`${id}: ${describeError(e)}`);
          failed.push([id, cfg]);
        }
      }
      await load();
    } catch (e) {
      setStatus({ ok: false, msg: `批量接入中断：${describeError(e)}` });
      return;
    } finally {
      setBusy(null);
    }
    if (failed.length > 0) {
      // 失败条目留在文本框里可重试；成功的已经从列表消失，不重复提交。
      setPasteOpen(true);
      setPasteText(JSON.stringify({ mcpServers: Object.fromEntries(failed) }, null, 2));
    } else {
      setPasteOpen(false);
      setPasteText("");
    }
    setStatus(
      errs.length
        ? { ok: n > 0, msg: `接入 ${n} 个，${errs.length} 个失败 —— ${errs.join("; ")}` }
        : { ok: true, msg: `已接入 ${n} 个 MCP server 并热生效。` },
    );
  }

  async function runCheck() {
    setConnBusy(true);
    setStatus(null);
    try {
      setConn(await api.post<ConnectivityResult>("/api/services/check"));
    } catch (e) {
      setStatus({ ok: false, msg: failureStatus("检测", e) });
    } finally {
      setConnBusy(false);
    }
  }

  if (!loaded) {
    if (loadErr) {
      return (
        <div className="mt-6 space-y-3">
          <Notice tone="error">{loadErr}</Notice>
          <Button variant="outline" size="sm" onClick={retryLoad}>
            重试
          </Button>
        </div>
      );
    }
    return <p className="text-sm text-slate-500">加载中…</p>;
  }

  return (
    <div className="mt-6 flex flex-col gap-6">
      {status && (
        <p
          className={`rounded-lg px-3 py-2 text-xs ${
            status.ok
              ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300"
              : "bg-red-50 text-red-600 dark:bg-red-900/30 dark:text-red-400"
          }`}
        >
          {status.msg}
        </p>
      )}

      {/* ---- ① MCP server 接入 ---- */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <div className="flex items-baseline gap-2">
            <h3 className="text-sm font-medium text-slate-900">MCP 工具接入</h3>
            <span className="text-11 text-slate-400">
              仅 http；接入后需在角色卡白名单授权该工具，角色才可见
            </span>
          </div>
          <div className="flex gap-1.5">
            <button
              onClick={() => setPasteOpen((v) => !v)}
              className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:border-blue-300 hover:text-blue-600"
            >
              {pasteOpen ? "收起" : "粘贴 JSON"}
            </button>
            <Button variant="primary" onClick={openAdd}
              className="rounded-lg px-2.5 py-1 text-xs hover:bg-blue-700">
              ＋ 接入 MCP server
            </Button>
          </div>
        </div>

        {pasteOpen && (
          <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 dark:border-blue-800 dark:bg-blue-900/20">
            <textarea
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
              aria-label="粘贴 MCP server JSON"
              placeholder={'{\n  "mcpServers": {\n    "my-tools": { "url": "https://example.com/mcp", "headers": { "Authorization": "***" } }\n  }\n}'}
              className="h-28 w-full rounded border border-slate-200 bg-surface p-2 font-mono text-xs"
            />
            <Button variant="primary" disabled={busy === "paste" || !pasteText.trim()} onClick={submitPaste}
              className="mt-2 rounded px-3 py-1 text-xs hover:bg-blue-700 disabled:opacity-50">
              {busy === "paste" ? "接入中…" : "从 JSON 接入"}
            </Button>
          </div>
        )}

        {form && (
          <div className="rounded-lg border border-blue-200 bg-blue-50 p-3 dark:border-blue-800 dark:bg-blue-900/20">
            <div className="flex flex-col gap-2">
              <div className="flex flex-wrap gap-2">
                <input
                  value={form.id}
                  disabled={!!editingId}
                  onChange={(e) => setForm({ ...form, id: e.target.value })}
                  placeholder="id（字母数字 . _ -）"
                  className="w-40 rounded border border-slate-200 bg-surface px-2 py-1 text-xs disabled:opacity-60"
                />
                <input
                  value={form.display_name}
                  onChange={(e) => setForm({ ...form, display_name: e.target.value })}
                  placeholder="显示名"
                  className="w-40 rounded border border-slate-200 bg-surface px-2 py-1 text-xs"
                />
                <input
                  value={form.url}
                  onChange={(e) => setForm({ ...form, url: e.target.value })}
                  placeholder="http(s)://… 端点（本机 / 内网 / 公网均可）"
                  className="flex-1 rounded border border-slate-200 bg-surface px-2 py-1 text-xs"
                />
              </div>
              {editingId && Object.keys(servers.find((s) => s.id === editingId)?.headers ?? {}).length > 0 && (
                <p className="text-11 text-slate-400">
                  现有鉴权头：{Object.keys(servers.find((s) => s.id === editingId)?.headers ?? {}).join(", ")}（值不可见）
                </p>
              )}
              <div className="flex items-center gap-2">
                <span className="text-11 text-slate-500">
                  鉴权头{editingId && !headersTouched ? "（留空=不改，填任一条=整体替换）" : ""}
                </span>
                <button
                  onClick={() => {
                    setHeadersTouched(true);
                    setForm({ ...form, headers: [...form.headers, ["", ""]] });
                  }}
                  className="rounded border border-slate-200 px-2 py-0.5 text-11 text-slate-500"
                >
                  ＋ 键值对
                </button>
              </div>
              {(headersTouched || !editingId) && form.headers.map((row, i) => (
                <div key={i} className="flex gap-2">
                  <input
                    value={row[0]}
                    onChange={(e) => setForm({ ...form, headers: form.headers.map((r, j) => (j === i ? [e.target.value, r[1]] : r)) })}
                    placeholder="Header 名"
                    className="w-40 rounded border border-slate-200 bg-surface px-2 py-1 font-mono text-xs"
                  />
                  <input
                    value={row[1]}
                    onChange={(e) => setForm({ ...form, headers: form.headers.map((r, j) => (j === i ? [r[0], e.target.value] : r)) })}
                    placeholder="值（密钥）"
                    type="password"
                    className="flex-1 rounded border border-slate-200 bg-surface px-2 py-1 font-mono text-xs"
                  />
                  <button
                    onClick={() => setForm({ ...form, headers: form.headers.filter((_, j) => j !== i) })}
                    className="text-xs text-red-400 hover:text-red-600"
                  >
                    ✕
                  </button>
                </div>
              ))}
              {/* 布尔开关用 Switch（role="switch"）：插件启停是一个状态的立即生效，
                  不是"从一组里挑几个"。文案走 label，点文字照样切（与旧 <label> 同行为）。 */}
              <Switch
                checked={form.enabled}
                onChange={(v) => setForm({ ...form, enabled: v })}
                label={<span className="text-xs text-slate-600">接入后启用</span>}
              />
              <div className="flex gap-2">
                <Button variant="primary" disabled={busy === "form" || !form.url.trim() || (!editingId && !form.id.trim())} onClick={submit}
                  className="rounded px-3 py-1 text-xs hover:bg-blue-700 disabled:opacity-50">
                  保存
                </Button>
                <button onClick={closeForm} className="rounded border border-slate-200 px-3 py-1 text-xs text-slate-500">
                  取消
                </button>
              </div>
            </div>
          </div>
        )}

        {servers.length === 0 && (
          <p className="rounded-lg border border-dashed border-slate-200 px-3 py-6 text-center text-xs text-slate-400">
            还没有接入任何 MCP server。点「＋ 接入 MCP server」填一条 http 端点，或「粘贴 JSON」批量导入。
          </p>
        )}

        {servers.map((s) => {
          const id = s.id ?? "";
          const url = s.url ?? "";
          const t: RowTest = tests[id] ?? { phase: "idle" };
          const isOpen = !!expanded[id];
          const hdrKeys = Object.keys(s.headers ?? {});
          return (
            <div
              key={s.id}
              className={`rounded-lg border px-3 py-2 ${
                s.enabled ? "border-slate-200" : "border-dashed border-slate-200 opacity-60"
              }`}
            >
              <div className="flex items-center gap-2.5">
                <StatusDot test={t} />
                <span className="rounded-full bg-blue-100 px-2 py-0.5 text-11 text-blue-700 dark:bg-blue-900/40 dark:text-blue-300">
                  {s.transport}
                </span>
                <span className="text-sm text-slate-800">{s.display_name}</span>
                <span className="font-mono text-11 text-slate-400" title={url}>
                  {url.length > 40 ? `${url.slice(0, 40)}…` : url}
                </span>
                {hdrKeys.length > 0 && (
                  <span className="font-mono text-11 text-slate-400" title="鉴权头已配置（值不可见）">
                    {hdrKeys.join(",")} ****
                  </span>
                )}
                <span className="ml-auto flex items-center gap-1.5">
                  <button
                    onClick={() => setExpanded((e) => ({ ...e, [id]: !isOpen }))}
                    className="rounded px-2 py-0.5 text-11 text-slate-500 hover:bg-slate-100"
                    title="展开看工具/错误"
                  >
                    {isOpen ? "收起 ▲" : "详情 ▼"}
                  </button>
                  <button
                    disabled={busy === s.id}
                    onClick={() => toggle(s)}
                    className={`rounded-full px-2.5 py-0.5 text-11 ${
                      s.enabled
                        ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/40 dark:text-emerald-300"
                        : "bg-slate-100 text-slate-500"
                    }`}
                  >
                    {s.enabled ? "启用中" : "已停用"}
                  </button>
                  <button
                    onClick={() => test(s)}
                    disabled={busy === s.id || t.phase === "testing"}
                    className="rounded border border-slate-200 px-2 py-0.5 text-11 text-slate-500 hover:bg-slate-50 disabled:opacity-40"
                  >
                    测试连接
                  </button>
                  <button onClick={() => openEdit(s)} className="rounded px-2 py-0.5 text-11 text-blue-500 hover:bg-blue-50 dark:hover:bg-blue-900/30">
                    编辑
                  </button>
                  <button
                    disabled={busy === s.id}
                    onClick={async () => {
                      if (await confirm({ title: "删除这个 MCP server？", body: "将从本系统移除该连接（不影响远端服务）。", confirmText: "确认删除", danger: true })) remove(s);
                    }}
                    className="rounded px-2 py-0.5 text-11 text-red-400 hover:bg-red-50 dark:hover:bg-red-900/30"
                  >
                    删除
                  </button>
                </span>
              </div>
              {isOpen && t.phase === "done" && (
                <div className="mt-2 pl-5 text-xs">
                  {t.result.ok ? (
                    <ul className="list-inside list-disc text-slate-500">
                      {t.result.tools.map((name) => (
                        <li key={name} className="font-mono text-11">{name}</li>
                      ))}
                      {t.result.tools.length === 0 && <li>（无工具）</li>}
                    </ul>
                  ) : (
                    <p className="text-red-500 dark:text-red-400">{t.result.error}</p>
                  )}
                </div>
              )}
              {isOpen && t.phase !== "done" && (
                <p className="mt-2 pl-5 text-11 text-slate-400">
                  {t.phase === "testing" ? "正在连接…" : "点「测试连接」看该 server 暴露的工具。"}
                </p>
              )}
            </div>
          );
        })}
      </section>

      {/* ---- ② 模型连通性自检 ---- */}
      <section className="flex flex-col gap-2 border-t border-slate-100 pt-4">
        <div className="flex items-baseline gap-2">
          <h3 className="text-sm font-medium text-slate-900">模型连通性自检</h3>
          <span className="text-11 text-slate-400">对现在打头的那个模型真发一次轻探活（不耗推理配额）</span>
        </div>
        <div>
          <button
            onClick={runCheck}
            disabled={connBusy}
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-50"
          >
            {connBusy ? "检测中…" : "检测当前默认"}
          </button>
        </div>
        {conn &&
          Object.entries(conn).map(([provider, probe]) => (
            <p
              key={provider}
              className={`rounded-lg px-3 py-2 text-xs ${
                probe.reachable
                  ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-300"
                  : "bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300"
              }`}
            >
              {probe.reachable ? "✓ 可达" : "✗ 不可达"}（{provider} · {probe.detail}）
              {probe.models?.length ? `：${probe.models.slice(0, 6).join(", ")}` : ""}
            </p>
          ))}
        <p className="text-11 text-slate-400">
          生效 MCP server 合计（含 env 与已停用外）：{effective}
        </p>
      </section>
    </div>
  );
}
