"""Single admission path for all policies and execution-time reservations."""
from collections import Counter
from dataclasses import asdict, dataclass, field, replace

from agent.observe import WorldSnapshot, plain_data
from agent.strategy import budget, growth, institutions, materials, project_costs, subsidies
from agent.strategy.config import Decision, profile
from agent.strategy.construction import FORT, SECTOR, UNIVERSITY, expansion_site
from agent.strategy.facts import RUNWAY, DerivedFacts, amount, government_capacity, material_rate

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
    """Return active weekly usage and the number still waiting after the refill window."""
    used = [0.] * HORIZON
    for i, remaining in enumerate(work):
        if min(used) >= capacity - .001:
            return used, len(work) - i
        for week in range(HORIZON):
            points = min(remaining, speed, max(0, capacity - used[week]))
            used[week] += points
            remaining -= points
            if remaining <= 0:
                break
    return used, 0


def queue_identity(row, snap):
    sid = row.get("state_id")
    if sid is None:
        states = [s.id for s in snap.states if s.name == row.get("state")]
        sid = states[0] if len(states) == 1 else None
    return sid if snap.state(sid) else None, row.get("building", "")


class Ledger:
    def __init__(self, gd, world: WorldSnapshot, facts: DerivedFacts):
        self.world, self.facts = world, facts
        self.gd = gd
        self.policy = profile(world).get("industrialization", {})
        self.finance = profile(world).get("construction_finance", {})
        self.backlog = (self.finance.get("private_expansion")
                        if facts.funding and facts.funding.private_expansion_points > 0 else None)
        self.multiplier = facts.funding.capacity_multiplier if facts.funding else 1.
        self.private_material = self.sector_payroll = self.short_cash_used = 0.
        self.short_jobs = ()  # Immutable indexes into work, safe across executor trial copies.
        hiring = facts.funding.hiring if facts.funding else {}
        self.demand = (materials.outstanding(gd, world, hiring, multiplier=self.multiplier)
                       if self.policy else Counter())
        self.hiring_capacity = self.pending_capacity = 0.
        if facts.funding:
            for state in world.states:
                row = state.buildings.get(SECTOR)
                if row and (row.queued or str(state.id) in hiring):
                    points = growth.capacity_gain(gd, row) * self.multiplier
                    self.pending_capacity += row.queued * points
                    self.hiring_capacity += hiring.get(str(state.id), 0) * points
            self.pending_capacity += self.hiring_capacity
        self.changed_frames = set()
        self.expanded_states = set()
        self.spent = Cost()
        self.entries = []
        self.subsidy = self.additions = 0
        self.work = []
        self.upkeep = self.hiring_capacity * facts.unit_cost
        self.error = ""
        self.committed = set()
        self.conflicts = set()
        c = world.country
        self.billed = growth.net_bill(c) if facts.funding else c.get("government_construction_goods") or 0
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
            upkeep = quote.gross_at(self.multiplier)
            if (upkeep is None and key == "building_barrack"
                    and profile(world).get("military_recruitment")):
                # The same conservative per-battalion reservation as recruit.
                upkeep = 1000
            if upkeep is None or not quote.construction_points:
                self.error = f"已有政府项目维护费未知 {key}"
                continue
            self.upkeep += upkeep
            remaining = quote.construction_points
            if row["under_construction"]:
                try:
                    weeks = float(row["weeks_left"])
                    if weeks > 0:
                        remaining = min(remaining, weeks * (row.get("points") or facts.project_speed))
                except (KeyError, TypeError, ValueError):
                    pass
            self.work.append(remaining)
        self.usage, self.waiting = schedule(self.work, facts.government_capacity, facts.project_speed)
        self.legal_capacity = government_capacity(c)
        self.lending = self.legal_capacity > facts.government_capacity + .01
        self.public_bills = schedule(self.work, self.legal_capacity, facts.project_speed)[0] if self.lending else self.usage

    def full(self, smallest_project=0):
        capacity = self.facts.government_capacity
        if min(self.usage) < capacity - .001:
            return False
        if self.lending or self.waiting >= self.facts.queue_buffer:
            return True
        if self.policy and smallest_project:
            pending = sum(self.work[-self.waiting:]) if self.waiting else 0
            return pending + smallest_project > self.policy["sector_buffer_weeks"] * capacity
        return False

    def material(self, usage):
        return max(0, max(usage) * self.facts.unit_cost - self.billed)

    def short_sector(self, item):
        """A dedicated one-project peak can exist even when the normal queue is full."""
        f = self.facts
        return bool(self.backlog and item.kind == "build" and item.args.get("building") == SECTOR
                    and amount(item.cost.points) and 0 < item.cost.points <= f.project_speed
                    and self.pending_capacity < f.funding.private_expansion_points
                    and f.funding.short_public_points > f.government_capacity
                    and f.funding.short_public_cash > 0)

    def _paid_share(self, c):
        """Recheck the private payer using settled transfers, work and the actual queue."""
        keys = ("construction", "construction_used", "construction_goods", "investment_income", "income",
                "government_construction_goods", "government_construction_used", "private_construction_used",
                "queue_private", "queue_government", "investment_pool_change", "investment_pool", "private_allocation")
        if not all(amount(c.get(k)) and c[k] >= 0 for k in keys):
            return 0.
        total, used, gross = c["construction"], c["construction_used"], c["construction_goods"]
        private = c["private_construction_used"]
        original = self.world.country
        funding = self.facts.funding
        if (not total or not gross or used < self.backlog["min_utilization"] * total or used > total + .05
                or abs(private + c["government_construction_used"] - used) > .05
                or not funding.current - .05 <= total <= funding.current + self.pending_capacity + .05
                or c.get("construction_paused") is not False or c.get("conflict")
                or self.world.wars != () or self.world.threatened
                or c["investment_income"] > c["income"] or c["investment_pool_change"] <= 0
                or c["investment_pool"] < original["investment_pool"]
                or c["investment_pool"] <= self.finance["pool_reserve_weeks"] * max(
                    c["investment_income"], funding.private_flow)
                or c["private_allocation"] != original["private_allocation"]
                or not c["queue_private"] or c["queue_private"] < original["queue_private"]
                or self.world.government_queue is None
                or not len(self.world.government_queue) <= c["queue_government"] <= len(self.work)):
            return 0.
        share = min(private / total, min(c["investment_income"], gross - c["government_construction_goods"]) / gross)
        minimum = max(c["private_allocation"], self.finance["max_private_share"]) + self.backlog["excess_share"]
        return share if share >= minimum else 0.

    def _sector_cost(self, item, snap, gain):
        """Separate standing public payroll from a bounded share of marginal materials."""
        w, f = self.world, self.facts
        sid = item.args["state"]
        original = w.state(sid).buildings[SECTOR]
        state = snap.state(sid)
        method = materials.frame(self.gd, original)
        if (not state or method not in original.current_pms or sid in self.expanded_states or gain <= 0
                or not expansion_site(self.gd, state, method, self.backlog)):
            return None
        row = state.buildings[SECTOR]
        if row.levels != original.levels or (row.current_pms and method not in row.current_pms):
            return None
        quote = project_costs.estimate(self.gd, w, Decision("build", dict(state=sid, building=SECTOR)),
                                       w.researched, w.costs)
        if not quote.sector_materials or not quote.sector_payroll or item.cost.points != quote.construction_points:
            return None
        pm = self.gd.pms[method]
        payroll = project_costs.standing_payroll(row, sum(pm["employment"].values()))
        if not payroll or any(not amount(snap.prices.get(g, {}).get("price")) or snap.prices[g]["price"] <= 0
                              for g in pm["inputs"]):
            return None
        payroll = max(payroll, quote.sector_payroll)
        bill = self.multiplier * max(quote.sector_materials, sum(q * snap.prices[g]["price"]
                                                                for g, q in pm["inputs"].items()))
        share = min(self._paid_share(w.country), self._paid_share(snap.country))
        if not share:
            return None
        room = max(0., f.funding.private_expansion_points - self.pending_capacity)
        # Existing hiring and the entire queue consume the same expansion cap.
        # The pool never offsets wages or the cost of constructing this job.
        available = snap.country["investment_pool_change"] * self.backlog["net_flow_share"]
        covered = min(bill * share, bill * room / gain, room * f.unit_cost, max(0., available - self.private_material))
        return max(item.cost.weekly, payroll + bill) - covered, payroll, covered

    def _short_invoice(self, work, bills, jobs, unit, country, cash):
        """Each long job must fit without borrowing the short project's temporary allowance."""
        f = self.facts
        funding = f.funding
        regular = [points for i, points in enumerate(work) if i not in jobs]
        base, waiting = schedule(regular, self.legal_capacity, f.project_speed)
        if (waiting or any(row.get("under_construction") is not True for row in self.world.government_queue or ())
                or max(bills) > min(funding.short_public_points, self.legal_capacity, government_capacity(country)) + .001
                or sum(bills) - sum(base) < sum(work[i] for i in jobs) - .001):
            return None
        if len(work) > len(self.work) and len(work) - 1 not in jobs:
            # Ordinary tolerance covers rounding to a project slot, not one
            # additional long job. Check in isolation regardless of order.
            if (max(base) > f.government_capacity + f.project_speed / 2
                    or schedule(regular, f.government_capacity, f.project_speed)[1]):
                return None
        extra = sum(max(0., n - f.government_capacity) for n in bills) * unit
        room = country["money"] - cash - self.finance["cash_weeks"] * country["expenses"]
        budget_left = min(funding.short_public_cash, room / RUNWAY - funding.draw)
        if extra > budget_left + .001:
            return None
        return extra, max(max(base), min(max(bills), f.government_capacity))

    def _covers_completions(self, bills, weekly, country):
        """Overlap one replacement job when several projects finish mid-month."""
        f = self.facts
        cap, funding = f.government_capacity, f.funding
        if (not funding or not funding.free_cash or cap + funding.private_points < funding.current - .01
                or max(self.public_bills) > cap + f.project_speed / 2
                or not all(amount(country.get(k)) for k in ("balance", "investment_income", "construction_goods"))):
            return False
        # Price the shortest normal month; counting the fifth week's lull
        # could over-admit in a four-tick month. The cash runway check still
        # uses the actual peak at the legal allocation, not this mean.
        n = HORIZON - 1
        before, after = sum(self.public_bills[:n]) / n, sum(bills[:n]) / n
        funds = min(funding.public_flow, country["balance"] + growth.net_bill(country) - f.pending_weekly)
        unit = max(f.unit_cost, material_rate(country))
        return (bills[n - 1] > self.public_bills[n - 1] and abs(after - cap) < abs(before - cap)
                and after * unit + self.upkeep + weekly <= funds + funding.draw)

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
        added, gain = {}, 0
        covered = payroll = 0.
        if item.kind == "build" and item.args["building"] == FORT:
            added = self.gd.pms["pm_naval_fortification_basic"]["inputs"]
            problem = materials.risk(snap, added, self.demand)
            if problem:
                return "supply", problem
        sector = item.args.get("building") == SECTOR
        if sector and item.kind == "set_pm":
            row = w.state(item.args["state"]).buildings[SECTOR]
            cost = replace(cost, weekly=cost.weekly * self.multiplier)
            if row.levels and row.queued:
                # The intent quotes the delta for installed levels. The
                # queue was priced at the old frame and changes with them.
                cost = replace(cost, weekly=cost.weekly * (row.levels + row.queued) / row.levels)
        if self.policy and item.kind in ("build", "set_pm") and (sector or item.kind == "set_pm"):
            state = item.args["state"]
            row = w.state(state).buildings[item.args["building"]]
            if sector and f.funding:
                gain = growth.capacity_gain(self.gd, row, item.args.get("pm")) * self.multiplier
                if self.pending_capacity + gain > f.funding.gap + (.001 if self.backlog else 1):
                    return "funding", "现有与在建产能已覆盖公私两边能承担的施工量"
            if sector and (state in self.changed_frames or
                           (item.kind == "set_pm" and state in self.expanded_states)):
                return "frame_change", "同州切换框架后先观察新投入，再追加建造部门"
            if item.kind == "set_pm":
                if sector and self.backlog:
                    current = snap.state(state)
                    plant = current.buildings.get(SECTOR) if current else None
                    if (not plant or current.isolated or plant.levels != row.levels or plant.queued != row.queued
                            or not amount(plant.employment) or not self.backlog["min_staffing"] <= plant.employment <= 1
                            or (plant.current_pms and materials.frame(self.gd, plant) != materials.frame(self.gd, row))):
                        return "sector_evidence", "切换框架前的部门数量、用工或生产方式已变化"
                added = materials.extra_inputs(self.gd, row, item.args["pm"], multiplier=self.multiplier)
            else:
                added = {k: q * self.multiplier for k, q in
                         self.gd.pms[materials.frame(self.gd, row)]["inputs"].items()}
                if not self.backlog and self.multiplier > 1:
                    quote = project_costs.estimate(self.gd, w, item.decision, w.researched, w.costs)
                    gross = quote.gross_at(self.multiplier)
                    if gross is None:
                        return "unknown_cost", "新增部门材料或工资未知"
                    cost = replace(cost, weekly=max(cost.weekly, gross))
            problem = materials.risk(snap, added, self.demand, conversion=sector and item.kind == "set_pm")
            if problem:
                return "supply", problem
            if sector and self.backlog and item.kind == "build":
                terms = self._sector_cost(item, snap, gain)
                if not terms:
                    return "sector_evidence", "未核实新增建造部门的用工、市场、私人支付或实时队列"
                weekly, payroll, covered = terms
                cost = replace(cost, weekly=weekly)
        total = Cost(**{k: v + getattr(self.spent, k) for k, v in vars(cost).items()})
        # A live delta may already reflect an earlier successful debit.
        # Check both the plan baseline and remaining live capacity.
        reserve = 0 if item.args.get("decree") == "紧急救济" else self.policy.get("authority_reserve", 0)
        if item.kind == "movement":
            reserve = min(reserve, 100)
        if item.args.get("decree") != "紧急救济":
            reserve = max(reserve, f.authority_at_risk)
        if w.country.get("opium_unresolved") and not w.country.get("opium_target") and reserve:
            reserve = max(reserve, profile(w).get("defense", {}).get("opium_reserve", 0))
        if cost.authority and (total.authority + reserve > (w.country.get("authority") or 0)
                               or cost.authority + reserve > (c.get("authority") or 0)):
            return "authority", f"权威不足，需保留 {reserve} 供救济或变法"
        buffer = profile(w).get("institution_bureaucracy_buffer", 500)
        if cost.bureaucracy and (f.pending_bureaucracy is None or
                total.bureaucracy + f.pending_bureaucracy + buffer > (w.country.get("bureaucracy") or 0)
                or cost.bureaucracy + buffer > (c.get("bureaucracy") or 0)):
            return "bureaucracy", "扣除在途机构和缓冲后官僚不足"
        usage, waiting, bills = self.usage, self.waiting, self.public_bills
        short_cash = self.short_cash_used
        short_jobs = self.short_jobs
        regular_peak = 0.
        unit = max(f.unit_cost, material_rate(c)) if live is not None and cost.points else f.unit_cost
        if cost.points:
            work = self.work + [cost.points]
            usage, waiting = schedule(work, f.government_capacity, f.project_speed)
            bills = usage
            if self.lending:
                # In game the legal fraction is still available to the public
                # queue. Predict what it actually consumes, including the last
                # partially funded project. Never price work at the desired cap.
                bills, legal_wait = schedule(work, self.legal_capacity, f.project_speed)
                if self.short_sector(item):
                    short_jobs = (*short_jobs, len(self.work))
                elif self.backlog and sector and max(bills) > f.government_capacity + .001:
                    return "private_slots", "没有可用的临时政府施工额度"
                if short_jobs and max(bills) > f.government_capacity:
                    invoice = self._short_invoice(work, bills, short_jobs, unit, c, total.cash)
                    if legal_wait or invoice is None:
                        return "private_slots", "短工程超出五周政府施工峰值或临时现金额度"
                    short_cash, regular_peak = invoice
                    waiting = legal_wait
                elif waiting or (max(bills) > f.government_capacity + f.project_speed / 2
                                 and not self._covers_completions(bills, total.weekly, c)):
                    return "private_slots", "限制政府同时施工量，保留私人份额和财政缓冲"
            if waiting and (item.kind != "build" or waiting > f.queue_buffer):
                return "queue", "活跃窗口及后续队列已满"
            if waiting and self.policy:
                # A 600-point workshop and a 25-point sector cannot count as
                # equivalent spare jobs. Keep long projects out of the buffer.
                pending = sum((self.work + [cost.points])[-waiting:])
                if pending > self.policy["sector_buffer_weeks"] * f.government_capacity:
                    return "queue", "候补建造点超过近期政府产能"
        incremental = f.pending_weekly + self.upkeep + self.material(bills) + total.weekly
        if live is not None and (cost.points or cost.weekly or cost.cash):
            if any(k in c and (not amount(c[k]) or c[k] < 0) for k in (
                    "construction", "private_construction_used", "construction_goods",
                    "government_construction_goods", "construction_used", "government_construction_used")):
                return "observation", "执行时施工观测缺失"
            capacity = government_capacity(c)
            if cost.points and capacity + .01 < f.government_capacity:
                return "capacity_change", "执行时政府可用建造力下降"
            if cost.points or self.work:
                # Reprice if observed material costs have moved since preview.
                if f.funding and (not amount(c.get("investment_income")) or c["investment_income"] < 0):
                    return "observation", "执行时私人投资报销不可读"
                current = growth.net_bill(c) if f.funding else c.get("government_construction_goods") or 0
                unit = max(f.unit_cost, material_rate(c))
                incremental += max(0, max(bills) * unit - current) - self.material(bills)

        if cost.points or cost.weekly or cost.cash or d.kind == "resume" or (self.backlog and sector):
            if self.error:
                return "observation", self.error
            expanding = item.kind in ("build", "set_pm") and item.args.get("building") == SECTOR
            headroom = c.get("balance") or 0
            if f.funding and (expanding or waiting):
                headroom += f.funding.draw
            if (self.policy and expanding and item.kind == "build" and not waiting and headroom > 0
                    and not w.country.get("construction_used") and not w.government_queue):
                # The first material bill is not in the opening balance yet.
                # Allow one small batch, limited by two years of excess cash.
                headroom += max(0, f.treasury.cash - 1.5 * f.treasury.reserve) / 104
            if self.backlog and (expanding or self.private_material):
                if not self._paid_share(c):
                    return "sector_evidence", "本轮扩容的私人施工报销或投资供给已变化"
                recurring = min(f.funding.public_flow, c["balance"] + growth.net_bill(c) - f.pending_weekly)
                standing = self.upkeep + total.weekly + f.funding.payroll_shock_weekly
                if standing > recurring:
                    return "maintenance", "政府经常收入不足以负担常驻工资和未报销材料"
                if short_cash:
                    # The excess above the normal plan has a separate, finite
                    # cash allowance. Never treat it as a recurring transfer.
                    if not cost.points:
                        invoice = self._short_invoice(self.work, bills, short_jobs, unit, c, total.cash)
                        if invoice is None:
                            return "private_slots", "短工程现金预留已不足"
                        short_cash, regular_peak = invoice
                    if regular_peak * unit + standing > recurring + f.funding.draw:
                        return "maintenance", "常规公建和长期维护超出政府预算"
            if ((expanding and not short_cash) or (cost.points and waiting)) and incremental > headroom:
                return "maintenance", "持续盈余不足以扩容或提前排队"
            # Stress the full peak and the loss of every new reimbursement
            # against the existing treasury runway. The private pool is not cash.
            if not budget.can_spend(snap, total.cash, incremental + self.private_material + covered):
                return "runway", f"新增责任 {incremental:,.0f}/周超出国库安全跑道"
        if d.kind == "subsidy" and item.args["on"]:
            self.additions += 1
            self.subsidy += cost.weekly
        if cost.points:
            self.work.append(cost.points)
        self.demand.update(added)
        self.pending_capacity += gain
        self.private_material += covered
        self.sector_payroll += payroll
        self.short_cash_used = short_cash
        self.short_jobs = short_jobs
        if sector and item.kind in ("set_pm", "build"):
            (self.changed_frames if item.kind == "set_pm" else self.expanded_states).add(item.args["state"])
        self.spent, self.usage, self.waiting = total, usage, waiting
        self.public_bills = bills
        self.committed.add(item.key)
        self.conflicts.update(item.conflicts)
        self.entries.append(dict(id=item.key, reserved=asdict(cost), cumulative_weekly=incremental,
                                 sector_payroll=payroll, private_material=covered, short_cash_used=short_cash))
        return None

    def report(self):
        f = self.facts
        projected = f.treasury.balance - f.pending_weekly - self.upkeep - self.material(self.public_bills) - self.spent.weekly
        cash = f.treasury.cash - self.spent.cash
        queue = self.world.government_queue or ()
        withheld = max(0, self.legal_capacity - f.government_capacity)
        loaned = min(withheld, max(0, f.funding.private_points - (f.funding.current - self.legal_capacity))) if f.funding else 0
        return dict(entries=self.entries, totals=asdict(self.spent), treasury=asdict(f.treasury),
                    projected_balance=projected, projected_runway=cash / -projected if projected < 0 else None,
                    bureaucracy_target=f.bureaucracy_target, innovation_gap=f.innovation_gap,
                    grain_at_risk=f.grain_at_risk,
                    sol_change=f.sol_change, radical_change=f.radical_change, distress=f.distress,
                    pending_weekly=f.pending_weekly, pending_bureaucracy=f.pending_bureaucracy,
                    trade_reform=f.trade_reform.report() if f.trade_reform else None,
                    authority_at_risk=f.authority_at_risk,
                    construction=dict(capacity=f.government_capacity, private=f.private_points,
                                      pending_capacity=self.pending_capacity, hiring_capacity=self.hiring_capacity,
                                      legal_capacity=self.legal_capacity,
                                      reserved_private=loaned, held_for_reserve=withheld - loaned,
                                      funding=f.funding.report() if f.funding else None,
                                      active=sum(r.get("under_construction") is True for r in queue),
                                      waiting=sum(r.get("under_construction") is False for r in queue),
                                      waiting_after_window=self.waiting, wait_limit=f.queue_buffer,
                                      government_by_week=self.public_bills, unit_cost=f.unit_cost,
                                      billed=self.billed, incremental_material=self.material(self.public_bills),
                                      short_cash_used=self.short_cash_used, sector_payroll=self.sector_payroll,
                                      private_material=self.private_material,
                                      queued_upkeep=self.upkeep, additional_inputs=dict(self.demand), error=self.error))


