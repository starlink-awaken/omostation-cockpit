"""cockpit.commands.calendar — 多维日历感知与督办闭环 (BET-Y1Q4-T7-02).

ICS (RFC 5545 子集) 零依赖解析 → 会前速递简报；会议转写文本 → 核心议题
+ 交办事项（责任人与时间节点标注）督办清单；督办事项经 bc-os signal_router
投递入库 Cockpit 待办。确定性规则实现，真实 CalDAV/腾讯会议/钉钉通道属
部署配置（本模块消费注入的 ICS 与转写文本）。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

console = Console()


def _ws() -> Path:
    cur = Path(__file__).resolve()
    for parent in cur.parents:
        if (parent / "docs" / "project-registry.yaml").is_file():
            return parent
    return Path.cwd()


# ── ICS 解析 (RFC 5545 子集) ─────────────────────────────────────────

_ICS_DT = re.compile(r"^DTSTART[^:]*:(\d{8}(?:T\d{6}Z?)?)$")
_ICS_DTEND = re.compile(r"^DTEND[^:]*:(\d{8}(?:T\d{6}Z?)?)$")
_ICS_SUMMARY = re.compile(r"^SUMMARY[^:]*:(.*)$")
_ICS_LOCATION = re.compile(r"^LOCATION[^:]*:(.*)$")


def _fmt_dt(raw: str) -> str:
    if len(raw) >= 15:
        return f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]} {raw[9:11]}:{raw[11:13]}"
    if len(raw) == 8:
        return f"{raw[0:4]}-{raw[4:6]}-{raw[6:8]}"
    return raw


def parse_ics(text: str) -> list[dict[str, str]]:
    """Parse VEVENT blocks from ICS text (SUMMARY/DTSTART/DTEND/LOCATION/DESCRIPTION)."""
    events: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    desc: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "BEGIN:VEVENT":
            cur, desc = {}, []
            continue
        if line == "END:VEVENT":
            if cur is not None:
                cur["description"] = "\n".join(desc).strip()
                events.append(cur)
            cur = None
            continue
        if cur is None:
            continue
        if m := _ICS_SUMMARY.match(line):
            cur["summary"] = m.group(1).strip()
        elif m := _ICS_DT.match(line):
            cur["dtstart"] = _fmt_dt(m.group(1))
        elif m := _ICS_DTEND.match(line):
            cur["dtend"] = _fmt_dt(m.group(1))
        elif m := _ICS_LOCATION.match(line):
            cur["location"] = m.group(1).strip()
        elif line.startswith("DESCRIPTION"):
            desc.append(line.split(":", 1)[-1] if ":" in line else "")
    return events


# ── 会前速递简报 ──────────────────────────────────────────────────────

_PREP_HINTS = [
    ("评审|审查|评审会", ["相关方案文档", "上轮评审遗留问题清单"]),
    ("招标|采购|报价", ["预算审批单", "供应商对比表"]),
    ("进度|周报|例会", ["本周进展摘要", "风险与阻塞项列表"]),
    ("架构|技术|系统", ["架构图最新版", "ADR 决策记录"]),
]


def prebrief(event: dict[str, str]) -> dict[str, Any]:
    """会前速递简报：时间/地点/议题要点/建议准备材料（规则生成）。"""
    title = event.get("summary", "(未命名会议)")
    hints: list[str] = []
    for pat, materials in _PREP_HINTS:
        if re.search(pat, title):
            hints.extend(materials)
    if event.get("description"):
        hints.append("会议 DESCRIPTION 中的附件与议程逐项预读")
    if not hints:
        hints = ["会议目标一句话（组织者处确认）", "相关干系人清单"]
    return {
        "title": title,
        "when": event.get("dtstart", ""),
        "end": event.get("dtend", ""),
        "location": event.get("location", ""),
        "agenda_points": [s.strip() for s in event.get("description", "").split("。") if s.strip()][:3],
        "prep_materials": hints,
    }


# ── 转写文本 → 交办事项与决策要点 ────────────────────────────────────

_ACTION_VERBS = r"(?:落实|跟进|牵头|负责|完成|提交|梳理|输出|反馈|组织|协调|编制|推动|复审|报送|上报|召开|审定)"
_RESPONSIBLE = r"([\u4e00-\u9fff]{2,4}(?:处|科|室|中心|组|团队|部门)|Principal|[A-Z][a-z]+)"
_CN = "[一二三四五六七八九十〇两]"
_TIME_HINT = (
    r"(?:(?:[本下]周[一二三四五六日]|本周|下周|本月|月底|周[一二三四五六日]|[一二三四五六七八九十]+月底|\d{1,2}月底)[之]?前"
    rf"|(?:\d{{1,2}}|{_CN}{{1,3}})月(?:\d{{1,2}}|{_CN}{{1,3}})[日号][之]?前"
    r"|(\d+) 个?工作日[之]?内"
    rf"|下周[一二三四五六日](?:上午|下午)?(?:\d{{1,2}}|{_CN}{{1,3}})点"
    r")"
)

def _resolve_deadline(raw: str) -> str:
    """时限文本 → YYYY-MM-DD; 解析不了返回空串(留人工确认)。

    支持 YYYY年M月D日 / M月D日(缺年: 今年, 已过顺延明年) / 本周X / 下周X /
    N 个工作日内(粗略 N+2 天)。会议口述里中文数字与周几最常见(全链路实测:
    「十月十日前」「本周五」此前都落不了账)。
    """
    import datetime as _dt

    today = _dt.date.today()

    def _num(x: str) -> int:
        if x.isdigit():
            return int(x)
        total = 0
        for ch in x:
            if ch == "十":
                total = total * 10 if total else 10
            elif ch in "一二三四五六七八九":
                total = total * 10 + "一二三四五六七八九".index(ch) + 1
        return total

    m = re.search(r"(\d{4})年([\d一二三四五六七八九十]{1,3})月([\d一二三四五六七八九十]{1,3})日", raw or "")
    if m:
        try:
            return _dt.date(int(m.group(1)), _num(m.group(2)), _num(m.group(3))).isoformat()
        except ValueError:
            return ""
    m = re.search(r"([\d一二三四五六七八九十]{1,3})月底", raw or "")
    if m:  # 「十月底前」: 口述最常见的模糊期限, 取当月最后一天
        try:
            mo = _num(m.group(1))
            year = today.year if mo >= today.month else today.year + 1
            import calendar as _cal

            return _dt.date(year, mo, _cal.monthrange(year, mo)[1]).isoformat()
        except ValueError:
            return ""
    m = re.search(r"([\d一二三四五六七八九十]{1,3})月([\d一二三四五六七八九十]{1,3})日", raw or "")
    if m:
        try:
            d = _dt.date(today.year, _num(m.group(1)), _num(m.group(2)))
        except ValueError:
            return ""
        if d < today:
            d = d.replace(year=d.year + 1)
        return d.isoformat()
    m = re.search(r"([本下])周([一二三四五六日天])", raw or "")
    if m:
        cn = "一二三四五六日"
        target = cn.index("日" if m.group(2) == "天" else m.group(2)) + 1
        ahead = (target - today.isoweekday()) % 7
        if m.group(1) == "下":
            ahead += 7
        elif ahead == 0:
            ahead = 7
        return (today + _dt.timedelta(days=ahead)).isoformat()
    m = re.search(r"(\d+)\s*个?工作日", raw or "")
    if m:
        return (today + _dt.timedelta(days=int(m.group(1)) + 2)).isoformat()
    return ""


_CLAUSE_SPLIT = re.compile(r"[。；;\n]|[：:](?=第[一二三四五六七八九十]+[，,、])")
_ORDINAL = re.compile(r"^(?:第[一二三四五六七八九十]+|[0-9]+)[，,、.．\s]*")
_ACTION = re.compile(_ACTION_VERBS)
# 责任人按可信度依次尝试: 「由X牵头/负责」→ 句首或标点后的「X负责」→ 部门+动词 → 「我本人」
_OWNER_PATTERNS = (
    re.compile(r"由\s*([\u4e00-\u9fff]{2,3}?)\s*(?:牵头|负责)"),
    re.compile(r"(?:^|[，,、：:\s])([\u4e00-\u9fff]{2,3}?)\s*(?:牵头|负责)"),
    re.compile(_RESPONSIBLE + r"\s*(?:负责|牵头|落实|跟进)"),
)
_TIME_IN_LINE = re.compile(_TIME_HINT)


def _owner_of(clause: str) -> str:
    for pat in _OWNER_PATTERNS:
        m = pat.search(clause)
        if m and m.group(1) not in ("我本人", "本人"):
            return m.group(1)
    if re.search(r"我本人|由我", clause):
        return "本人"
    m = re.search(_RESPONSIBLE, clause)
    return m.group(1) if m else "待指定"


def extract_action_items(transcript: str) -> dict[str, Any]:
    """转写文本 → 决策要点 + 交办事项。

    按句读和「第X，」切成子句, 责任人与时限只在本子句内找 —— 此前在整行里找,
    ASR 转写只有一行时每条事项都拿到全行第一个匹配(实测 5 条负责人全错)。
    """
    decisions: list[str] = []
    actions: list[dict[str, str]] = []
    for raw in _CLAUSE_SPLIT.split(transcript):
        clause = _ORDINAL.sub("", raw.strip().lstrip("-•、 "))
        if not clause:
            continue
        if re.search(r"决定|同意|原则通过|明确|议定|决议", clause) and len(clause) >= 6:  # 已去句末标点
            decisions.append(clause[:80])
        if not _ACTION.search(clause):
            continue
        time_m = _TIME_IN_LINE.search(clause)
        actions.append(
            {
                "task": clause[:70],
                "owner": _owner_of(clause),
                "deadline": time_m.group(0) if time_m else "待排期",
                "source_line": clause[:60],
            }
        )
    return {
        "schema": "cockpit.calendar.minutes.v1",
        "decisions": decisions[:5],
        "action_items": actions,
        "owner_assigned": sum(1 for a in actions if a["owner"] != "待指定"),
        "deadline_assigned": sum(1 for a in actions if a["deadline"] != "待排期"),
    }


# ── signal 路由投递（督办入库）───────────────────────────────────────


def _route_to_signal(items: dict[str, Any], source: str = "calendar-minutes") -> dict[str, Any]:
    """把督办清单逐项经 bc-os signal_router 的 route_calendar_event 路由入库。"""
    router = _ws() / "bin" / "bc-os" / "signal_router.py"
    if not router.is_file():
        return {"ok": False, "error": "signal_router not found"}
    routed = []
    persisted = 0
    for a in items.get("action_items", []):
        title = f"[督办] {a['task']}"
        snippet = (
            "import json, sys\n"
            "sys.path.insert(0, %r)\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, str(Path(%r).resolve().parent))\n"
            "sys.path.insert(0, str(Path(%r).resolve().parent.parent / 'ssot'))\n"
            "from signal_router import route_calendar_event\n"
            "r = route_calendar_event(%r, %r)\n"
            # 路由之外还要落账: deadline-tracker 是唯一有周期检查与到期告警的督办台账,
            # 此前 --route 只算路由结果不落盘, 督办事项没有任何持久面(全链路实测 2026-09-29)
            "from deadline_tracker import register_task\n"
            "_dl = %r\n"
            "register_task(%r, _dl, %r, 'meeting-supervision', owner=%r)\n"
            "print(json.dumps(r, ensure_ascii=False))\n"
            % (str(router.parent), str(router), str(router), title, a.get("source_line", ""),
               _resolve_deadline(a.get("deadline", "")), title, a.get("owner", ""), a.get("owner", ""))
        )
        res = subprocess.run(
            [sys.executable, "-c", snippet],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if res.returncode == 0:
            persisted += 1
            try:
                routed.append(json.loads(res.stdout.strip().splitlines()[-1]))
            except Exception:
                pass
    return {"ok": True, "routed_count": len(routed), "persisted_count": persisted, "routed": routed}


# ── CLI 命令面 ────────────────────────────────────────────────────────


def cmd_calendar(args: argparse.Namespace) -> int:
    """Dispatch calendar subcommand."""
    sub = getattr(args, "calendar_command", None)
    ics_file = getattr(args, "ics", None)
    transcript_file = getattr(args, "transcript", None)
    is_json = getattr(args, "json", False)

    if sub == "prebrief":
        if not ics_file or not Path(ics_file).is_file():
            console.print("[red]缺少 --ics <file>[/red]")
            return 1
        events = parse_ics(Path(ics_file).read_text(encoding="utf-8"))
        briefs = [prebrief(e) for e in events]
        if is_json:
            print(json.dumps(briefs, ensure_ascii=False, indent=2))
            return 0
        for b in briefs:
            console.print(
                Panel(
                    f"时间: {b['when']}  |  地点: {b['location']}\n"
                    f"议题: {'；'.join(b['agenda_points']) or '—'}\n"
                    f"建议准备: {'、'.join(b['prep_materials'])}",
                    title=f"📅 会前速递 · {b['title']}",
                )
            )
        return 0

    if sub == "minutes":
        if not transcript_file or not Path(transcript_file).is_file():
            console.print("[red]缺少 --transcript <file>[/red]")
            return 1
        items = extract_action_items(Path(transcript_file).read_text(encoding="utf-8"))
        do_route = getattr(args, "route", False)
        if do_route:
            items["signal_delivery"] = _route_to_signal(items)
        if is_json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        t = Table(title="🗒 会议纪要提炼 · 督办清单", header_style="bold cyan")
        t.add_column("交办事项", ratio=1)
        t.add_column("责任人", style="cyan")
        t.add_column("时限", style="yellow")
        for a in items["action_items"]:
            t.add_row(a["task"], a["owner"], a["deadline"])
        console.print(t)
        if items["decisions"]:
            console.print(Panel("；".join(items["decisions"]), title="✅ 决策要点"))
        console.print(
            f"[dim]交办 {len(items['action_items'])} 项（责任人已定 {items['owner_assigned']}，时限已定 {items['deadline_assigned']}）[/dim]"
        )
        return 0

    console.print("可用: calendar prebrief --ics <f> | calendar minutes --transcript <f> [--route]")
    return 1
