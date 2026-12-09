"""cockpit kairon 聚合入口的路径钉住面。

kairon monorepo 在 `projects/knowledge/kairon`（不是 `projects/kairon`）。
旧实现硬编码后者, 于是 `cockpit kairon <pkg> ...` 每次都直接失败:

    error: Project directory `projects/kairon/packages/<pkg>` does not exist

而同一文件自己的用法说明印的是真路径 —— 声明与执行面不一致。
"""
from __future__ import annotations

import argparse
from unittest.mock import patch

from cockpit.commands import kairon


def test_kairon_dispatch_targets_knowledge_kairon(tmp_path) -> None:
    seen: dict = {}

    def fake_call(cmd, **kwargs):
        seen["cmd"] = cmd
        return 0

    with (
        patch.object(kairon, "_workspace_root", return_value=tmp_path),
        patch.object(kairon.subprocess, "call", fake_call),
    ):
        rc = kairon.cmd_kairon(argparse.Namespace(kairon_args=["codeanalyze", "status"]))

    assert rc == 0
    cmd = seen["cmd"]
    project = cmd[cmd.index("--project") + 1]
    assert project == str(tmp_path / "projects" / "knowledge" / "kairon" / "packages" / "codeanalyze")
    # 目标 monorepo 自带 workspace lock, 不加 --frozen 会回写它
    assert "--frozen" in cmd
    assert cmd[cmd.index("--frozen") + 1] == "codeanalyze"
