"""发布档门禁：在常规 `--full` 之外，把分钟级重步逐个跑一遍。

为什么单独一个入口（2026-12-27 用户口径）：最贵的一步是覆盖率趟
（`pytest_with_evidence.py --lane coverage`，本机约 5 分钟），而它只产出
`docs/gate-readings.json` 与 README 的覆盖率徽章。把它挂在每笔提交上，
一次反馈就会越过 5 分钟；所以现在分两档（同机实测：默认档 58.7s、`--full` 69.2s）：

  · `--full`：大重构与发布前的标准档，不含标了 `release` 的步，分钟级以内；
  · 本脚本：发布新版本时再跑，逐个执行清单里 `"release": true` 的步。

清单仍是唯一出处：哪些步算发布档、顺序、超时、读数槽全由 `gate-manifest.json` 决定，
这里不抄第二份名单。每步走 runner 自己的 `--step`，所以并行标记、读数应用、超时
与日志格式都与整趟门禁完全一致。

用法：

    .venv\\Scripts\\python.exe scripts/gate_release.py            # 跑全部 release 步
    .venv\\Scripts\\python.exe scripts/gate_release.py --list     # 只列计划
    .venv\\Scripts\\python.exe scripts/gate_release.py --only pytest(覆盖率)

退出码：0 全过；1 有步骤红（停在第一个红步）；2 清单里没有 release 步（假绿，直接红）。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys

for _stream in (sys.stdout, sys.stderr):
    # 与 runner 同一条纪律：Windows 控制台是 GBK，不重配就会在打 ✓/❌ 时抛编码错。
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

MANIFEST = pathlib.Path(__file__).resolve().parent.parent / "gate-manifest.json"


def _root_of(manifest: pathlib.Path) -> pathlib.Path:
    """根 = 含清单的目录（与 runner 同一条纪律），不是脚本所在目录。"""
    return manifest.resolve().parent


def _runner_of(root: pathlib.Path) -> pathlib.Path:
    return root / "dev-skills" / "scripts" / "gate.py"


def release_steps(manifest: pathlib.Path) -> list[dict]:
    data = json.loads(manifest.read_text(encoding="utf-8"))
    return [s for s in data.get("steps", []) if s.get("release")]


def plan_release_steps(manifest: pathlib.Path, only: list[str]) -> tuple[list[dict] | None, str]:
    """返回 (要跑的步, 错误说明)。零步与点名不存在都算错误 —— 零步 = 假绿。"""
    steps = release_steps(manifest)
    if not steps:
        return None, "清单里没有任何 `release: true` 的步 —— 发布档什么都不会跑（零步 = 假绿）"
    if only:
        known = {s["name"] for s in steps}
        missing = [n for n in only if n not in known]
        if missing:
            return None, (
                f"不在发布档里：{', '.join(missing)}\n"
                f"   可选：{', '.join(s['name'] for s in steps)}"
            )
        steps = [s for s in steps if s["name"] in only]
    return steps, ""


def main() -> int:
    parser = argparse.ArgumentParser(description="发布档门禁：跑清单里标了 release 的步")
    parser.add_argument("--manifest", default=str(MANIFEST), help="项目门禁清单（根 = 它所在目录）")
    parser.add_argument("--list", action="store_true", help="只列计划不跑")
    parser.add_argument("--only", action="append", default=[], help="只跑指定名字的步（可重复）")
    args = parser.parse_args()

    manifest = pathlib.Path(args.manifest)
    root = _root_of(manifest)
    runner = _runner_of(root)
    steps, why = plan_release_steps(manifest, args.only)
    if steps is None:
        print(f"❌ {why}")
        return 2

    print(f"发布档计划（{len(steps)} 步，按清单顺序）：")
    for s in steps:
        print(f"  - {s['name']}  (timeout {s.get('timeout', '?')}s)")
    if args.list:
        return 0

    failed: list[str] = []
    for i, step in enumerate(steps, 1):
        name = step["name"]
        print(f"\n[{i}/{len(steps)}] {name} ...", flush=True)
        rc = subprocess.run(
            [sys.executable, str(runner), "--manifest", str(manifest), "--step", name],
            cwd=root,
        ).returncode
        if rc != 0:
            print(f"[{i}/{len(steps)}] ✗ {name} 失败（exit {rc}）")
            failed.append(name)
            break
        print(f"[{i}/{len(steps)}] ✓ {name}")

    if failed:
        print(f"\n❌ 发布档失败，停在：{', '.join(failed)}")
        return 1
    print("\n✓ 发布档全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
