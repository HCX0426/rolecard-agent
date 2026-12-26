// RolesPage 拆出来那几个组件共用的类型。
//
// 为什么单独成文件：`RoleFormValues` 原先是 `EMPTY_FORM` 推断出来的无名类型，只在
// RolesPage 内部活着。拆成子组件后它跨了文件边界 —— 表单 15 个字段的形状必须有**一处
// 写死的名字**，否则子组件只能写 `ReturnType<typeof ...>` 或把字段清单抄一遍（那就是
// 第二份事实，改字段时两边对不上，tsc 也不会替你说）。
//
// 只放类型，不放值：`EMPTY_FORM` 的默认值留在 RolesPage（那是"新建一张卡"的业务默认，
// 跟着 openCreate 走），`SAMPLE_CARDS` 跟着 SampleCardMenu 走。

/** 角色卡编辑表单的一份草稿。字段与 `RoleCard` 一一对应，但把后端的可空字段收成
 *  表单里好用的形状（`null` → `""` / `[]` / `false`），保存时再翻回 payload。 */
export interface RoleFormValues {
  role_id: string;
  role_name: string;
  system_prompt: string;
  temperature: number;
  model_name: string;
  tool_whitelist: string[];
  knowledge_scopes: string[];
  description: string;
  reachout_enabled: boolean;
  affinity_enabled: boolean;
  recall_enabled: boolean;
  time_pattern_enabled: boolean;
  file_watch_enabled: boolean;
  greeting_at: string;
  reachout_keep: number;
  pet_pack: string;
}
