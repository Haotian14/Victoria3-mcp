"""Persistent strategy state, keyed by game month."""
from dataclasses import dataclass, field
from typing import Any

from agent.actions import ActionStatus, ActionResult
from agent.strategy.config import cfg


@dataclass
class Memory:
    pm_offset: int = 0
    diplo_offset: int = 0
    history: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, list[int]] = field(default_factory=dict)   # 动作种类 → [生效, 失败]
    outcome_counts: dict[str, dict[str, int]] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    blocked: dict[str, int] = field(default_factory=dict)   # 法律 / 生产方式 → 绝对游戏月份之前不再试
    law_stall: int = 0                  # 连续多少个月没有法律在推 / 可推
    enacting: str | None = None         # 本月开始时的现行立法
    situation: tuple[str, ...] = field(default_factory=tuple)      # 上个月的“当前形势”推导摘要
    fragile_unity: int | None = None    # 脆弱的统一剩余点数（je_warlord_china 进度条）
    fiscal_history: list[dict[str, Any]] = field(default_factory=list)
    label: str = ""
    last_law_stall_month: int | None = None
    last_tax_change: int | None = None
    startup_subsidies: dict[str, dict] = field(default_factory=dict)
    journal: dict[str, Any] = field(default_factory=dict)
    journal_updates: list[dict[str, Any]] = field(default_factory=list)
    last_step_date: str | None = None
    last_step_result: dict[str, Any] | None = None
    step_in_progress: str | None = None
    last_observed_date: str | None = None
    # Once decisions are confirmed, the only remaining work for this month
    # is advancing the clock. A transport error must not cause a second plan.
    advance_to: str | None = None
    interrupt_in_progress: str | None = None
    unconfirmed: dict[str, Any] | None = None
    action_log: list[dict[str, Any]] = field(default_factory=list)

    failures: dict[str, int] = field(default_factory=dict)
    previous: dict[str, Any] = field(default_factory=dict)

    def tally(self, r: ActionResult, kind: str) -> None:
        by_status = self.outcome_counts.setdefault(kind, {})
        by_status[r.status.value] = by_status.get(r.status.value, 0) + 1
        if r.status == ActionStatus.BLOCKED:
            return  # 控制器未发送动作，不算游戏拒绝。
        ok, bad = self.counts.setdefault(kind, [0, 0])
        self.counts[kind] = [ok + (r.status == ActionStatus.APPLIED), bad + (r.status == ActionStatus.REJECTED)]

    def remember(self, item, result, month):
        kind, key = item.kind, item.key
        status = result.status
        if kind == "request_embassy" and status != ActionStatus.UNKNOWN:
            self.blocked["recognition:request"] = month + 6
            if status in (ActionStatus.APPLIED, ActionStatus.NOOP):
                # The treaty script imposes a ten-year cooldown per source.
                self.blocked[key] = month + 120
            elif status == ActionStatus.BLOCKED:
                self.blocked[key] = month + 12
        if status == ActionStatus.REJECTED:
            self.failures[key] = self.failures.get(key, 0) + 1
            delay = 6
            if kind == "request_embassy":
                delay = min(120, 24 * 2 ** min(3, self.failures[key] - 1))
            if kind in ("enact_law", "law_commitment"):
                delay = min(48, (3 if kind == "enact_law" else 6) * 2 ** min(3, self.failures[key]))
            if kind == "law_commitment":
                # A run of refusals for the same reform should not turn into
                # a burst of identical proposals to every partner.
                target = "treaty-law:" + item.args["law"]
                n = self.failures[target] = self.failures.get(target, 0) + 1
                self.blocked[target] = month + 3 * 2 ** min(n - 1, 3)
            if kind not in ("pause", "resume", "event"):
                self.blocked[key] = month + delay
        if status == ActionStatus.APPLIED:
            if kind == "set_tax":
                self.last_tax_change = month
            if kind == "subsidy":
                args = item.args
                identity = f"{args['state']}:{args['building']}"
                if not args["on"]:
                    if self.startup_subsidies.pop(identity, None):
                        self.blocked[f"subsidy:{identity}:True"] = month + 12
                elif args.get("startup"):
                    self.startup_subsidies[identity] = dict(good=args["startup"], month=month,
                                                            state=args["state"], building=args["building"])
            self.failures.pop(key, None)
            cooldown = {"set_pm": 24, "trade_policy": 4, "subsidy": 6,
                        "reform_government": cfg()["politics"]["reform_cooldown_months"],
                        "law_commitment": 6}.get(kind)
            if cooldown:
                self.blocked[key] = month + cooldown
            if kind == "law_commitment":
                self.failures.pop("treaty-law:" + item.args["law"], None)
            if kind == "enact_law":
                self.enacting = item.args["law"]
            if kind == "stop_enacting":
                self.blocked[item.args["law"]] = month + 24
                self.enacting = None
            if kind == "diplomacy":
                self.diplo_offset += 1

    def finish_month(self, month, reformed):
        elapsed = 1 if self.last_law_stall_month is None else max(0, month - self.last_law_stall_month)
        self.law_stall = 0 if self.enacting or reformed else self.law_stall + elapsed
        self.last_law_stall_month = month
        self.pm_offset += 1