def coordinate(gd, world, facts, candidates, blocked=None):
    plan = ExecutionPlan(facts=facts)
    ledger = Ledger(gd, world, facts)
    pending = list(candidates)
    selected = Counter(r.get("building") for r in world.government_queue or ())
    university_limit = selected[UNIVERSITY] + profile(world).get("universities", {}).get("max_per_month", 2)
    if facts.innovation_gap is not None:
        university_limit = min(university_limit, facts.innovation_gap)
    cooldown = blocked or {}

    def priority(i):
        if i.kind != "build":
            return i.priority
        # Diminishing marginal return after actual admission, never calendar rotation.
        key = i.args["building"]
        if key == SECTOR and (facts.queue_buffer or ledger.policy):
            return i.priority / (1 + (.65 if ledger.backlog else .15) * selected[key])
        return i.priority / (1 + .55 * selected[key] + .25 * selected[i.args.get("goal")])

    seen = set()
    smallest = min((i.cost.points for i in pending if i.kind == "build" and i.cost.points), default=0)
    while pending:
        if ledger.full(smallest):
            # Avoid repeatedly rescoring hundreds of state alternatives after saturation.
            full = [i for i in pending if i.kind == "build" and not ledger.short_sector(i)]
            plan.rejected.extend(Rejection(i, "queue", "活跃窗口及后续队列已满") for i in full)
            seen.update(i.key for i in full)
            pending = [i for i in pending if i.kind != "build" or ledger.short_sector(i)]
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
        elif item.kind == "build" and item.args["building"] == UNIVERSITY and selected[UNIVERSITY] >= university_limit:
            reason = "innovation", "已覆盖创新缺口或达到本月大学上限"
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
