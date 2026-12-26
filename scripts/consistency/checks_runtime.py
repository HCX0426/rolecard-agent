"""runtime 主题这一族的**再导出薄壳**：正文按主题住在 `runtime/` 子包。

从前这一族是一个 2100 多行的文件，29 条判据挤在一起 —— 读一条要在一屏里翻过十几条
与它无关的。现在按"管的是哪一类事"分住：

* `runtime/_ast.py` —— 纯解析助手（`_div_chain_parts` / `_path_chain_parts` /
  `_top_level_args` / `_js_block_body`），不碰 ROOT、不写 fails；
* `runtime/_shared.py` —— 三处以上判据共用的读取器（数据根写目录、PNG 四角 alpha、
  `.gitattributes` 的 CRLF 豁免表）；
* `runtime/single_source.py` —— 同一件事的拼法/常量只许一处真值；
* `runtime/ui.py` —— 壳/页面/产物上的界面与接线；
* `runtime/gate_io.py` —— 门禁清单、编码、错误面、出厂白名单；
* `runtime/project.py` —— 仓库结构与事实面。

**执行顺序一字未变**：`registry.CHECKS` 是唯一出处，它仍按 `checks_runtime.check_xxx`
取名字，本文件把那 29 个名字原样再导出。分块只改"判据住哪"，不改判据、不改顺序、不改输出。

**为什么是显式再导出而不是 `import *`**：`import *` 只带公开名，`_png_corner_alphas` /
`_div_chain_parts` 这些下划线助手会漏 —— 而 `tests/unit/test_app_icon_corners.py`、
`tests/unit/test_artifacts.py` 与兼容聚合面 `checks.py` 都在按属性取它们。

本文件不持有任何判据正文，也不持有任何常量：抄一份就是第二个事实面。
"""

from __future__ import annotations

# 跨族共享助手：唯一定义在别的族模块，按「谁在用谁 import」接线（不复制定义）。
from .checks_audit import _BANNED_USER_VISIBLE  # noqa: F401
from .runtime._ast import (  # noqa: F401
    _div_chain_parts,
    _js_block_body,
    _path_chain_parts,
    _top_level_args,
)
from .runtime._shared import (  # noqa: F401
    _crlf_exempt_globs,
    _data_root_write_dirs,
    _png_corner_alphas,
)
from .runtime.gate_io import (  # noqa: F401
    _MIN_PATH_REFS,
    _MIN_RAISE_NODES,
    _MIN_ZERO_STATUS_CALLS,
    APPROVAL_GATED_TOOLS,
    check_console_encoding,
    check_error_message_paths_resolve,
    check_gate_full_commands_carry_budget,
    check_gate_step_lists_aligned,
    check_line_endings,
    check_ps1_encoding,
    check_role_whitelists_resolve,
    check_updater_beta_retired,
    check_zero_status_apierror_has_kind,
)
from .runtime.project import (  # noqa: F401
    _DATA_ROOT_EXEMPT,
    check_data_root_dirs_gitignored,
    check_health_data_root,
    check_milestone_alignment,
    check_safety_prompt,
    check_v1_v2_boundary,
)
from .runtime.single_source import (  # noqa: F401
    _UPDATER_CATCH_SITES,
    _UPDATER_FORBIDDEN_IN_CATCH,
    SINGLE_SOURCE_LITERALS,
    check_appearance_single_source,
    check_artifact_single_source,
    check_clamp_single_source,
    check_dependency_layering,
    check_local_service_port_single_source,
    check_pet_geometry_single_source,
    check_pet_hit_pad_single_source,
    check_single_source_literals,
    check_updater_failure_readout_has_one_owner,
)
from .runtime.ui import (  # noqa: F401
    _BUNDLED_COPY_ALLOWED,
    _BUNDLED_GENDERED,
    check_app_icon_frames,
    check_bundled_copy,
    check_ipc_sender_guard,
    check_pet_reload_state_replay,
    check_quit_smoke_restore,
    check_vocabulary,
    check_window_open_wiring,
)

__all__ = [
    # 判据（registry.CHECKS 按这些名字取）
    "check_app_icon_frames",
    "check_appearance_single_source",
    "check_artifact_single_source",
    "check_bundled_copy",
    "check_clamp_single_source",
    "check_console_encoding",
    "check_data_root_dirs_gitignored",
    "check_dependency_layering",
    "check_error_message_paths_resolve",
    "check_gate_step_lists_aligned",
    "check_gate_full_commands_carry_budget",
    "check_health_data_root",
    "check_ipc_sender_guard",
    "check_line_endings",
    "check_local_service_port_single_source",
    "check_milestone_alignment",
    "check_pet_geometry_single_source",
    "check_pet_hit_pad_single_source",
    "check_pet_reload_state_replay",
    "check_ps1_encoding",
    "check_quit_smoke_restore",
    "check_role_whitelists_resolve",
    "check_safety_prompt",
    "check_single_source_literals",
    "check_updater_beta_retired",
    "check_updater_failure_readout_has_one_owner",
    "check_v1_v2_boundary",
    "check_vocabulary",
    "check_window_open_wiring",
    "check_zero_status_apierror_has_kind",
    # 兼容面：`checks.py` 聚合面与两发单元测试按属性取的名字
    "APPROVAL_GATED_TOOLS",
    "SINGLE_SOURCE_LITERALS",
    "_BANNED_USER_VISIBLE",
    "_BUNDLED_COPY_ALLOWED",
    "_BUNDLED_GENDERED",
    "_DATA_ROOT_EXEMPT",
    "_MIN_PATH_REFS",
    "_MIN_RAISE_NODES",
    "_MIN_ZERO_STATUS_CALLS",
    "_UPDATER_CATCH_SITES",
    "_UPDATER_FORBIDDEN_IN_CATCH",
    "_crlf_exempt_globs",
    "_data_root_write_dirs",
    "_div_chain_parts",
    "_js_block_body",
    "_path_chain_parts",
    "_png_corner_alphas",
    "_top_level_args",
]
