"""法律承诺与免费使馆请求：真实条约草稿 → 输入条款 → 提案 → 生效条款核验。

与1.13.11界面同一套方法；只读取内存定位真实面板，不写游戏内存。
发送成功只记pending，不能算成法律承诺已生效。
"""
from __future__ import annotations

import re
import struct
import time
from math import isfinite
from typing import Callable

from agent.actions import Actions, ActionResult, TREATIES
from agent.bridge import Bridge, BridgeError, GameError, PLAYER, PLAYER_MUT, number, plain, FIELD_ERROR
from agent.observe import _name_index, journal_keys

DRAFTS = f"{PLAYER_MUT}.GetDraftTreaties"
_DRAFT_FLAGS = [
    "TreatyDraft.WillThreatenNavalHostilities",
    "TreatyDraft.WillOweObligation(TreatyDraft.GetLeftCountry.Self)",
    "TreatyDraft.WillAskForObligation(TreatyDraft.GetLeftCountry.Self)",
    "TreatyDraft.WillCallInObligation(TreatyDraft.GetLeftCountry.Self)",
]


def _peaceful_draft(bridge, path):
    """Obligations and naval threats are independent of the selected articles."""
    return bridge.read_many(_DRAFT_FLAGS, path) == ["0"] * len(_DRAFT_FLAGS)


