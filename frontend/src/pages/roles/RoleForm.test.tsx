// @vitest-environment jsdom
//
// RoleForm（角色卡编辑表单）自己的测试。
//
// 这块的契约是"15 个受控字段 + 一组回调"，状态全在父组件（RolesPage）：
//   * 每个字段改一下 → `setForm` 拿到**新的一份**，且只改那一个键（其余原样带过去）；
//   * 三个 required 字段（role_id / role_name / system_prompt）留给浏览器原生校验；
//   * `editing` 非 null 与新建态的差别：role_id 锁死、多一行"编辑时不可改"、
//     多出工作区那块。
//
// 为什么钉"只改那一个键"而不是钉"setForm 被调了"：拆包时最容易出的错是搬代码时
// 漏了展开（`setForm({ role_id })`），那会让其它 14 个字段在编辑时被清空 —— 一次保存
// 就把人设冲掉。这种错只有逐键比对新值才能抓。
//
// 工作区那块（`WorkspacePanel`）会真的发请求（`api.getWorkspaceDir`）—— 这里把它
// 换成桩件：本文件测的是"它出不出现、给的是不是当前 role_id"，不是工作区自己的逻辑。

import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../components/WorkspacePanel", () => ({
  WorkspacePanel: ({ roleId }: { roleId: string }) => (
    <div data-testid="workspace-panel">工作区：{roleId}</div>
  ),
}));

import RoleForm from "./RoleForm";
import type { RoleFormValues } from "./types";

const FORM: RoleFormValues = {
  role_id: "r1",
  role_name: "测试角色",
  system_prompt: "你是测试角色。",
  temperature: 0.7,
  model_name: "",
  tool_whitelist: [],
  knowledge_scopes: [],
  description: "",
  reachout_enabled: false,
  affinity_enabled: false,
  recall_enabled: false,
  time_pattern_enabled: false,
  file_watch_enabled: false,
  greeting_at: "",
  reachout_keep: 0,
  pet_pack: "",
};

function props(over: Partial<Parameters<typeof RoleForm>[0]> = {}) {
  return {
    form: FORM,
    setForm: () => {},
    editing: null,
    wlMode: "all" as const,
    setWlMode: () => {},
    catalog: null,
    backends: ["gpt-x", "gpt-y"],
    packs: null,
    staleModels: [],
    availableScopes: [],
    newScope: "",
    setNewScope: () => {},
    onToggleTool: () => {},
    onToggleScope: () => {},
    onAddScope: () => {},
    onSubmit: () => {},
    onCancel: () => {},
    ...over,
  };
}

/** 找一个"值是 v 的输入框"并按 role 标签定位 —— 表单里控件多，靠 label 文案找最稳。 */
function inputByLabel(text: string | RegExp): HTMLElement {
  const label = screen.getByText(text).closest("label") as HTMLLabelElement;
  const field = label.querySelector("input, textarea, select");
  if (!field) throw new Error(`label「${String(text)}」里没有控件`);
  return field as HTMLElement;
}

