"""cockpit.commands.kairon — kairon 知识引擎 monorepo 聚合入口。"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from cockpit.env_resolver import get_workspace_root as _get_workspace_root


def _workspace_root() -> Path:
    return _get_workspace_root()


# package 别名 -> (project 子目录, script 名)
_KAIRON_PACKAGES = {
    "kos": ("packages/kos", "kos"),
    "eidos": ("packages/eidos", "eidos"),
    "iris": ("packages/iris", "iris"),
    "code": ("packages/codeanalyze", "codeanalyze"),
    "codeanalyze": ("packages/codeanalyze", "codeanalyze"),
    "ontoderive": ("packages/ontoderive", "ontoderive"),
    "minerva": ("packages/minerva", "minerva"),
    "kronos": ("packages/kronos", "kronos"),
    "sophia": ("packages/sophia", "sophia"),
}

_PACKAGE_HELP = "kos, eidos, iris, code, ontoderive, minerva, kronos, sophia"


def cmd_kairon(args: argparse.Namespace) -> int:
    """kairon monorepo 聚合入口：cockpit kairon <package> <args>..."""
    kairon_args = list(getattr(args, "kairon_args", []))
    if not kairon_args:
        print("用法: cockpit kairon <package> <args>...")
        print(f"支持的 package: {_PACKAGE_HELP}")
        return 1

    package = kairon_args[0]
    extra = kairon_args[1:]
    mapping = _KAIRON_PACKAGES.get(package)
    if mapping is None:
        print(f"[red]未知 kairon package: {package}[/red]")
        print(f"支持的 package: {_PACKAGE_HELP}")
        return 1

    rel_path, script = mapping
    # kairon monorepo 在 projects/knowledge/kairon（不是 projects/kairon ——
    # 后者已不存在）。旧路径让 `cockpit kairon <pkg> ...` 每次都直接失败:
    #   error: Project directory `projects/kairon/packages/<pkg>` does not exist
    project_path = _workspace_root() / "projects" / "knowledge" / "kairon" / rel_path
    cmd = ["uv", "run", "--project", str(project_path.resolve()), "--frozen", script] + extra
    return subprocess.call(cmd)