class LawCommitments:
    def __init__(self, bridge: Bridge):
        self.b = bridge

    def records(self) -> list[dict]:
        """本国承担的法律承诺，区分草稿/冻结/已生效；重启后也能去重。"""
        own = self.b.read(f"[{PLAYER}.GetTagName]")
        by_name = _name_index("laws")
        out, seen = [], set()
        for source in (TREATIES, DRAFTS):
            fields = ["Treaty.GetNameNoFormatting", "Treaty.IsDraft", "Treaty.IsValid",
                      "Treaty.IsFrozenFor(Treaty.GetFirstCountry.Self)",
                      "Treaty.IsFrozenFor(Treaty.GetSecondCountry.Self)",
                      "Treaty.GetBindingDays", "Treaty.GetBindingDaysLeft"]
            for i, row in enumerate(self.b.rows(source, fields)):
                if any(v.startswith(FIELD_ERROR) for v in row):
                    raise GameError("法律承诺条约状态不可读")
                name, draft, valid, frozen_first, frozen_second, days, left = row
                if valid != "1":
                    continue
                articles = self.b.rows("Treaty.GetAllArticles", [
                    "Article.HasType('law_commitment')", "Article.HasType('money_transfer')",
                    "Article.GetSourceCountry.GetTagName", "Article.GetTargetCountry.GetTagName"], [(source, i)])
                if any(v.startswith(FIELD_ERROR) for a in articles for v in a):
                    raise GameError("法律承诺条款不可读")
                weekly = 0.0
                for ai, a in enumerate(articles):
                    if a[1] == '1' and a[2] == own:
                        weekly += number(self.b.read('[Article.GetQuantity]', [(source, i), ('Treaty.GetAllArticles', ai)])) or 0
                for ai, (law, _, actor, target) in enumerate(articles):
                    if law != "1" or actor != own:
                        continue
                    law_name, unfulfilled = self.b.read_many(['Article.GetLaw.GetNameNoFormatting',
                        'Article.GetNonFulfillmentDesc'], [(source, i), ('Treaty.GetAllArticles', ai)])
                    if law_name is None or unfulfilled is None:
                        raise GameError('法律承诺必填法/履约状态不可读')
                    key = by_name.get(plain(law_name))
                    if not key:
                        raise GameError(f"无法识别承诺法律：{plain(law_name)}")
                    frozen = frozen_first == '1' or frozen_second == '1'
                    status = 'pending' if draft == '1' else 'frozen' if frozen else 'at_risk' if plain(unfulfilled) else 'active'
                    identity = (name, target, key, status)
                    if identity not in seen:
                        seen.add(identity)
                        out.append(dict(name=plain(name), partner=target, law=key, status=status,
                                        weekly=weekly, binding_days=number(days), binding_days_left=number(left),
                                        source=source, index=i, non_fulfillment=plain(unfulfilled),
                                        frozen_first=frozen_first == '1', frozen_second=frozen_second == '1',
                                        simple_transfer=len(articles) == 2 and all(
                                            (a[0] == '1' or a[1] == '1') and a[2:] == [own, target] for a in articles)))
        return out

    def retire_completed(self, active_laws: set[str], target: str | None = None) -> ActionResult | None:
        """只退出已完成、已解绑定且没有附带权益/退出惩罚的纯承诺+转账。"""
        for r in self.records():
            if target is not None and r['name'] != target:
                continue
            if (r['status'] == 'pending' or r['law'] not in active_laws or not r['simple_transfer']
                    or r['binding_days_left'] is None or r['binding_days_left'] > 0):
                continue
            path = [(r['source'], r['index'])]
            name, days, penalty, valid = self.b.read_many(['Treaty.GetNameNoFormatting', 'Treaty.GetBindingDaysLeft',
                f'Treaty.GetWithdrawPenaltiesDesc({PLAYER}.Self)', 'IsValid(Treaty.WithdrawFromTreaty)'], path)
            if (plain(name or '') == r['name'] and number(days or '') == 0 and penalty is not None
                    and not plain(penalty) and valid == '1'):
                return Actions(self.b).withdraw_treaty(r['index'])
        return None

    def _draft_path(self, *, allow_absent=False) -> list | None:
        """每次按RTTI识别面板；不缓存进程地址或硬编码面板下标。"""
        def u64(addr):
            return struct.unpack("<Q", self.b.mem_read(addr, 8))[0]
        bar = struct.unpack_from("<Q", self.b.eval_raw("InformationPanelBar.AccessSelf"), 8)[0]
        header = self.b.mem_read(bar, 24)
        array = struct.unpack_from("<Q", header, 8)[0]
        capacity, size = struct.unpack_from("<II", header, 16)
        if allow_absent and size == 0 and capacity <= 128:
            return None
        if not 0 < size <= capacity <= 128:
            raise GameError("无法识别InformationPanelBar面板数组")
        for ptr in struct.unpack(f"<{size}Q", self.b.mem_read(array, size * 8)):
            if not ptr:
                continue
            try:
                locator = u64(u64(ptr) - 8)
                sig, _, _, type_rva, _, self_rva = struct.unpack("<6I", self.b.mem_read(locator, 24))
                if sig != 1:
                    if allow_absent:
                        raise GameError("面板类型不可辨，无法排除已有草稿")
                    continue
                name = self.b.mem_read(locator - self_rva + type_rva + 16, 96).split(b"\0")[0]
                if name == b".?AVCTreatyDraftPanel@@":
                    return [(f"=@{ptr:x}", 0), ("=TreatyDraftPanel.GetDraft", 0)]
            except (BridgeError, struct.error):
                if allow_absent:
                    raise GameError("面板读取不完整，无法排除已有草稿")
                continue
        if allow_absent:
            return None
        raise GameError("未找到真实TreatyDraftPanel，未发送条约")

    def propose(self, partner: str, law: str, max_weekly: float,
                approve: Callable[[float], bool], binding_days: int = 1825) -> ActionResult:
        """仅在游戏确定接受、条款及预算均通过时发送；approve须重读实时预算。"""
        if not re.fullmatch(r"[A-Z0-9_]{2,12}", partner) or not re.fullmatch(r"law_[a-z0-9_]+", law):
            raise ValueError("国家/法律key不合法")
        if binding_days != 1825 or not 0 <= max_weekly <= 5000:
            raise ValueError("承诺限5年、每周资金转让不超过5000")
        name = f"法律承诺 {law}（{partner}）"
        existing = [r for r in self.records() if r["law"] == law]
        if existing:
            return ActionResult(True, name, "已是存续承诺（含冻结/未履约），不重复付费", existing, existing,
                                status="noop")
        own = self.b.read(f"[{PLAYER}.GetTagName]")
        ref = [(Actions(self.b).country_ref(partner), 0)]
        self.b.exec(f"InformationPanelBar.OpenTreatyDraftPanelForNewDraft({PLAYER}.Self,Country.Self)", ref)
        path = self._draft_path()
        read = lambda expr: self.b.read(f"[{expr}]", path)
        if (read("TreatyDraft.GetFirstCountry.GetTagName"), read("TreatyDraft.GetSecondCountry.GetTagName")) != (own, partner):
            raise GameError("条约草稿双方不匹配，未发送")
        if not _peaceful_draft(self.b, path):
            return ActionResult(False, name, "无法排除威胁或附加义务，未修改或发送草稿", status="blocked")
        # 只操作本次新草稿；不在含其他条件的草稿上继续添加条款。
        if any(self.b.rows(f"TreatyDraft.GetSelected{part}", ["ArticleDraft.GetNameNoFormatting"], path)
               for part in ("Offers", "Demands", "MutualAgreements")):
            self.b.exec('InformationPanelBar.ClosePanel')
            return ActionResult(False, name, "新草稿已有其他条款，未覆盖或发送")
        self.b.exec(f"TreatyDraft.SetBindingDays('(int32){binding_days}')", path)
        article = path + [("TreatyDraft.GetSelectedOffers", 0)]
        try:
            self.b.exec_pair(f"TreatyDraft.AddArticle(GetArticleType('law_commitment').Self,{PLAYER}.Self,"
                             "TreatyDraft.GetSecondCountry.Self)",
                             f"ArticleDraft.SetLaw(GetLawType('{law}').Self)", path, article)
        except GameError as exc:
            # Adding a clause can be unavailable for this partner even with a
            # valid draft. SendProposal is a separate command, never issued here.
            self._clear_offers(path)
            if not any(r["law"] == law or r["status"] == "pending" for r in self.records()):
                return ActionResult(False, name, f"草稿未能添加条款，已核对未发送：{exc}")
            raise
        except BridgeError:
            self._clear_offers(path)
            raise
        if self.b.read(f"[ArticleDraft.IsLawTypeValidInput(GetLawType('{law}').Self)]", article) != "1":
            self._clear_offers(path)
            return ActionResult(False, name, "对方不支持目标法律或法律前置未满足")
        amount, money = 0.0, None
        for candidate in sorted({0, min(1000, max_weekly), min(2000, max_weekly), min(3200, max_weekly), max_weekly}):
            if candidate > 0:
                if money is None:
                    self.b.exec(f"TreatyDraft.AddArticle(GetArticleType('money_transfer').Self,{PLAYER}.Self,"
                                "TreatyDraft.GetSecondCountry.Self)", path)
                    money = path + [("TreatyDraft.GetSelectedOffers", 1)]
                self.b.exec(f"ArticleDraft.SetQuantity('(CFixedPoint){candidate:g}')", money)
            if read("TreatyDraft.WillAIAccept(TreatyDraft.GetSecondCountry.Self)") == "1":
                amount = candidate
                break
        else:
            self._clear_offers(path)
            return ActionResult(False, name, f"每周资金转让上限{max_weekly:g}内对方仍不确定接受")
        offers = self.b.rows("TreatyDraft.GetSelectedOffers", [
            "ArticleDraft.HasType('law_commitment')", "ArticleDraft.HasType('money_transfer')",
            "ArticleDraft.GetFirstOrSource.GetTagName", "ArticleDraft.GetSecondOrTarget.GetTagName",
            f"ObjectsEqual(ArticleDraft.GetLawType.Self,GetLawType('{law}').Self)",
            "ArticleDraft.GetQuantity", "ArticleDraft.HasAllRequiredInputsSet", "ArticleDraft.IsPossible"], path)
        expected = 2 if amount else 1
        if (len(offers) != expected or not offers or offers[0][:5] != ["1", "0", own, partner, "1"]
                or any(r[6:] != ["1", "1"] for r in offers)
                or (amount and (offers[1][:4] != ["0", "1", own, partner] or number(offers[1][5]) != amount))
                or number(read("TreatyDraft.GetBindingDays")) != binding_days
                or read("IsValid(TreatyDraft.SendProposal)") != "1"
                or any(self.b.rows(f'TreatyDraft.GetSelected{part}', ['ArticleDraft.GetNameNoFormatting'], path)
                       for part in ('Demands', 'MutualAgreements'))):
            self._clear_offers(path)
            return ActionResult(False, name, "条约条款/方向/金额核验失败，未发送")
        if not approve(amount):
            self._clear_offers(path)
            return ActionResult(False, name, f"每周转账{amount:g}未通过实时预算/履约条件", status="blocked")
        if not _peaceful_draft(self.b, path):
            return ActionResult(False, name, "威胁或附加义务状态变化，未发送条约", status="blocked")
        self.b.exec("Execute(TreatyDraft.SendProposal)", path)
        # 不再调用SendProposal；超时后也只能检查，不能重发。
        for _ in range(12):
            found = [r for r in self.records() if r["law"] == law and r["partner"] == partner
                     and r["weekly"] == amount and r["binding_days"] == binding_days]
            if found:
                self.b.exec("InformationPanelBar.ClosePanel")
                return ActionResult(True, name, f"{found[0]['status']}，持续转账{amount:g}/周", None, found[0])
            time.sleep(.1)
        return ActionResult(False, name, "已下发但未确认提案；禁止立即重发",
                            None, dict(status="unconfirmed", law=law, partner=partner, weekly=amount), status="unknown")

    def _clear_offers(self, path: list) -> None:
        """只清理本次新建、尚未发送的草稿，退出时不遗留空输入条款。"""
        for _ in range(2):
            if not self.b.rows('TreatyDraft.GetSelectedOffers', ['ArticleDraft.GetNameNoFormatting'], path):
                break
            self.b.exec('TreatyDraft.RemoveArticle(ArticleDraft.Self)', path + [('TreatyDraft.GetSelectedOffers', 0)])
        if self.b.rows('TreatyDraft.GetSelectedOffers', ['ArticleDraft.GetNameNoFormatting'], path):
            raise GameError("草稿剩余条款尚未核验，禁止重试")
        self.b.exec('InformationPanelBar.ClosePanel')