describe("RoleForm 15 个受控字段的 onChange 都回写", () => {
  // 显式标签名：`vi.fn()` 推断成 `Mock<Procedure>`，塞进 `setForm` 那个具名参数位 tsc 会红。
  let setForm: ReturnType<typeof vi.fn<(next: RoleFormValues) => void>>;
  beforeEach(() => {
    setForm = vi.fn();
  });

  it("role_id / role_name / description / system_prompt 四个文本框", () => {
    render(<RoleForm {...props({ setForm })} />);
    fireEvent.change(inputByLabel("role_id"), { target: { value: "new_id" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, role_id: "new_id" });
    fireEvent.change(inputByLabel("角色名"), { target: { value: "新名字" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, role_name: "新名字" });
    fireEvent.change(inputByLabel("描述"), { target: { value: "一句话" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, description: "一句话" });
    fireEvent.change(inputByLabel("人设规则"), { target: { value: "新的人设" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, system_prompt: "新的人设" });
  });

  it("temperature 转成数字（不是留成字符串）", () => {
    render(<RoleForm {...props({ setForm })} />);
    fireEvent.change(inputByLabel(/temperature（0–1）/), { target: { value: "0.3" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, temperature: 0.3 });
  });

  it("模型下拉选中某个后端名", () => {
    render(<RoleForm {...props({ setForm })} />);
    fireEvent.change(inputByLabel("模型"), { target: { value: "gpt-y" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, model_name: "gpt-y" });
  });

  it("五个布尔开关各自只翻自己那一位", () => {
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, setForm })} />);
    const switches = screen.getAllByRole("switch");
    // 顺序：总闸、关系数值、回忆、时段规律、文件事件
    expect(switches).toHaveLength(5);
    fireEvent.click(switches[0]);
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: false });
    fireEvent.click(switches[1]);
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: true, affinity_enabled: true });
    fireEvent.click(switches[2]);
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: true, recall_enabled: true });
    fireEvent.click(switches[3]);
    expect(setForm).toHaveBeenLastCalledWith({
      ...FORM,
      reachout_enabled: true,
      time_pattern_enabled: true,
    });
    fireEvent.click(switches[4]);
    expect(setForm).toHaveBeenLastCalledWith({
      ...FORM,
      reachout_enabled: true,
      file_watch_enabled: true,
    });
  });

  it("greeting_at（时间框）回写", () => {
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, setForm })} />);
    fireEvent.change(inputByLabel("固定时刻问候"), { target: { value: "08:30" } });
    expect(setForm).toHaveBeenLastCalledWith({
      ...FORM,
      reachout_enabled: true,
      greeting_at: "08:30",
    });
  });

  it("reachout_keep 夹到非负整数：负数与空值都落 0", () => {
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, setForm })} />);
    const keep = inputByLabel(/主动消息只留最近 N 条/);
    fireEvent.change(keep, { target: { value: "-5" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: true, reachout_keep: 0 });
    fireEvent.change(keep, { target: { value: "" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: true, reachout_keep: 0 });
    fireEvent.change(keep, { target: { value: "30" } });
    expect(setForm).toHaveBeenLastCalledWith({ ...FORM, reachout_enabled: true, reachout_keep: 30 });
  });

  it("pet_pack 下拉回写（清单非空时才出现）", () => {
    const packs = {
      packs: [
        { id: "default", label: "默认", source: "bundled" },
        { id: "elysia", label: "爱莉", source: "user" },
      ],
      skipped: [],
      user_dir: "data/pets",
      cubism_core: false,
      cubism_core_path: "",
    } as unknown as Parameters<typeof RoleForm>[0]["packs"];
    render(
      <RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, setForm, packs })} />,
    );
    fireEvent.change(inputByLabel("桌宠形象"), { target: { value: "elysia" } });
    expect(setForm).toHaveBeenLastCalledWith({
      ...FORM,
      reachout_enabled: true,
      pet_pack: "elysia",
    });
  });

  it("桌宠清单为空时那一整条不出现（不留只有「跟随默认」的死下拉）", () => {
    const packs = {
      packs: [],
      skipped: [],
      user_dir: "data/pets",
      cubism_core: false,
      cubism_core_path: "",
    } as unknown as Parameters<typeof RoleForm>[0]["packs"];
    render(
      <RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, setForm, packs })} />,
    );
    expect(screen.queryByText("桌宠形象")).toBeNull();
  });

  it("有目录没被认时把数量说出来（否则「我放了怎么没有」无处解释）", () => {
    const packs = {
      packs: [{ id: "default", label: "默认", source: "bundled" }],
      skipped: [
        { id: "broken", reason: "缺 sprite.png" },
        { id: "old", reason: "渲染器不支持" },
      ],
      user_dir: "data/pets",
      cubism_core: false,
      cubism_core_path: "",
    } as unknown as Parameters<typeof RoleForm>[0]["packs"];
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, packs })} />);
    expect(screen.getByText(/2 个目录没被认/)).toBeTruthy();
    expect(screen.getByText(/data\/pets/)).toBeTruthy();
  });

  it("没有目录被跳过时不显示那句多余提示", () => {
    const packs = {
      packs: [{ id: "default", label: "默认", source: "bundled" }],
      skipped: [],
      user_dir: "data/pets",
      cubism_core: false,
      cubism_core_path: "",
    } as unknown as Parameters<typeof RoleForm>[0]["packs"];
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: true }, packs })} />);
    expect(screen.queryByText(/个目录没被认/)).toBeNull();
  });
});

