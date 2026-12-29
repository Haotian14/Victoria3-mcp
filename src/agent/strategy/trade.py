"""贸易政策：基于实时市场供需与价格信号调节进出口关税与补贴。"""

from __future__ import annotations

from agent.observe import Snapshot
from agent.strategy.config import Decision, profile

DEFAULT_GOODS = (
    "meat", "wood", "groceries", "iron", "tools", "coal",
    "fabric", "clothes", "furniture", "paper", "glass", "grain",
)


def _signal(p: dict) -> tuple[float, float, float]:
    buy = float(p.get("buy") or 0.0)
    sell = float(p.get("sell") or 0.0)
    price = float(p.get("price") or 0.0)
    base = float(p.get("base") or 0.0)
    return buy / max(sell, 1.0), sell / max(buy, 1.0), (price / base if base else 0.0)


def candidates(snap: Snapshot) -> list[Decision]:
    spec = profile(snap).get("trade") or {}
    if snap.trade_policies is None:
        return []
    goods = spec.get("goods") or DEFAULT_GOODS
    short = float(spec.get("shortage_ratio", 1.2))
    severe = float(spec.get("severe_ratio", 1.5))
    price_short = float(spec.get("price_shortage_ratio", 1.25))
    price_exit = float(spec.get("price_exit_ratio", 1.1))
    price_over = float(spec.get("price_oversupply_ratio", 0.8))
    exit_ratio = float(spec.get("exit_ratio", 1.05))
    over = float(spec.get("oversupply_ratio", 1.3))
    balance = snap.country.get("balance") or 0.0
    qing = snap.country.get("tag") == "CHI"
    food_guard = qing and ((snap.country.get("law_enactment") or {}).get("law") == "law_tenant_farmers"
                           or (snap.country.get("sol") or 99) < 9)
    out: list[Decision] = []
    for g in goods:
        cur = snap.trade_policies.get(g) or {}
        if not cur:
            continue
        p = snap.prices.get(g) or {}
        if not p.get("buy") and not p.get("sell"):
            continue
        buy_ratio, sell_ratio, price_ratio = _signal(p)
        cur_i, cur_e = cur.get("Import", ""), cur.get("Export", "")
        # Opium dependence is itself the event trigger. Treating it as a
        # generic shortage used to remove its import tariff on day one.
        if qing and g == "opium":
            if (snap.country.get("opium_unresolved") and not snap.country.get("opium_target")
                    and not snap.country.get("opium_conceded") and cur_i and cur_i != "TariffsMax"):
                out.append(Decision("trade_policy", {"goods": g, "side": "Import", "policy": "TariffsMax"},
                                    "抑制鸦片进口，关税本身无法确保消除危机", score=4e4))
            continue
        if g == "grain" and food_guard:
            if cur_i and cur_i != "TariffsNone":
                out.append(Decision("trade_policy", {"goods": g, "side": "Import", "policy": "TariffsNone"},
                                    "粮食安全：取消粮食进口关税", score=3e4))
            if cur_e and cur_e not in ("TariffsHigh", "TariffsMax"):
                out.append(Decision("trade_policy", {"goods": g, "side": "Export", "policy": "TariffsHigh"},
                                    "粮食安全：保留本地谷物，避免补贴出口", score=3e4 - 1))
            continue
        if buy_ratio >= short or price_ratio >= price_short:
            if cur_i != "TariffsNone":
                out.append(Decision("trade_policy", {"goods": g, "side": "Import", "policy": "TariffsNone"},
                                    f"{g} 缺货（买/卖 {buy_ratio:.1f}，价/基 {price_ratio:.2f}）：进口零关税",
                                    score=2e4 + buy_ratio))
            if (buy_ratio >= severe or price_ratio >= severe) and cur_e not in ("TariffsHigh", "TariffsMax"):
                out.append(Decision("trade_policy", {"goods": g, "side": "Export", "policy": "TariffsHigh"},
                                    f"{g} 严重缺货：出口高关税，优先国内供给",
                                    score=2e4 + buy_ratio - 0.1))
        elif sell_ratio >= over or (price_ratio and price_ratio <= price_over):
            if cur_i not in ("TariffsHigh", "TariffsMax"):
                out.append(Decision("trade_policy", {"goods": g, "side": "Import", "policy": "TariffsHigh"},
                                    f"{g} 过剩（卖/买 {sell_ratio:.1f}，价/基 {price_ratio:.2f}）：进口高关税",
                                    score=1e4 + sell_ratio))
            severe_over = sell_ratio >= severe or (price_ratio and price_ratio <= max(0.0, price_over - 0.15))
            target_e = "SubventionsLow" if severe_over and balance > 0 else "TariffsNone"
            needs = (
                cur_e not in ("SubventionsLow", "SubventionsHigh", "SubventionsMax")
                if target_e == "SubventionsLow"
                else cur_e in ("TariffsLow", "TariffsHigh", "TariffsMax")
            )
            if needs:
                out.append(Decision("trade_policy", {"goods": g, "side": "Export", "policy": target_e},
                                    f"{g} 过剩：出口{'低补贴' if target_e == 'SubventionsLow' else '零关税'}",
                                    score=1e4 + sell_ratio - 0.2))
        elif buy_ratio <= exit_ratio and price_ratio <= price_exit:
            if cur_i not in ("TariffsLow", ""):
                out.append(Decision("trade_policy", {"goods": g, "side": "Import", "policy": "TariffsLow"},
                                    f"{g} 供需恢复：进口关税回 Low", score=1e3 + buy_ratio))
            if cur_e in ("TariffsHigh", "TariffsMax", "SubventionsLow", "SubventionsHigh", "SubventionsMax"):
                out.append(Decision("trade_policy", {"goods": g, "side": "Export", "policy": "TariffsLow"},
                                    f"{g} 缺货缓解：出口关税回 Low", score=1e3 + buy_ratio - 0.1))
    out.sort(key=lambda d: d.score, reverse=True)
    return out[: int(spec.get("max_per_month", 2))]
