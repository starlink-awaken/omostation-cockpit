#!/usr/bin/env bash
# Cockpit 最短路径演示。
# 运行：cd omostation-cockpit && uv run bash examples/cockpit_demo.sh
set -euo pipefail

echo "== 1. 全景地图 =="
uv run cockpit help

echo
echo "== 2. 记忆状态 =="
uv run cockpit memory status --json || uv run cockpit memory status || true

echo
echo "== 3. BOS 路由解析 =="
uv run cockpit bos resolve bos://memory/mos/status || echo "(目标未注册时的提示)"

echo
echo "== 4. 治理门禁 =="
uv run cockpit gac || echo "(门禁需在完整工作区上下文执行)"
