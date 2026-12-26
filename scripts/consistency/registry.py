"""CHECKS 注册表 —— 断言的**执行顺序**只有这一处。

从前顺序写在 main() 的函数调用里；现在是一张表。新尺子加在这里（并保持顺序：
便宜的、能早红的排前面），包装器只负责跑与汇总。
"""

from __future__ import annotations

from . import (
    checks_audit,
    checks_config,
    checks_docs,
    checks_domain,
    checks_install,
    checks_meta,
    checks_runtime,
    checks_storage,
)

CHECKS = (
    checks_install.check_pyproject,
    checks_install.check_requirements_scope,
    checks_meta.check_stale_identifiers,
    checks_config.check_config_contract,
    # 反向那半把（example 教的键必须有人读）紧挨正向放：两问是一对，分开摆就没人想起第二个
    checks_config.check_env_keys_have_readers,
    checks_config.check_startup_env_documented,
    checks_config.check_entrypoint_env_documented,
    checks_install.check_dependency_parity,
    checks_install.check_spec_runtime_vs_requirements,
    checks_docs.check_promised_artifacts,
    # 前端目录清单是生成物：手抄那张漏过 12+ 个文件，文档只好自称"别信"。这条钉住它
    # 与 `frontend/src` 一致，改了目录忘了重生成就在这里红。
    checks_docs.check_frontend_map_in_sync,
    # 前端源码里的 lint 豁免也要有人管：没理由的豁免等于把一条不变式交给下一个人重推。
    checks_docs.check_exhaustive_deps_exemptions_say_why,
    # 模块 README 的五节（入口/职责/依赖/接口/测试 + 「不管：」）是接手一个模块的唯一入口；
    # 没有尺子时它会慢慢少一节，读的人就得再去翻代码。
    checks_docs.check_module_readme_shape,
    checks_domain.check_core_no_domain_token,
    checks_domain.check_api_domain_seams,
    checks_meta.check_identity_implicit_reads_are_registered,
    checks_audit.check_audit_action_vocabulary,
    checks_meta.check_session_thread_write_seam,
    checks_storage.check_storage_db_has_no_business_tables,
    checks_storage.check_api_holds_no_sql,
    checks_storage.check_log_channels_unified,
    checks_storage.check_write_txn_ownership_inventory,
    checks_runtime.check_data_root_dirs_gitignored,
    checks_runtime.check_app_icon_frames,
    checks_storage.check_single_text_extractor,
    checks_domain.check_domain_isolation,
    checks_runtime.check_safety_prompt,
    checks_runtime.check_line_endings,
    checks_runtime.check_ps1_encoding,
    checks_runtime.check_console_encoding,
    checks_docs.check_readme_quickstart,
    checks_docs.check_readme_headline_numbers,
    checks_runtime.check_milestone_alignment,
    checks_runtime.check_v1_v2_boundary,
    checks_docs.check_doc_references,
    checks_docs.check_doc_links,
    checks_docs.check_markdown_table_shape,
    checks_audit.check_citation_reachability,
    checks_docs.check_doc_freshness,
    checks_docs.check_doc_header_matches_last_touch,
    checks_audit.check_audit_index_in_sync,
    checks_meta.check_version_parity,
    checks_meta.check_update_feed,
    checks_meta.check_changelog,
    checks_meta.check_coverage_threshold,
    checks_config.check_dead_config,
    checks_runtime.check_dependency_layering,
    checks_config.check_env_example_models,
    checks_install.check_installer_scope,
    checks_install.check_lockfile_parity,
    checks_install.check_lock_platform_markers,
    checks_install.check_capability_matrix,
    checks_meta.check_eval_harness_api_paths,
    checks_meta.check_ci_host_python_stdlib_only,
    checks_runtime.check_artifact_single_source,
    checks_runtime.check_single_source_literals,
    checks_runtime.check_appearance_single_source,
    # A-9 归一：桌宠几何常数前端只 import 壳的唯一出处、不许手抄（与 appearance 同族）
    checks_runtime.check_pet_geometry_single_source,
    # A-9b 归一：命中外扩 PET_HOT_PAD 跨进程同一数（壳的转发闸跑在页面判定之前，分家即死带）
    checks_runtime.check_pet_hit_pad_single_source,
    #: A-11：工作区夹取数学唯一出处（state/windows 三份近亲写法归一到纯层）
    checks_runtime.check_clamp_single_source,
    #: A-7：重载换代后壳页状态同一起点（did-finish-load 复位 + 页面 pull 首值）
    checks_runtime.check_pet_reload_state_replay,
    #: A-10：新开窗外送唯一判据（http/https → shell.openExternal，接线不许内联 scheme）
    checks_runtime.check_window_open_wiring,
    #: A-3：IPC 逐通道 sender 锁（19×fromOwnWindow + renderer-ready 严锁，按注册分段自动纳入新通道）
    checks_runtime.check_ipc_sender_guard,
    #: A-4：/api/health 报 data_root 且只准走 user_data_root（含行为测试在场的钉子）
    checks_runtime.check_health_data_root,
    #: quit 冒烟：process.exit 不跑 finally —— 失败也必须先回写探针再按旗收场
    checks_runtime.check_quit_smoke_restore,
    checks_runtime.check_zero_status_apierror_has_kind,
    checks_runtime.check_error_message_paths_resolve,
    # 盯接线而不是盯判据：判据由 shell/scripts/test-update-feedback.cjs 自己测，
    # 这条问的是"接线有没有绕过判据"（catch 里的第二个主人、导出了没人调）
    checks_runtime.check_updater_failure_readout_has_one_owner,
    #: beta/预发布入口退役：固定 latest + allowPrerelease=false，托盘/页面不再留必 404 选项
    checks_runtime.check_updater_beta_retired,
    # 门禁步骤清单的自洽（迁移前是 gate.py 那三份名单，漏登记过一次才立的尺子）
    checks_runtime.check_gate_step_lists_aligned,
    # 全量档要跑得进 5 分钟：文档里教人跑 --full 的命令必须自带整趟墙钟预算
    checks_runtime.check_gate_full_commands_carry_budget,
    checks_runtime.check_local_service_port_single_source,
    checks_storage.check_dangling_write_txns,
    checks_storage.check_shape_migration_ddl,
    # A-2：bootstrap 声明面之外的那处补列（checkpoints.created_at）要有对偶的老形态
    # 升级测试，且测试不许自带第二套 ALTER —— 镜像 test_legacy_schema_upgrade 的纪律
    checks_storage.check_checkpoint_clock_upgrade_test,
    checks_runtime.check_bundled_copy,
    checks_runtime.check_vocabulary,
    checks_runtime.check_role_whitelists_resolve,
    checks_audit.check_us_traceability,
)
