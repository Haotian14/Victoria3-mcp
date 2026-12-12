"""Single admission path for all policies and execution-time reservations."""
from collections import Counter
from dataclasses import asdict, dataclass, field

from agent.observe import WorldSnapshot, plain_data
from agent.strategy import budget, institutions, project_costs, subsidies
from agent.strategy.config import Decision, profile
from agent.strategy.facts import DerivedFacts, amount, material_rate

HORIZON = 5  # weeks until next monthly refill, rounded up


@dataclass(frozen=True)
class Cost:
    cash: float | None = 0
    weekly: float | None = 0
    bureaucracy: float | None = 0
    authority: float | None = 0
    points: float | None = 0


@dataclass(frozen=True)
class Candidate:
    key: str
    category: str
    decision: Decision
    priority: float
    expires: str
    cost: Cost = Cost()
    conflicts: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    preconditions: tuple[str, ...] = ()
    blocked: str = ""
    source: str = ""

    @property
    def kind(self):
        return self.decision.kind

    @property
    def args(self):
        return self.decision.args

    def to_dict(self):
        return dict(id=self.key, category=self.category, kind=self.kind, args=plain_data(self.args),
                    why=self.decision.why, priority=self.priority, utility=self.decision.score,
                    cost=asdict(self.cost), conflicts=list(self.conflicts), requires=list(self.requires),
                    preconditions=list(self.preconditions), expires=self.expires, source=self.source)


@dataclass(frozen=True)
class Rejection:
    candidate: Candidate
    code: str
    reason: str


@dataclass
class ExecutionPlan:
    approved: list[Candidate] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    ledger: dict = field(default_factory=dict)
    facts: DerivedFacts | None = None
    interrupt: str = ""

    def summary(self, limit=None):
        return [str(i.decision) for i in self.approved[:limit]]

    def to_dict(self):
        return dict(approved=[i.to_dict() for i in self.approved], ledger=self.ledger,
                    rejected=[dict(candidate=r.candidate.to_dict(), code=r.code, reason=r.reason)
                              for r in self.rejected], interrupt=self.interrupt)

    def construction(self):
        return dict(selected=[i.to_dict() for i in self.approved if i.kind == "build"],
                    budget=self.ledger.get("construction", {}),
                    rejection_counts=dict(Counter(r.code for r in self.rejected if r.candidate.kind == "build")))


def schedule(work, capacity, speed):
    """FIFO. A project consumes up to speed points only while active."""
    used = [0.] * HORIZON
    for remaining in work:
        for week in range(HORIZON):
            points = min(remaining, speed, max(0, capacity - used[week]))
            used[week] += points
            remaining -= points
            if remaining <= 0:
                break
    return used


def queue_identity(row, snap):
    sid = row.get("state_id")
    if sid is None:
        states = [s.id for s in snap.states if s.name == row.get("state")]
        sid = states[0] if len(states) == 1 else None
    return sid if snap.state(sid) else None, row.get("building", "")


