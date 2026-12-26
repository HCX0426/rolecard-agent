import { useCallback, useEffect, useState } from "react";
import { api, type DomainInfo, type ToolCatalog, type ToolEntry } from "../api";
import { Button, Card, Notice, PageHeader, Tabs } from "../components/ui";
import { ExtensionPanel } from "../components/ExtensionPanel";
import { describeError, failureStatus } from "../lib/errors";
import { useAsyncAction } from "../hooks/useAsyncAction";

/** 渠道行（/api/channels 的一个条目）。`blocked_reason` 非空 = 没在连的原因。 */
interface ChannelRow {
  id: string;
  label: string;
  enabled: boolean;
  running: boolean;
  blocked_reason: string | null;
  role_id: string;
  inflight_turns: number;
  messages_sent: number;
}

/** 「渠道」区块（2026-10-25 渠道可配置化）：QQ 官方机器人的状态灯、表单与启停。
 *
 *  配置走「设置 → 运行环境」的渠道组（qq_* 四项，保存即热重启渠道）；本区块负责
 *  三件运行期的事：状态一眼可见（连没连、为什么没连）、凭证表单快捷入口（写同一个
 *  运行环境覆盖，Secret 掩码）、以及"重连"按钮（stop→start 读最新配置）。
 */
function ChannelsPanel() {
  const [channels, setChannels] = useState<ChannelRow[]>([]);
  // 状态条带 tone（同 KnowledgeManager：成功文案不许被 Notice 默认的 error 渲染成红条）。
  const [status, setStatus] = useState<{ tone: "ok" | "warn" | "error"; msg: string } | null>(null);
  // `warn` 用于"写成功、刷新失败"这一类：不是失败，但也不该显示成一切正常。
  const say = (tone: "ok" | "warn" | "error", msg: string) => setStatus({ tone, msg });
  const [appId, setAppId] = useState("");
  const [secret, setSecret] = useState("");
  const [roleId, setRoleId] = useState("");
  // 三件运行期动作（保存/重连/停用）是**同一个形状**：置 busy → 写 → 说成功 →
  // 单独刷一次（刷新失败另说）→ 复位 busy。从前手抄了三遍，`busy` 的复位与
  // "刷新失败不算写失败"这条口径各写一次 —— 抄到第三遍就有人漏掉一半。
  // 现在 busy 与 catch 由 hook 管，只有"成功说什么"留给调用方。
  const { busy, run: runAction } = useAsyncAction((text) => say("error", text));

  const [loading, setLoading] = useState(true);
  const [loadErr, setLoadErr] = useState("");

  const load = useCallback(async () => {
    const body = await api.get<{ channels: ChannelRow[] }>("/api/channels");
    setChannels(body.channels);
    // 表单初值从运行环境读（secret 是掩码，留空提交 = 保留原值）
    const runtime = await api.get<{ groups: { items: { field: string; value: string }[] }[] }>(
      "/api/settings/runtime",
    );
    const byField = Object.fromEntries(
      runtime.groups.flatMap((g) => g.items.map((it) => [it.field, it.value] as const)),
    );
    setAppId(byField["qq_app_id"] ?? "");
    setRoleId(byField["qq_channel_role_id"] ?? "");
  }, []);

  /** 写一笔 → 成功提示 → 再刷新。**刷新失败不许盖掉"已写成功"**（与资料页同一条口径）。
   *
   * 定义在 `load` 之后：它要引 `load`，放在前面会撞 "used before its declaration"。
   *
   * `doneText` 是"这件事已经做成了"的短语（"已保存" / "已重连" / "已停用"）—— 刷新失败时
   * 拼成「`<doneText>`，但列表没刷新出来：…」。**别拿成功提示整句来拼**：那句带标点、
   * 带下文（"渠道正在按新配置重连…"），接上"但列表没刷新出来"读起来是病句。
   */
  const writeThenRefresh = useCallback(
    (write: () => Promise<unknown>, okText: string, doneText: string, verb: string) =>
      runAction(
        async () => {
          await write();
          say("ok", okText);
          try {
            await load();
          } catch (e) {
            say("warn", `${doneText}，但列表没刷新出来：${describeError(e)}`);
          }
        },
        verb,
      ),
    [runAction, load],
  );

  const refresh = useCallback(async () => {
    setLoading(true);
    setLoadErr("");
    try {
      await load();
    } catch (e) {
      setLoadErr(failureStatus("加载", e));
    } finally {
      setLoading(false);
    }
  }, [load]);

  useEffect(() => {
    let alive = true;
    load()
      .catch((e) => {
        if (alive) setLoadErr(failureStatus("加载", e));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [load]);

  async function save() {
    const values: Record<string, string> = {};
    if (appId.trim()) values["QQ_APP_ID"] = appId.trim();
    if (secret.trim()) values["QQ_APP_SECRET"] = secret.trim();
    values["QQ_CHANNEL_ROLE_ID"] = roleId.trim();
    values["QQ_CHANNEL_ENABLED"] = "1"; // 在这里点保存 = 开闸并连
    await writeThenRefresh(
      async () => {
        await api.put("/api/settings/runtime", { values });
        setSecret("");
      },
      "配置已保存，渠道正在按新配置重连…",
      "配置已保存",
      "保存",
    );
  }

  async function reconnect() {
    // 重连 = 重存当前值（后端据此 restart）
    await writeThenRefresh(
      () => api.put("/api/settings/runtime", { values: { QQ_CHANNEL_ENABLED: "1" } }),
      "已按当前配置重连渠道。",
      "已重连",
      "重连",
    );
  }

  async function disable() {
    await writeThenRefresh(
      () => api.put("/api/settings/runtime", { values: { QQ_CHANNEL_ENABLED: "0" } }),
      "渠道已停用。",
      "已停用",
      "停用",
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex justify-end">
        <Button variant="ghost" size="sm" type="button" disabled={loading || busy} onClick={() => void refresh()}>
          {loading ? "刷新中…" : "刷新状态"}
        </Button>
      </div>
      {status && <Notice tone={status.tone}>{status.msg}</Notice>}
      {loadErr && (
        <Notice tone="error">
          <span className="flex flex-wrap items-center gap-2">
            {loadErr}
            <Button variant="outline" size="sm" type="button" disabled={loading} onClick={() => void refresh()}>
              重试
            </Button>
          </span>
        </Notice>
      )}
      {loading && channels.length === 0 && !loadErr && (
        <p className="text-xs text-slate-400" role="status">
          正在加载渠道…
        </p>
      )}
      {channels.map((ch) => (
        <Card key={ch.id} className="p-5">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              {/* 状态灯：绿 = 在连；黄 = 配置齐但没在跑；灰 = 被闸/缺凭证挡住 */}
              <span
                role="img"
                aria-label={ch.running ? "已连接" : ch.blocked_reason || "未运行"}
                className={`inline-block h-2.5 w-2.5 rounded-full ${
                  ch.running
                    ? "bg-green-500"
                    : ch.enabled
                      ? "bg-amber-400"
                      : "bg-slate-300"
                }`}
                title={ch.running ? "已连接" : ch.blocked_reason || "未运行"}
              />
              <span className="text-sm font-medium text-slate-900">{ch.label}</span>
              <span className="text-xs text-slate-400">
                {ch.running
                  ? `已连接 · 角色卡：${ch.role_id} · 已发 ${ch.messages_sent} 条`
                  : ch.blocked_reason}
              </span>
            </div>
            <div className="flex items-center gap-2">
              {ch.enabled && (
                <Button variant="outline" size="sm" type="button" disabled={busy} onClick={reconnect}>
                  重连
                </Button>
              )}
              <Button
                variant="ghost"
                size="sm"
                type="button"
                disabled={busy || !ch.enabled}
                onClick={disable}
              >
                停用
              </Button>
            </div>
          </div>
          {/* 凭证表单：Secret 掩码（留空提交 = 保留），角色卡即渠道应答者 */}
          <div className="mt-3 grid gap-2 sm:grid-cols-3">
            <input
              value={appId}
              onChange={(e) => setAppId(e.target.value)}
              aria-label="QQ 机器人 AppID"
              placeholder="AppID（q.qq.com → 开发设置）"
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
            />
            <input
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              type="password"
              aria-label="QQ 机器人 AppSecret"
              placeholder="AppSecret（留空 = 保留已存的）"
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
            />
            <input
              value={roleId}
              onChange={(e) => setRoleId(e.target.value)}
              aria-label="应答角色卡 role_id"
              placeholder="应答角色卡 role_id（空 = 通用助手）"
              className="rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs"
            />
          </div>
          <div className="mt-2 flex items-center justify-between">
            <p className="text-11 leading-relaxed text-slate-400">
              机器人账号在 <b>q.qq.com</b> 注册；保存即重连生效。
            </p>
            <Button variant="primary" size="sm" type="button" disabled={busy || !appId.trim()} onClick={save}>
              {busy ? "保存中…" : "保存并连接"}
            </Button>
          </div>
        </Card>
      ))}
      {!loading && !loadErr && channels.length === 0 && (
        <p className="rounded-lg border border-dashed border-slate-200 px-3 py-4 text-center text-xs text-slate-400">
          还没有配置任何渠道 —— 渠道是角色对外说话的门（如 QQ 官方机器人）。
          不需要对外就让它空着，这不影响对话页与桌宠。
        </p>
      )}
    </div>
  );
}

/**
 * 工具页（2026-10-24 IA 重构：原「插件」页改造）。
 *
 * 三块内容，回答"这个助手能用哪些能力、从哪来"：
 *   ① 聊天渠道 —— 外面的门（QQ 官方机器人）；
 *   ② MCP 服务器管理 —— 外接能力（自设置页的扩展面板整体搬入，CRUD + 连通性测试）；
 *   ③ 内置工具目录 —— 按域分组的全部工具（角色卡白名单的"选项清单"）。
 *
 * 一次只摊一块（2026-10-29）：三块平铺时页签条读起来像 tab 却不是 tab，点它会经
 * hash 路由跳到对话页 —— 这里本来就是三个互不相干的清单，tab 化才是它们该有的形状。
 *
 * 权限模型（2026-10-24 收口）：**域常开，白名单即唯一边界** —— 本页不再有域开关，
 * 模型能不能用某个工具只看角色卡勾没勾。MCP 的服务器级启停保留（管连接，不管权限）。
 * 安全红线不变：MCP 接入是操作员动作，绝不暴露成 LLM 自助安装。
 */
type SectionKey = "channels" | "mcp" | "catalog";
const SECTIONS: [SectionKey, string][] = [
  ["channels", "聊天渠道"],
  ["mcp", "MCP 服务器"],
  ["catalog", "内置工具目录"],
];

export default function ToolsPage() {
  const [catalog, setCatalog] = useState<ToolCatalog | null>(null);
  const [catalogErr, setCatalogErr] = useState("");
  const [domains, setDomains] = useState<DomainInfo[]>([]);
  // 页内区块的当前页签（2026-10-29 从"锚点条"改成真 tab）。锚点为什么不能是 <a href="#x">：
  // 全站是 hash 路由（App.tsx 把 `#/<tab>` 解析成页签），裸锚点把 URL 改成 `#channels`，
  // hashchange 一认不出这个 path 就回落到对话页 —— 用户报的"点 tab 跳到对话"就是它。
  const [section, setSection] = useState<SectionKey>("channels");
  // 区块首次激活才挂载、之后保持挂载：三块都带网络请求，不能一进工具页就全拉一遍；
  // 但渠道表单填到一半切走再回来不能丢，所以访问过的不卸载（与设置页子页签同一手法）。
  const [seen, setSeen] = useState<Set<SectionKey>>(() => new Set<SectionKey>(["channels"]));

  useEffect(() => {
    // 目录加载失败要给出口：从前静默吞掉，页签下只剩一块无声的空白。
    api
      .get<ToolCatalog>("/api/tools/catalog")
      .then(setCatalog)
      .catch((e) => setCatalogErr(describeError(e)));
    api.get<DomainInfo[]>("/api/domains").then(setDomains).catch(() => undefined);
  }, []);

  const domainName = (id: string) =>
    domains.find((d) => d.id === id)?.display_name ?? id;

  return (
    <div className="h-full overflow-y-auto p-4 md:p-6">
      <div className="mx-auto max-w-4xl">
        <PageHeader
          title="工具"
          subtitle={
            <>
              MCP 服务器与内置工具的<b>管理页</b>。模型能不能用某个工具，
              由<b>角色卡的工具白名单</b>决定（域常开，无需先开开关）。
            </>
          }
        />

        {/* 页签条：一次只显示一个区块。视觉是全站统一的 ui/Tabs（白底胶囊）——
            三套页内页签语言并存的收编在 2026-10-30 交互审计批次 H 完成。 */}
        <Tabs
          className="mt-4"
          ariaLabel="本页区块"
          items={SECTIONS.map(([key, label]) => ({ key, label }))}
          active={section}
          onChange={(key) => {
            const next = key as SectionKey;
            setSection(next);
            setSeen((prev) => (prev.has(next) ? prev : new Set(prev).add(next)));
          }}
        />

        {/* 访问过的区块保持挂载 + hidden 切换（P1-11 同款，与设置页子页签同一手法）：
            条件渲染会在每次切页签时卸载面板 —— 渠道那一块是带凭证表单的，填到一半
            切去看 MCP 再切回来就全没了；但没访问过的块不挂载，避免进页就发请求。 */}
        {seen.has("channels") && (
          <div className={section === "channels" ? "mt-4" : "hidden"}>
            <h2 className="mb-3 text-sm font-semibold text-slate-700">聊天渠道</h2>
            <ChannelsPanel />
          </div>
        )}

        {seen.has("mcp") && (
          <div className={section === "mcp" ? "mt-4" : "hidden"}>
            <h2 className="mb-3 text-sm font-semibold text-slate-700">MCP 服务器</h2>
            <ExtensionPanel />
          </div>
        )}

        <div className={section === "catalog" ? "mt-4" : "hidden"}>
          <h2 className="mb-3 text-sm font-semibold text-slate-700">内置工具目录</h2>
            {catalogErr ? (
              <Notice tone="error">
                工具目录没读到：{catalogErr}
                <button
                  onClick={() => {
                    setCatalogErr("");
                    api.get<ToolCatalog>("/api/tools/catalog").then(setCatalog).catch((e) => setCatalogErr(describeError(e)));
                  }}
                  className="ml-2 rounded border border-slate-300 px-2 py-0.5 text-11 text-slate-600 hover:border-blue-300"
                >
                  重试
                </button>
              </Notice>
            ) : !catalog ? (
              <p className="text-xs text-slate-400">正在加载工具目录…</p>
            ) : (
              <div className="space-y-4">
                <Card className="p-4">
                  <p className="text-xs font-medium text-slate-500">内核工具</p>
                  {(catalog.kernel ?? []).map((t) => (
                    <div key={t.name} className="mt-1 text-xs">
                      <code className="text-slate-700">{t.name}</code>
                      <span className="ml-2 text-slate-400">{t.description}</span>
                    </div>
                  ))}
                </Card>
                {Object.entries(catalog.domains ?? {}).map(([id, tools]) => (
                  <Card key={id} className="p-4">
                    <p className="text-xs font-medium text-slate-500">
                      {domainName(id)}{" "}
                      <code className="rounded bg-slate-100 px-1 py-0.5 text-11 text-slate-400">
                        {id}
                      </code>
                    </p>
                    {/* 两列网格（2026-10-25 玻璃重设计）：单列码表要滚很久才看完一个域，
                        两列卡片一眼扫完。 */}
                    <div className="mt-2 grid gap-1.5 sm:grid-cols-2">
                      {(tools as ToolEntry[]).map((t) => (
                        <div key={t.name} className="rounded-lg bg-surface/50 px-2 py-1.5 text-xs dark:bg-white/5">
                          <code className="text-slate-700">{t.name}</code>
                          <p className="mt-0.5 line-clamp-2 text-11 leading-relaxed text-slate-400">
                            {t.description}
                          </p>
                        </div>
                      ))}
                    </div>
                  </Card>
                ))}
              </div>
            )}
        </div>
      </div>
    </div>
  );
}