describe("RoleForm 工具白名单模式", () => {
  it("两个单选框分别回 all / custom", () => {
    const setWlMode = vi.fn();
    const { rerender } = render(
      <RoleForm {...props({ wlMode: "all", setWlMode })} />,
    );
    const [allRadio, customRadio] = screen.getAllByRole("radio") as HTMLInputElement[];
    expect(allRadio.checked).toBe(true);
    fireEvent.click(customRadio);
    expect(setWlMode).toHaveBeenCalledWith("custom");
    rerender(<RoleForm {...props({ wlMode: "custom", setWlMode })} />);
    expect((screen.getAllByRole("radio")[1] as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getAllByRole("radio")[0]);
    expect(setWlMode).toHaveBeenLastCalledWith("all");
  });

  it("custom + 目录就绪时列出内核与各域工具，勾一下回 onToggleTool", () => {
    const onToggleTool = vi.fn();
    const catalog = {
      kernel: [{ name: "web_search", description: "联网" }],
      domains: { health: [{ name: "bmi", description: "算 BMI" }] },
    };
    render(<RoleForm {...props({ wlMode: "custom", catalog, onToggleTool })} />);
    expect(screen.getByText("内核工具（所有领域通用）")).toBeTruthy();
    expect(screen.getByText("领域插件：health")).toBeTruthy();
    fireEvent.click(screen.getByRole("checkbox", { name: /web_search/ }));
    expect(onToggleTool).toHaveBeenCalledWith("web_search");
  });

  it("custom 且一个都没勾时提示「没有任何工具可用」；勾了就撤掉提示", () => {
    const catalog = { kernel: [{ name: "web_search", description: "联网" }], domains: {} };
    const { rerender } = render(<RoleForm {...props({ wlMode: "custom", catalog })} />);
    expect(screen.getByText("未勾选任何工具 = 该角色没有任何工具可用")).toBeTruthy();
    rerender(
      <RoleForm
        {...props({ wlMode: "custom", catalog, form: { ...FORM, tool_whitelist: ["web_search"] } })}
      />,
    );
    expect(screen.queryByText("未勾选任何工具 = 该角色没有任何工具可用")).toBeNull();
  });

  it("custom 但目录还没读到（null）时整块不出现 —— 不给空壳", () => {
    render(<RoleForm {...props({ wlMode: "custom", catalog: null })} />);
    expect(screen.queryByText("内核工具（所有领域通用）")).toBeNull();
  });

  it("目录缺 kernel/domains 键时按空清单渲染（不崩）", () => {
    // 生成契约里这两格是可选的；后端换版本时缺键不能变成整页白屏。
    const catalog = {} as unknown as Parameters<typeof RoleForm>[0]["catalog"];
    render(<RoleForm {...props({ wlMode: "custom", catalog })} />);
    expect(screen.getByText("内核工具（所有领域通用）")).toBeTruthy();
    expect(screen.getByText("未勾选任何工具 = 该角色没有任何工具可用")).toBeTruthy();
  });
});

describe("RoleForm 知识作用域", () => {
  it("已选的 chip 点 ✕ 回 onToggleScope(那一个)", () => {
    const onToggleScope = vi.fn();
    render(
      <RoleForm
        {...props({
          form: { ...FORM, knowledge_scopes: ["alpha", "beta"] },
          onToggleScope,
        })}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "移除作用域 beta" }));
    expect(onToggleScope).toHaveBeenCalledWith("beta");
  });

  it("从已有作用域下拉里选一个 → 加入；选占位项不调", () => {
    const onToggleScope = vi.fn();
    render(
      <RoleForm {...props({ availableScopes: ["notes", "docs"], onToggleScope })} />,
    );
    // 这个 select 不是 label 包的（整块标题是 <div>，见组件里 2026-10-29 那条注释），
    // 可访问名来自组件上的 `aria-label`；这里仍按选项找，顺带证明"按选项也能定位"。
    const select = screen
      .getAllByRole("combobox")
      .find((el) => Array.from((el as HTMLSelectElement).options).some((o) => o.value === "docs")) as
      | HTMLSelectElement
      | undefined;
    if (!select) throw new Error("没找到作用域下拉");
    fireEvent.change(select, { target: { value: "" } });
    expect(onToggleScope).not.toHaveBeenCalled();
    fireEvent.change(select, { target: { value: "docs" } });
    expect(onToggleScope).toHaveBeenCalledWith("docs");
  });

  it("作用域下拉有稳定可访问名「知识作用域」（不靠占位 option 充数）", () => {
    // 回归钉：这个 select 曾经是裸控件 —— 没有 label 包住，可读名只能来自占位 option
    // 「＋ 选择作用域…」，读屏念出来是"选择作用域… 下拉框"，而不是"知识作用域"。
    // 用 `getByRole("combobox", { name })` 取：名字对不上这条就红。
    // `name` 传字符串 = 可访问名整串相等，所以占位 option 的「＋ 选择作用域…」不算命中。
    render(<RoleForm {...props({ availableScopes: ["notes", "docs"] })} />);
    const select = screen.getByRole("combobox", { name: "知识作用域" }) as HTMLSelectElement;
    expect(Array.from(select.options).some((o) => o.value === "docs")).toBe(true);
    // 顺带钉唯一性：这条表单里还有「桌宠形象」下拉，名字不能撞（撞了 getByRole 直接抛）。
    expect(screen.getAllByRole("combobox", { name: "知识作用域" })).toHaveLength(1);
  });

  it("没有可选作用域时下拉不出现", () => {
    render(<RoleForm {...props({ availableScopes: [] })} />);
    expect(screen.queryByText("从已有作用域添加：")).toBeNull();
  });

  it("新建作用域：输入回 setNewScope；回车与点「新建」都回 onAddScope", () => {
    const setNewScope = vi.fn();
    const onAddScope = vi.fn();
    render(<RoleForm {...props({ setNewScope, onAddScope })} />);
    const box = screen.getByPlaceholderText("或新建作用域（如 notes）");
    fireEvent.change(box, { target: { value: "journal" } });
    expect(setNewScope).toHaveBeenCalledWith("journal");
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onAddScope).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(box, { key: "a" });
    expect(onAddScope).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "新建" }));
    expect(onAddScope).toHaveBeenCalledTimes(2);
  });
});