class Ledger:
    def __init__(self, gd, world: WorldSnapshot, facts: DerivedFacts):
        self.world, self.facts = world, facts
        self.spent = Cost()
        self.entries = []
        self.subsidy = self.additions = 0
        self.work = []
        self.upkeep = 0
        self.error = ""
        self.committed = set()
        self.conflicts = set()
        c = world.country
        self.billed = c.get("government_construction_goods") or 0
        count = c.get("queue_government")
        queue = world.government_queue
        if (queue is None and count != 0) or (count and count > len(queue or ())):
            self.error = "真实政府队列缺失或不完整"
        for k in ("construction", "construction_used", "construction_goods", "government_construction_used",
                  "private_construction_used", "government_construction_goods"):
            if k in c and (not amount(c[k]) or c[k] < 0):
                self.error = f"施工观测无效 {k}"
        for row in queue or ():
            sid, key = queue_identity(row, world)
            if sid is None or row.get("under_construction") is None:
                self.error = f"政府项目无法定位或状态未知 {key}"
                continue
            quote = project_costs.estimate(gd, world, Decision("build", dict(state=sid, building=key)),
                                          world.researched, world.costs)
            if quote.operating_weekly is None or not quote.construction_points:
                self.error = f"已有政府项目维护费未知 {key}"
                continue
            self.upkeep += quote.operating_weekly
            remaining = quote.construction_points
            if row["under_construction"]:
                try:
                    weeks = float(row["weeks_left"])
                    if weeks > 0:
                        remaining = min(remaining, weeks * (row.get("points") or facts.project_speed))
                except (KeyError, TypeError, ValueError):
                    pass
            self.work.append(remaining)
        self.usage = schedule(self.work, facts.government_capacity, facts.project_speed)

    def material(self, usage):
        return max(0, max(usage) * self.facts.unit_cost - self.billed)

    def admit(self, item, live=None):
        """Atomically validate and reserve. No mutation on refusal."""
        w, f = self.world, self.facts
        snap = live or w
        c, d, cost = snap.country, item.decision, item.cost
        if item.expires != str(snap.date):
            return "expired", "计划日期已改变"
        if item.blocked:
            return "precondition", item.blocked
        if item.key in self.committed or self.conflicts.intersection(item.conflicts):
            return "conflict", "互斥动作已获批"
        if not set(item.requires) <= self.committed:
            return "dependency", "前置动作未获批"
        if any(not amount(x) or x < 0 for x in vars(cost).values()):
            return "unknown_cost", "资源报价缺失或无效"
        if item.kind == "build" and not cost.points:
            return "unknown_cost", "缺少建造点报价"
        if item.kind == "build" and item.args.get("building") == "building_construction_sector":
            if cost.weekly > (c.get("balance") or 0) - f.pending_weekly - self.upkeep - self.spent.weekly:
                return "maintenance", "持续盈余不足以扩容"
        reason = budget.action_block(snap, d, f.unity)
        if reason:
            return "guard", reason
        if d.kind == "set_institution":
            reason = institutions.action_block(snap, d)
            if reason:
                return "institution", reason
        if d.kind == "subsidy" and item.args["on"]:
            reason = subsidies.admission_reason(snap, d, self.subsidy)
            if reason:
                return "subsidy", reason
            if self.additions >= (profile(w).get("subsidies") or {}).get("max_per_month", 2):
                return "subsidy", "本月新增补贴已达限额"
        total = Cost(**{k: v + getattr(self.spent, k) for k, v in vars(cost).items()})
        # A live delta may already reflect an earlier successful debit.
        # Check both the plan baseline and remaining live capacity.
        if cost.authority and (total.authority > (w.country.get("authority") or 0)
                               or cost.authority > (c.get("authority") or 0)):
            return "authority", "权威不足"
        buffer = profile(w).get("institution_bureaucracy_buffer", 500)
        if cost.bureaucracy and (f.pending_bureaucracy is None or
                total.bureaucracy + f.pending_bureaucracy + buffer > (w.country.get("bureaucracy") or 0)
                or cost.bureaucracy + buffer > (c.get("bureaucracy") or 0)):
            return "bureaucracy", "扣除在途机构和缓冲后官僚不足"
        usage = self.usage
        if cost.points:
            usage = schedule(self.work + [cost.points], f.government_capacity, f.project_speed)
            if sum(usage) <= sum(self.usage) + .001:
                return "queue", "下次补队前没有可用建造点"
        incremental = f.pending_weekly + self.upkeep + self.material(usage) + total.weekly
        if live is not None and (cost.points or cost.weekly or cost.cash):
            if any(k in c and (not amount(c[k]) or c[k] < 0) for k in (
                    "construction", "private_construction_used", "construction_goods",
                    "government_construction_goods", "construction_used", "government_construction_used")):
                return "observation", "执行时施工观测缺失"
            capacity = (c.get("construction") or 0) - (c.get("private_construction_used") or 0)
            if cost.points and capacity + .01 < f.government_capacity:
                return "capacity_change", "执行时政府可用建造力下降"
            if cost.points or self.work:
                # Reprice if observed material costs have moved since preview.
                current = c.get("government_construction_goods") or 0
                unit = max(f.unit_cost, material_rate(c))
                incremental += max(0, max(usage) * unit - current) - self.material(usage)

        if cost.points or cost.weekly or cost.cash or d.kind == "resume":
            if self.error:
                return "observation", self.error
            if not budget.can_spend(snap, total.cash, incremental):
                return "runway", f"新增责任 {incremental:,.0f}/周超出国库安全跑道"
        if d.kind == "subsidy" and item.args["on"]:
            self.additions += 1
            self.subsidy += cost.weekly
        if cost.points:
            self.work.append(cost.points)
        self.spent, self.usage = total, usage
        self.committed.add(item.key)
        self.conflicts.update(item.conflicts)
        self.entries.append(dict(id=item.key, reserved=asdict(cost), cumulative_weekly=incremental))
        return None

    def report(self):
        f = self.facts
        projected = f.treasury.balance - f.pending_weekly - self.upkeep - self.material(self.usage) - self.spent.weekly
        cash = f.treasury.cash - self.spent.cash
        queue = self.world.government_queue or ()
        return dict(entries=self.entries, totals=asdict(self.spent), treasury=asdict(f.treasury),
                    projected_balance=projected, projected_runway=cash / -projected if projected < 0 else None,
                    bureaucracy_target=f.bureaucracy_target, innovation_gap=f.innovation_gap,
                    sol_change=f.sol_change, radical_change=f.radical_change, distress=f.distress,
                    pending_weekly=f.pending_weekly, pending_bureaucracy=f.pending_bureaucracy,
                    construction=dict(capacity=f.government_capacity, private=f.private_points,
                                      active=sum(r.get("under_construction") is True for r in queue),
                                      waiting=sum(r.get("under_construction") is False for r in queue),
                                      government_by_week=self.usage, unit_cost=f.unit_cost,
                                      billed=self.billed, incremental_material=self.material(self.usage),
                                      queued_upkeep=self.upkeep, error=self.error))


