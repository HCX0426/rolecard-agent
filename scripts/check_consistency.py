"""Repo consistency check. Run in CI and before every commit.

Why this exists: as the project went through several rounds of revision, documents and
code drifted apart (a renamed config key still referenced in a docstring, stale project
names, requirements files pulling in scope the version does not need). Eyeballing does
not catch these - the checker caught one on its very first run.

Usage:
    python scripts/check_consistency.py        # exits 1 on failure, 0 on pass

**这一文件是薄包装器**（快照批次 5「拆包」那一格的第一刀，2026-10-07）：
判据本体住 `scripts/consistency/`
包（core = 共享状态与遍历；checks_* 八族模块 = 判据正文，checks.py 只是兼容聚合面；
registry = CHECKS 执行顺序；条数以 `assertions:` 为准）。
行为契约不变：同样的断言、同样的输出、退出码 1 = 有红。

兼容面（按 `import check_consistency` 拿属性的历史消费者，读与写都转发到 checks）：

* ``tests/unit/test_app_icon_corners.py`` → ``_png_corner_alphas``
* ``tests/unit/test_ci_host_python_imports.py`` → ``check_ci_host_python_stdlib_only``
  与 ``_imported_modules``
* ``tests/unit/test_artifacts.py`` → ``check_artifact_single_source`` 与
  ``_div_chain_parts``
* ``scripts/tools/build_audit_index.py`` → ``_TARGET_HEAD_RE`` / ``_TARGET_ROW_RE``
"""

from __future__ import annotations

import importlib
import sys
import types

from consistency import core

# 唯一的静态 from-import 消费者（build_audit_index.py）要的两个正则 —— 显式再导出，
# mypy 才看得见；其余历史消费者走下面的转发。
from consistency.checks_audit import _TARGET_HEAD_RE, _TARGET_ROW_RE  # noqa: F401
from consistency.registry import CHECKS


class _ForwardingModule(types.ModuleType):
    """读与写都转发到判据真正住的那些模块。

    既有测试不止**读**属性（``cc._png_corner_alphas``），还**写**
    （``monkeypatch.setattr(cc, "ROOT", repo)``、``cc.out = …``、``cc.fails.clear()``）——
    只转发读，替身就打不到判据那一侧，测试会假绿。

    **P3-9 按主题细分之后，写必须广播**：判据正文散在 `checks_install` / `checks_audit`
    / … 八个模块里，每个模块 `from .core import ROOT, fails, out` 是**把名字绑进自己的
    命名空间** —— 只改 `checks`（聚合面）或只改 `.core`（对象持有者），`check_app_icon_frames`
    读到的仍是它自己模块里那个旧 `ROOT`。所以：凡是名字出现在这些模块里的，逐个写过去；
    一个都没有才落在本模块（main/CHECKS 等自己的名字）。

    `runtime` 那一族又往下按主题分了一层（`consistency.runtime.{single_source,ui,gate_io,
    project}`）：**真正读 `ROOT` 的是子包里的模块**，`checks_runtime` 现在只是再导出薄壳、
    自己并不持有 `ROOT`。所以列表里要连子模块一起写 —— 少写一个，替身就打不到那一侧，
    `test_app_icon_corners.py` 会假绿（它断言"白底那一版必须判红"，打不到就永远判绿）。
    """

    def _targets(self) -> list:
        import consistency.core as _core

        mods = [_core]
        for name in (
            "checks",
            "checks_audit",
            "checks_config",
            "checks_docs",
            "checks_domain",
            "checks_install",
            "checks_meta",
            "checks_runtime",
            "runtime",
            "runtime._ast",
            "runtime._shared",
            "runtime.gate_io",
            "runtime.project",
            "runtime.single_source",
            "runtime.ui",
            "checks_storage",
        ):
            try:
                mods.append(importlib.import_module(f"consistency.{name}"))
            except Exception:  # noqa: BLE001 - 少一个族不该让转发整个炸掉
                continue
        return mods

    def __getattr__(self, name: str):  # PEP 562
        import consistency.checks as _checks

        return getattr(_checks, name)

    def __setattr__(self, name: str, value: object) -> None:
        wrote = False
        for mod in self._targets():
            if hasattr(mod, name):
                setattr(mod, name, value)
                wrote = True
        if not wrote:
            super().__setattr__(name, value)


# 换类前先确认本模块真的注册在 sys.modules 里：build_audit_index.py 用合成名
# （"cc_for_index"）按路径加载本文件，那种实例不在 sys.modules、也不需要转发。
_self = sys.modules.get(__name__)
if _self is not None:
    _self.__class__ = _ForwardingModule


def main() -> int:
    for check in CHECKS:
        check()

    print("\n--- WARNS ---（不进红，但也不假装没看见）")
    for item in core.warns or ["none"]:
        print("  " + item)

    print("\n--- FAILS ---")
    for item in core.fails or ["none"]:
        print("  " + item)

    # The count is reported here rather than quoted in the docs: a hard-coded number in
    # prose goes stale the moment a check is added, which is the exact failure mode this
    # script exists to prevent.
    print(f"\nassertions: {core.passed} passed, {len(core.fails)} failed")
    print("RESULT:", "PASS" if not core.fails else f"{len(core.fails)} FAILING CHECK(S)")
    return 0 if not core.fails else 1


if __name__ == "__main__":
    sys.exit(main())
