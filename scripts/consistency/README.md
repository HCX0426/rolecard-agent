# scripts/consistency —— 一致性尺子

入口是 `../check_consistency.py`（命令行、汇总输出、`rc`）。判据正文按主题分住在下面
各模块；**执行顺序的唯一出处是 `registry.CHECKS`**，单条判据的说明写在它自己的
docstring 里，本文件不复述。

## 骨架

| 模块 | 职责 |
|---|---|
| `core.py` | 共享状态与遍历助手：全局结算面（`fails`/`warns`/`passed`/`out`）、仓库文件遍历（`IGNORED_DIRS` 剪枝 + 缓存）、注释剥离。**只有三处以上判据共用的世界观才许进来**。 |
| `registry.py` | `CHECKS` 表：便宜的、能早红的排前面。新尺子加这里。 |
| `checks.py` | **兼容聚合面**。判据搬过家之后，按属性取名的历史消费者（`_ForwardingModule`、`build_audit_index`、显式 `from consistency.checks import …`）不用改。只转发、不复制定义。 |
| `platform_pins.py` | 锁的平台标记与补钉的唯一实现。 |

## 判据各族

| 模块 | 管什么 |
|---|---|
| `checks_install` | 安装面 / 依赖 / 锁 / 能力矩阵 |
| `checks_config` | `config/` 与设置项的单一来源、保留名、环境变量读取 |
| `checks_audit` | audit 索引、引用可达性、用户故事追溯、动作词表 |
| `checks_docs` | 文档自身的一致性：路径、编号、交叉引用 |
| `checks_domain` | 领域层（模型 / 服务 / 仓库边界）的越界与重复定义 |
| `checks_storage` | 数据目录写入面、产物单一来源 |
| `checks_runtime` | 运行时与脚本面：编码、行尾、单来源字面量、UI 与门禁 IO |
| `checks_meta` | 尺子自己的元判据：编号连续性、登记表、豁免表 |

## `runtime/` 子包

`checks_runtime.py` 曾涨到 2169 行 / 29 条判据，现按主题再分一层；`checks_runtime`
本身只剩显式再导出（含 `checks.py` 依赖的下划线名），**外部 import 路径不变**。

| 模块 | 管什么 |
|---|---|
| `runtime/_ast.py` | AST 小工具：链式属性拆解、顶层实参、JS 块体提取 |
| `runtime/_shared.py` | 本子包共用的常量：CRLF 豁免 glob、数据根可写目录、PNG 角点 alpha |
| `runtime/single_source.py` | 单来源字面量：同一段路径/命令字面量只许写在一个文件里 |
| `runtime/ui.py` | 前端：打包产物、角点、图标、资源引用 |
| `runtime/gate_io.py` | 门禁 IO：审批闸工具、最小读数、编码与行尾 |
| `runtime/project.py` | 项目面：数据根写入、豁免清单、路径链 |

**搬判据时的两条硬约束**：一是 `check_consistency.py` 的 `_ForwardingModule._targets()`
必须同时登记新子模块（测试靠 `monkeypatch.setattr(cc, "ROOT", repo)` 广播，漏登记的
模块会读到真仓库而**假绿**）；二是 `scripts/consistency/**` 一律 LF，`Set-Content`
写出来的是 CRLF，落盘后要转。