def coordinate(gd, world, facts, candidates, blocked=None):
    plan = ExecutionPlan(facts=facts)
    ledger = Ledger(gd, world, facts)
    pending = list(candidates)
    selected = Counter()
    cooldown = blocked or {}

    def priority(i):
        if i.kind != "build":
            return i.priority
        # Diminishing marginal return after actual admission, never calendar rotation.
        return i.priority / (1 + .55 * selected[i.args["building"]] + .25 * selected[i.args.get("goal")])

    seen = set()
    while pending:
        if all(u >= facts.government_capacity - .001 for u in ledger.usage):
            # Avoid repeatedly rescoring hundreds of state alternatives after saturation.
            full = [i for i in pending if i.kind == "build"]
            plan.rejected.extend(Rejection(i, "queue", "下次补队前施工能力已分完") for i in full)
            seen.update(i.key for i in full)
            pending = [i for i in pending if i.kind != "build"]
            if not pending:
                break
        ready = [i for i in pending if set(i.requires) <= seen]
        if not ready:
            plan.rejected.extend(Rejection(i, "dependency", "前置缺失或循环依赖") for i in pending)
            break
        item = max(ready, key=priority)
        pending.remove(item)
        seen.add(item.key)
        if facts.treasury.hazard:
            reason = "fiscal_stop", facts.treasury.hazard
        elif cooldown.get(item.key, -1) > facts.month:
            reason = "cooldown", f"冷却至游戏月 {cooldown[item.key]}"
        else:
            reason = ledger.admit(item)
        if reason:
            plan.rejected.append(Rejection(item, *reason))
        else:
            plan.approved.append(item)
            if item.kind == "build":
                selected.update((item.args["building"], item.args.get("goal")))
    plan.ledger = ledger.report()
    return plan
