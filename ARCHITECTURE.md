---
type: ssot
last_updated: 2026-09-04
last-reviewed: 2026-09-18
owner: governance-team
lifecycle: entry
status: active
---

# cockpit — Architecture

> **Layer**: L3 入口层  
> **Role**: 统一人类入口 / Agent 桥接层 / CLI + MCP + Web  
> **Stack**: Python 3.13+, uv, FastAPI, rich  
> **Health**: See local CI and runtime probes
> **SSOT**: 运行时健康、测试通过率、入口/工具计数以本项目 CI、运行时探针和 workspace governance SSOT 为准
>
> 系统全景参见：[`https://github.com/starlink-awaken/omostation/blob/main/docs/PANORAMA.md`](https://github.com/starlink-awaken/omostation/blob/main/docs/PANORAMA.md)

---

## 1. 内部架构

```mermaid

graph LR
    Human((Human))
    CLI[cockpit CLI]
    MCP[cockpit MCP]
    Web[cockpit HTTP :8090]
    Agora[agora :7431]
    L4[l4-kernel]
    L2[kairon/omo]

    Human --> CLI
    Human --> Web
    Agent -->|stdio deprecated| MCP
    CLI -->|subprocess| Agora
    Web -->|FastAPI| Agora
    MCP -->|mcp_stdio via agora| Agora
    Agora --> L2
    CLI -->|cards --check| L4

```

## 2. 入口

| Type | Entry | Port / Notes |
|:--|:--|:--|
| CLI | `cockpit / workspace` | 25+ 子命令 |
| MCP stdio | `cockpit-mcp` (`cockpit.agent_runtime_mcp_server:main`) | ~MCP tools (见 project-registry.yaml) |
| HTTP | `cockpit-dashboard` | :8090 |

## 3. 核心模块

| Module | Responsibility |
|:--|:--|
| `src/cockpit/cli.py` | argparse CLI dispatcher |
| `src/cockpit/agent_runtime_mcp_server.py` | MCP server: research/status/L4-bridge |
| `src/cockpit/dashboard_server.py` | FastAPI Web dashboard |
| `src/cockpit/storage.py` | SQLite persistence with IDataAccess |
| `src/cockpit/commands/research.py` | Research lifecycle |
| `src/cockpit/governance/` | Cards checks / L4 bridge |

## 4. 运行态路径

知识行动回执的读取与写入统一按 ADR-0456 在调用时解析 `OMOSTATION_STATE_ROOT/.omo`（未声明时保留历史 checkout 回退）。两个独立发行代共用同一显式 state root 时，读取相同的 OMO append-only 日志；显式 state root 必须先由部署流程创建为目录；配置错误返回 unavailable，不创建替代根、不回退到代码目录。这不迁移旧日志，不自建行动台账，不改变任务派发授权。

## 5. 测试

```bash
cd projects/cockpit && uv run pytest tests/ -q
```

## 架构概览

参见工作区架构概览图：[`https://github.com/starlink-awaken/omostation/blob/main/docs/ARCHITECTURE-DIAGRAM.md`](https://github.com/starlink-awaken/omostation/blob/main/docs/ARCHITECTURE-DIAGRAM.md)
