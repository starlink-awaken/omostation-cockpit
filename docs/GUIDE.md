# Cockpit 引导与使用手册

> L3 统一入口：一个 CLI / MCP / Web 面，覆盖工作区大部分操作。

## 这是什么

Cockpit 是**唯一面向人的入口面**：把研究、记忆、治理、链路、BOS 路由等能力收敛到一个 CLI
（并有配套 Web 控制台 [`omostation-cockpit-ui`](../README.md)）。跨层调用走 Agora 网格，
治理状态变更走 OMO。

## 安装

```bash
uv sync
```

## 快速开始

```bash
uv run cockpit help          # 看全景分组目录
uv run cockpit quickstart    # 交互式上手
uv run cockpit demo          # 跑一遍演示
```

## 命令地图

```bash
cockpit help                       # 分组目录
cockpit help memory · cockpit help bos   # 按主题查
cockpit memory status --json       # 记忆状态
cockpit research "主题"            # 研究
cockpit gac                        # 治理门禁
cockpit agent status               # Agent 状态
cockpit chain list                 # 链路清单
cockpit chain run <id> --dry-run   # 预演链路
cockpit bos resolve bos://memory/mos/status
cockpit spine sign · diff · distill · replay
cockpit quickstart · demo
```

## 示例

- [`../examples/cockpit_demo.sh`](../examples/cockpit_demo.sh) —— 从 `help` 到 `bos resolve` 的最短路径。

## 常见任务

| 想做 | 命令 |
|---|---|
| 查工作区能力 | `cockpit help` |
| 跑治理门禁 | `cockpit gac` |
| 解析一条 BOS 路由 | `cockpit bos resolve <uri>` |
| 提交一次署名 Diff | `cockpit spine sign` |

## 延伸阅读

- [README.md](../README.md) · [ARCHITECTURE.md](../ARCHITECTURE.md)
- [docs/API.md](API.md) · [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md)
- Web 控制台：仓库 `omostation-cockpit-ui`