describe("RoleForm 提交与取消", () => {
  it("保存按钮提交表单 → onSubmit（preventDefault 后的那条路）", () => {
    const onSubmit = vi.fn();
    render(<RoleForm {...props({ onSubmit })} />);
    fireEvent.click(screen.getByRole("button", { name: "保存" }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("取消回 onCancel，且不走提交", () => {
    const onSubmit = vi.fn();
    const onCancel = vi.fn();
    render(<RoleForm {...props({ onSubmit, onCancel })} />);
    fireEvent.click(screen.getByRole("button", { name: "取消" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("三个 required 字段真的是 required（原生校验会拦空表单）", () => {
    const { container } = render(<RoleForm {...props({ form: { ...FORM, role_id: "", role_name: "", system_prompt: "" } })} />);
    const required = Array.from(container.querySelectorAll("[required]")) as HTMLElement[];
    expect(required).toHaveLength(3);
    // 空必填时表单不该被视为可提交 —— jsdom 会据 required 判 checkValidity。
    const form = container.querySelector("form") as HTMLFormElement;
    expect(form.checkValidity()).toBe(false);
  });

  it("role_id 带 pattern：大写/短横线不合规", () => {
    const { container } = render(
      <RoleForm {...props({ form: { ...FORM, role_id: "Bad-Id" } })} />,
    );
    const idInput = container.querySelector("input[pattern]") as HTMLInputElement;
    expect(idInput.getAttribute("pattern")).toBe("[a-z][a-z0-9_]*");
    expect(idInput.checkValidity()).toBe(false);
  });
});

describe("RoleForm editing 与新建态的差别", () => {
  it("新建态：role_id 可改、没有「编辑时不可改」、没有工作区", () => {
    render(<RoleForm {...props({ editing: null })} />);
    expect((inputByLabel("role_id") as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByText(/编辑时不可改/)).toBeNull();
    expect(screen.queryByTestId("workspace-panel")).toBeNull();
  });

  it("编辑态：role_id 锁死并说明原因，工作区挂出来且拿到当前 role_id", () => {
    render(<RoleForm {...props({ editing: "r1" })} />);
    expect((inputByLabel("role_id") as HTMLInputElement).disabled).toBe(true);
    expect(screen.getByText(/编辑时不可改/)).toBeTruthy();
    expect(screen.getByTestId("workspace-panel").textContent).toBe("工作区：r1");
  });

  it("总闸关掉时四个分支开关与两个输入都禁用（不是只变灰）", () => {
    render(<RoleForm {...props({ form: { ...FORM, reachout_enabled: false } })} />);
    const switches = screen.getAllByRole("switch") as HTMLButtonElement[];
    expect(switches[0].disabled).toBe(false);
    for (const s of switches.slice(1)) expect(s.disabled).toBe(true);
    expect((inputByLabel("固定时刻问候") as HTMLInputElement).disabled).toBe(true);
    expect((inputByLabel(/主动消息只留最近 N 条/) as HTMLInputElement).disabled).toBe(true);
  });
});

describe("RoleForm 失效模型", () => {
  it("staleModels 列成「已失效：名字」，与正常后端并列", () => {
    const stale = { ...FORM, model_name: "old-model" };
    render(<RoleForm {...props({ form: stale, staleModels: ["old-model"] })} />);
    expect(screen.getByText("已失效：old-model")).toBeTruthy();
    expect(screen.getByText("gpt-x")).toBeTruthy();
  });
});