class EmbassyRequests:
    """Request one inward embassy through the existing treaty draft.

    Binding days are a withdrawal restriction, not a payment expiry. No offer,
    money, mutual agreement, obligation or naval threat is permitted. A sent
    draft is evidence of a proposal only. The recognition bar uses active ones.
    """
    _TREATY_FIELDS = ["Treaty.GetNameNoFormatting", "Treaty.IsDraft", "Treaty.IsValid",
                      "Treaty.IsFrozenFor(Treaty.GetFirstCountry.Self)",
                      "Treaty.IsFrozenFor(Treaty.GetSecondCountry.Self)",
                      "Treaty.GetBindingDays", "Treaty.GetBindingDaysLeft"]
    _ARTICLES = ["Article.HasType('offer_embassy')", "Article.GetSourceCountry.GetTagName",
                 "Article.GetTargetCountry.GetTagName"]
    _DEMANDS = "TreatyDraft.GetSelectedDemands"
    _TERMS = ["ArticleDraft.HasType('offer_embassy')", "ArticleDraft.HasType('money_transfer')",
              "ArticleDraft.GetFirstOrSource.GetTagName", "ArticleDraft.GetSecondOrTarget.GetTagName",
              "ArticleDraft.HasAllRequiredInputsSet", "ArticleDraft.IsPossible"]

    def __init__(self, bridge: Bridge):
        self.b = bridge
        self._panel = LawCommitments(bridge)
        self._unconfirmed: ActionResult | None = None

    @staticmethod
    def _validate(partner, max_weekly, binding_days):
        if not isinstance(partner, str) or not re.fullmatch(r"[A-Z0-9]{3}", partner):
            raise ValueError("使馆请求需要三位国家代码")
        if type(max_weekly) not in (float, int) or max_weekly != 0:
            raise ValueError("使馆请求仅允许零转账")
        if type(binding_days) is not int or not 1 <= binding_days <= 1825:
            raise ValueError("使馆请求约束期须为 1–1825 天")

    @staticmethod
    def _days(value):
        if (not isinstance(value, str) or len(value) > 20
                or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.0+)?", value)):
            raise GameError("条约约束期不可读")
        return int(value.split(".")[0].replace(",", ""))

    def _rows(self, source, fields, path=None):
        rows = self.b.rows(source, fields, path)
        if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) != len(fields) for row in rows):
            raise GameError(f"条约列表读取不完整（{source}）")
        return rows

    def _read(self, fields, path):
        values = self.b.read_many(fields, path)
        if not isinstance(values, list) or len(values) != len(fields):
            raise GameError("条约读数不完整")
        return values

    def _own(self):
        tag = self.b.read(f"[{PLAYER}.GetTagName]")
        if not isinstance(tag, str) or not re.fullmatch(r"[A-Z0-9]{3}", tag):
            raise GameError("无法核实请求使馆的国家")
        return tag

    def _scan(self, own):
        records, pending = [], False
        for source in (TREATIES, DRAFTS):
            rows = self._rows(source, self._TREATY_FIELDS)
            pending |= source == DRAFTS and bool(rows)
            for index, row in enumerate(rows):
                name, draft, valid, first, second, days, left = row
                if valid != "1" or draft != ("1" if source == DRAFTS else "0"):
                    raise GameError("条约有效性或草稿状态不一致")
                terms = self._rows("Treaty.GetAllArticles", self._ARTICLES, [(source, index)])
                if not terms or any(t[0] not in ("0", "1") for t in terms):
                    raise GameError("使馆条款类型不可读")
                incoming = [t for t in terms if t[0] == "1"]
                if not incoming:
                    continue
                if (len(incoming) != 1 or not isinstance(name, str) or not plain(name) or name.startswith(FIELD_ERROR)
                        or first not in ("0", "1") or second not in ("0", "1")):
                    raise GameError("使馆条约不唯一或冻结状态不可读")
                _, partner, target = incoming[0]
                if (not isinstance(partner, str) or not re.fullmatch(r"[A-Z0-9]{3}", partner)
                        or partner == own or target != own):
                    raise GameError("使馆条款来源或方向不符")
                days, left = self._days(days), self._days(left)
                if left > days:
                    raise GameError("使馆剩余约束期超过原约束期")
                frozen = first == "1" or second == "1"
                status = "frozen" if frozen else "pending" if draft == "1" else "active"
                simple = len(terms) == 1
                records.append(dict(name=plain(name), partner=partner, target=target, status=status,
                                    weekly=0 if simple else None, simple_transfer=simple,
                                    binding_days=days, binding_days_left=left, source=source, index=index))
        if self._own() != own:
            raise GameError("核验使馆期间玩家国家已变化")
        return records, pending

    def records(self) -> list[dict]:
        """Include mixed and frozen agreements for duplicate prevention only."""
        return self._scan(self._own())[0]

    def verify(self, partner: str, max_weekly: float = 0, binding_days: int = 1825) -> dict | None:
        """Read-only recovery. Ambiguous, paid or frozen treaties are not receipts."""
        self._validate(partner, max_weekly, binding_days)
        matches = [r for r in self.records() if r["partner"] == partner]
        if len(matches) != 1:
            return None
        row = matches[0]
        if (row["status"] in ("active", "pending") and row["simple_transfer"]
                and row["weekly"] == 0 and row["binding_days"] == binding_days):
            return row
        return None

    def _eligible(self, own, partner, ref):
        if (self._own() != own or own == partner or self.b.read(f"[{PLAYER}.IsInvolvedInActiveConflict]") != "0"
                or number(self.b.read(f"[{PLAYER}.GetRankNumber]") or "") not in (1, 3, 5)
                or "je_earn_recognition" not in journal_keys(self.b)):
            raise GameError("本国、和平状态或赢得认可日志未通过复核")
        tag, rank, relations = self._read(["Country.GetTagName", "Country.GetRankNumber",
                                          f"{PLAYER}.GetRelationsWith(Country.Self)|2"], ref)
        level = number(relations or "")
        if (tag != partner or number(rank or "") != 7 or level is None
                or not isfinite(level) or not -20 < level <= 100):
            raise GameError("未核实伙伴为关系高于 −20 的列强")

    def _inspect(self, path, own, partner, days=None):
        """Re-resolve ownership before each write, including before discarding."""
        if not path or self._panel._draft_path(allow_absent=True) != path or self._own() != own:
            raise GameError("草稿面板已改变")
        parties = self._read(["TreatyDraft.GetFirstCountry.GetTagName",
                              "TreatyDraft.GetSecondCountry.GetTagName"], path)
        if parties != [own, partner] or not _peaceful_draft(self.b, path):
            raise GameError("未能核实草稿双方或排除附加义务、威胁")
        if days is not None and self._days(self.b.read("[TreatyDraft.GetBindingDays]", path)) != days:
            raise GameError("草稿约束期不符")
        for part in ("Offers", "MutualAgreements"):
            if self._rows("TreatyDraft.GetSelected" + part, ["ArticleDraft.GetNameNoFormatting"], path):
                raise GameError("使馆草稿出现额外条件")
        demands = self._rows(self._DEMANDS, self._TERMS, path)
        if not demands:
            return None
        if len(demands) != 1 or demands[0][:4] != ["1", "0", partner, own]:
            raise GameError("使馆请求数量、方向或类型不符")
        return demands[0][4:]

    def _discard(self, path, own, partner, days):
        """Only remove our single, recognized clause from an unsent new draft."""
        if self._inspect(path, own, partner, days) is not None:
            self.b.exec("TreatyDraft.RemoveArticle(ArticleDraft.Self)", path + [(self._DEMANDS, 0)])
            if self._inspect(path, own, partner, days) is not None:
                raise GameError("草稿移除操作未确认")
        self.b.exec("InformationPanelBar.ClosePanel")

    def _objection(self, path, own, partner, days):
        fields = self._inspect(path, own, partner, days)
        if fields != ["1", "1"]:
            return "blocked", "使馆条款不可用或输入未核实"
        accepted, valid = self._read(["TreatyDraft.WillAIAccept(TreatyDraft.GetSecondCountry.Self)",
                                     "IsValid(TreatyDraft.SendProposal)"], path)
        if accepted == "0":
            return "rejected", "对方未确定接受零转账使馆请求"
        if accepted != "1" or valid != "1":
            return "blocked", "条约可提交性或对方接受状态未核实"
        return None

    def propose(self, partner: str, max_weekly: float, approve: Callable[[float], bool],
                binding_days: int = 1825) -> ActionResult:
        """Under the writer lease, send once. The controller persists UNKNOWN across restarts."""
        self._validate(partner, max_weekly, binding_days)
        if not callable(approve):
            raise ValueError("缺少发送前复核")
        if self._unconfirmed is not None:
            return self._unconfirmed
        name = f"请求使馆（{partner}）"
        try:
            own = self._own()
            existing, pending = self._scan(own)
            matches = [r for r in existing if r["partner"] == partner]
            if matches:
                return ActionResult(True, name, "已存在该国使馆条款，不重复请求", matches, matches, status="noop")
            if pending or self._panel._draft_path(allow_absent=True) is not None:
                raise GameError("已有待处理条约或草稿面板")
            ref = [(Actions(self.b).country_ref(partner), 0)]
            self._eligible(own, partner, ref)
            self.b.exec(f"InformationPanelBar.OpenTreatyDraftPanelForNewDraft({PLAYER}.Self,Country.Self)", ref)
            path = self._panel._draft_path()
            if self._inspect(path, own, partner) is not None:
                raise GameError("打开的草稿已有请求，保留原状")
            self.b.exec(f"TreatyDraft.SetBindingDays('(int32){binding_days}')", path)
            if self._inspect(path, own, partner, binding_days) is not None:
                raise GameError("草稿条件发生变化，保留原状")
            try:
                self.b.exec("TreatyDraft.AddArticle(GetArticleType('offer_embassy').Self,"
                            f"TreatyDraft.GetSecondCountry.Self,{PLAYER}.Self)", path)
            except (GameError, BridgeError) as exc:
                # AddArticle is not a proposal. Only discard if the read-back
                # still identifies the empty or single-clause draft we opened.
                self._discard(path, own, partner, binding_days)
                return ActionResult(False, name, f"未发送，无法添加使馆条款（{exc}）", status="blocked")
            objection = self._objection(path, own, partner, binding_days)
            if not objection:
                try:
                    if approve(0) is not True:
                        objection = "blocked", "未通过实时预算或履约检查"
                except (GameError, BridgeError, ValueError) as exc:
                    objection = "blocked", f"实时复核失败（{exc}）"
            if not objection:
                current, pending = self._scan(own)
                if pending or any(r["partner"] == partner for r in current):
                    raise GameError("复核期间出现条约或提案")
                try:
                    self._eligible(own, partner, ref)
                except GameError as exc:
                    objection = "blocked", str(exc)
                else:
                    objection = self._objection(path, own, partner, binding_days)
            if objection:
                self._discard(path, own, partner, binding_days)
                status, reason = objection
                return ActionResult(False, name, reason, status=status)
        except (GameError, BridgeError, ValueError, struct.error) as exc:
            return ActionResult(False, name, f"未发送使馆提案，{exc}", status="blocked")

        # Nothing below this line edits a clause or retries SendProposal.
        expected = dict(partner=partner, target=own, weekly=0, binding_days=binding_days, status="unconfirmed")
        self._unconfirmed = ActionResult(False, name, "使馆请求结果未知，禁止重发", None, expected, status="unknown")
        try:
            self.b.exec("Execute(TreatyDraft.SendProposal)", path)
        except (BridgeError, GameError) as exc:
            self._unconfirmed.detail += f"（{exc}）"
        for _ in range(12):
            try:
                receipt = self.verify(partner, 0, binding_days)
            except (BridgeError, GameError):
                break
            if receipt and receipt["target"] == own:
                self._unconfirmed = None
                try:
                    if self._inspect(path, own, partner, binding_days) is not None:
                        self.b.exec("InformationPanelBar.ClosePanel")
                except (BridgeError, GameError, struct.error):
                    pass  # The game may already have closed or replaced this panel.
                return ActionResult(True, name, f"零转账，条约状态 {receipt['status']}", None, receipt)
            time.sleep(.1)
        return self._unconfirmed
