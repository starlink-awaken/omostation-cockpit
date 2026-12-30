"""cockpit.commands.knowledge — KOS 知识检索治理入口.

暴露 KOS (5193 篇索引) 的核心能力:
  search   — 语义搜索 (通过 kos_proxy HTTP)
  status   — KOS 服务健康 (REST API port 8766)
  stats    — 索引覆盖率/新鲜度统计

设计: KISS — 通过 kos_proxy 复用已有 HTTP 通道, 不重写 KOS 逻辑.
DRY: 复用 cockpit.kos_proxy 的 _get_client / KOS_API_URL 配置.
"""

from __future__ import annotations

import argparse
import json
import os
from urllib import request as urlrequest
from urllib.error import HTTPError, URLError

from cockpit.kos_proxy import kos_health_identity, kos_health_ready

from .base import _get_console, _get_err, _panel

KOS_API_URL = os.environ.get("KOS_API_URL", "http://localhost:8766")


def _safe_urlopen(url: str, timeout: float = 5.0):
    """只允许 http/https 的内部 urlopen 包装."""
    if not url.startswith(("http://", "https://")):
        raise ValueError(f"不支持的 URL scheme: {url}")
    return urlrequest.urlopen(url, timeout=timeout)  # noqa: S310


def _kos_health() -> tuple[int | None, object]:
    """Read the canonical v1 readiness endpoint, including typed HTTP 503."""
    try:
        with _safe_urlopen(f"{KOS_API_URL}/api/v1/health", timeout=2.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            return exc.code, None
    except (URLError, OSError, ValueError):
        return None, None


def _kos_available() -> bool:
    """KOS v1 is usable, not merely reachable."""
    code, data = _kos_health()
    return code == 200 and kos_health_ready(data)


def _kos_port_conflict() -> str | None:
    """Do not confuse a real but unready KOS with a different service."""
    code, data = _kos_health()
    if code == 200 and not kos_health_identity(data):
        return "端口响应不符合 KOS v1 就绪契约 (可能为其他服务或旧版 KOS)"
    return None


def cmd_knowledge_search(args: argparse.Namespace) -> int:
    """cockpit knowledge search <query> — KOS & 知识复合体双擎混合检索."""
    query = getattr(args, "query", None)
    if not query:
        _get_err().print('[red]❌ 请提供搜索词: cockpit knowledge search "借调政策"[/red]')
        return 1

    console = _get_console()
    limit = getattr(args, "limit", 5)
    results: list[dict] = []
    source_tag = "KOS HTTP"

    # 1. 尝试 KOS REST API (在线模式)
    if _kos_available():
        import urllib.parse

        encoded = urllib.parse.quote(query)
        url = f"{KOS_API_URL}/api/v1/search?q={encoded}&mode=hybrid&limit={limit}"
        try:
            with _safe_urlopen(url, timeout=10.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                results = data.get("results") or data.get("documents") or []
        except Exception:
            results = []

    # 2. 离线/直连模式: 自动走 UnifiedKnowledgeRetriever
    if not results:
        try:
            import sys
            from pathlib import Path

            from cockpit.env_resolver import get_workspace_root

            # Auto-locate workspace projects/knowledge/src
            ws_knowledge_src = get_workspace_root() / "projects" / "knowledge" / "src"
            if ws_knowledge_src.exists() and str(ws_knowledge_src) not in sys.path:
                sys.path.insert(0, str(ws_knowledge_src))

            from knowledge.retrieval import UnifiedKnowledgeRetriever

            retriever = UnifiedKnowledgeRetriever()
            retrieved = retriever.retrieve(query, limit=limit)
            source_tag = "Unified Hybrid (Local Engine)"
            results = [
                {
                    "title": r.title,
                    "score": r.score,
                    "source": f"{r.source} [{r.zone}]",
                    "snippet": r.snippet,
                    "doc_id": r.doc_id,
                }
                for r in retrieved
            ]
        except Exception as exc:
            _get_err().print(f"[yellow]⚠️ 本地知识引擎回退提示: {exc}[/yellow]")

    if not results:
        console.print(f'[yellow]🔍 未找到与 "{query}" 相关的知识[/yellow]')
        return 0

    console.print(
        _panel(
            f"[bold cyan]📚 知识复合体搜索 · {len(results)} 条结果[/bold cyan]\n"
            f"[dim]查询: {query}  ·  引擎: {source_tag}[/]",
            "cyan",
        )
    )

    from rich import box as rich_box
    from rich.table import Table

    table = Table(box=rich_box.ROUNDED, header_style="bold cyan")
    table.add_column("#", style="dim", width=3)
    table.add_column("标题", style="bold", no_wrap=False)
    table.add_column("相关度", style="green", width=8)
    table.add_column("来源与域", style="dim", no_wrap=False)

    for i, r in enumerate(results, 1):
        title = r.get("title") or r.get("doc_id") or "未知"
        score = r.get("score") or r.get("similarity") or 0
        source = r.get("source") or r.get("path") or ""
        score_pct = f"{float(score) * 100:.0f}%" if isinstance(score, (int, float)) and score <= 1.0 else f"{score:.2f}"
        table.add_row(str(i), str(title)[:60], score_pct, str(source)[:40])
    console.print(table)
    return 0


def cmd_knowledge_status(args: argparse.Namespace) -> int:
    """cockpit knowledge status — KOS 服务健康状态."""
    console = _get_console()

    code, health = _kos_health()
    if code != 200 or not kos_health_ready(health):
        if kos_health_identity(health):
            console.print(f"[yellow]⚠️ KOS 服务可达，但索引未就绪 ({KOS_API_URL})[/yellow]")
        else:
            console.print(f"[red]❌ KOS 服务不可用或就绪契约不兼容 ({KOS_API_URL})[/red]")
            console.print("[dim]   本机启动（使用已安装 KOS Web 依赖的 Python）:[/dim]")
            console.print("[dim]   python -m uvicorn kos.web.app:app --host 127.0.0.1 --port 8766[/dim]")
        return 1

    assert isinstance(health, dict)

    console.print(
        _panel(
            f"[bold green]✅ KOS 服务在线[/bold green]\n"
            f"端点: {KOS_API_URL}\n"
            f"状态: {health.get('status', 'unknown')}\n"
            f"版本: {health.get('version', 'unknown')} · 数据: {health.get('data_state', 'unknown')}",
            "green",
        )
    )
    return 0


def cmd_knowledge_stats(args: argparse.Namespace) -> int:
    """cockpit knowledge stats — KOS 索引统计."""
    console = _get_console()

    if not _kos_available():
        console.print(f"[red]❌ KOS 服务离线 ({KOS_API_URL})[/red]")
        return 1

    try:
        with _safe_urlopen(f"{KOS_API_URL}/api/v1/stats", timeout=10.0) as resp:
            stats = json.loads(resp.read().decode("utf-8"))
    except (URLError, OSError, json.JSONDecodeError) as exc:
        _get_err().print(f"[red]❌ 获取 KOS 统计失败: {exc}[/red]")
        return 1

    from rich import box as rich_box
    from rich.table import Table

    console.print(_panel("[bold cyan]📊 KOS 索引统计[/bold cyan]", "cyan"))
    table = Table(box=rich_box.ROUNDED, header_style="bold cyan")
    table.add_column("指标", style="cyan")
    table.add_column("值", style="bold")
    for key, val in stats.items():
        if isinstance(val, (dict, list)):
            val = json.dumps(val, ensure_ascii=False)[:60]
        table.add_row(str(key), str(val))
    console.print(table)
    return 0


def cmd_knowledge(args: argparse.Namespace) -> int:
    """cockpit knowledge — KOS 知识检索治理入口."""
    sub = getattr(args, "knowledge_command", None)
    if sub == "search":
        return cmd_knowledge_search(args)
    if sub == "status":
        return cmd_knowledge_status(args)
    if sub == "stats":
        return cmd_knowledge_stats(args)

    # 无子命令: 显示概览
    console = _get_console()
    console.print(_panel("[bold cyan]📚 KOS 知识检索 (5193 篇索引)[/bold cyan]", "cyan"))
    if _kos_available():
        console.print("[green]✅ KOS 服务在线[/green]")
    else:
        console.print(f"[yellow]⚠️  KOS 服务离线 ({KOS_API_URL})[/yellow]")
        conflict = _kos_port_conflict()
        if conflict:
            console.print(f"[red]   {conflict}[/red]")
            console.print("[dim]   端口冲突: runtime 服务抢占了 8766 (port-registry 归属 kos-rest-api)[/dim]")
            console.print("[dim]   解决: 停 runtime 服务, 或 KOS 改用其他端口 + 改 KOS_API_URL 环境变量[/dim]")
    console.print("\n[bold]可用子命令:[/]")
    console.print('  [cyan]cockpit knowledge search "查询词"[/]  — 语义搜索')
    console.print("  [cyan]cockpit knowledge status[/]            — 服务健康")
    console.print("  [cyan]cockpit knowledge stats[/]             — 索引统计")
    return 0
