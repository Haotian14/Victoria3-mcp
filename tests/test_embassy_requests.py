"""Offline, restricted treaty-draft protocol. The fake rejects every other command."""
from copy import deepcopy

import pytest

from agent import treaties
from agent.actions import Actions, ActionStatus, TREATIES
from agent.bridge import BridgeError, GameError, PLAYER, PLAYER_MUT


PARTNER, OWN = "GBR", "CHI"
REF = [("partner", 0)]
PANEL = [("draft", 0)]
DEMANDS = "TreatyDraft.GetSelectedDemands"
OPEN = f"InformationPanelBar.OpenTreatyDraftPanelForNewDraft({PLAYER}.Self,Country.Self)"
ADD = f"TreatyDraft.AddArticle(GetArticleType('offer_embassy').Self,TreatyDraft.GetSecondCountry.Self,{PLAYER}.Self)"
SEND = "Execute(TreatyDraft.SendProposal)"
CLOSE = "InformationPanelBar.ClosePanel"
REMOVE = "TreatyDraft.RemoveArticle(ArticleDraft.Self)"
PERIOD = "TreatyDraft.SetBindingDays('(int32)1825')"
RISKS = ("TreatyDraft.WillThreatenNavalHostilities",
         "TreatyDraft.WillOweObligation(TreatyDraft.GetLeftCountry.Self)",
         "TreatyDraft.WillAskForObligation(TreatyDraft.GetLeftCountry.Self)",
         "TreatyDraft.WillCallInObligation(TreatyDraft.GetLeftCountry.Self)")


def article(kind="offer_embassy", source=PARTNER, target=OWN):
    return {"Article.HasType('offer_embassy')": "1" if kind == "offer_embassy" else "0",
            "Article.GetSourceCountry.GetTagName": source, "Article.GetTargetCountry.GetTagName": target}


def agreement(*terms, pending=False, days="1825", left="1810", frozen=False):
    return {"Treaty.GetNameNoFormatting": "London", "Treaty.IsDraft": "1" if pending else "0",
            "Treaty.IsValid": "1", "Treaty.IsFrozenFor(Treaty.GetFirstCountry.Self)": "1" if frozen else "0",
            "Treaty.IsFrozenFor(Treaty.GetSecondCountry.Self)": "0", "Treaty.GetBindingDays": days,
            "Treaty.GetBindingDaysLeft": left, "terms": list(terms or [article()])}


def embassy_draft():
    return {"ArticleDraft.HasType('offer_embassy')": "1", "ArticleDraft.HasType('money_transfer')": "0",
            "ArticleDraft.GetFirstOrSource.GetTagName": PARTNER, "ArticleDraft.GetSecondOrTarget.GetTagName": OWN,
            "ArticleDraft.HasAllRequiredInputsSet": "1", "ArticleDraft.IsPossible": "1",
            "ArticleDraft.GetNameNoFormatting": "使馆"}


class Draft:
    def __init__(self):
        self.writes = []
        self.table = {TREATIES: [], treaties.DRAFTS: []}
        self.selected = {DEMANDS: [], "TreatyDraft.GetSelectedOffers": [],
                         "TreatyDraft.GetSelectedMutualAgreements": []}
        self.draft = embassy_draft()
        self.flags = dict.fromkeys(RISKS, "0")
        self.open = False
        self.days = "365"
        self.sign = "1"
        self.accept = "1"
        self.rank = "7"
        self.relation = "50"
        self.conflict = "0"
        self.target = OWN
        self.partner = PARTNER
        self.recognition = True
        self.delivery = "pending"
        self.after_add = self.after_send = lambda: None

    def read(self, text, path=None):
        return self.read_many([text[1:-1]], path)[0]

    def read_many(self, fields, path=None):
        if path == PANEL:
            assert self.open
            values = {"TreatyDraft.GetFirstCountry.GetTagName": self.target,
                      "TreatyDraft.GetSecondCountry.GetTagName": self.partner,
                      "TreatyDraft.GetBindingDays": self.days,
                      "TreatyDraft.WillAIAccept(TreatyDraft.GetSecondCountry.Self)": self.accept,
                      "IsValid(TreatyDraft.SendProposal)": self.sign, **self.flags}
        elif path == REF:
            values = {"Country.GetTagName": PARTNER, "Country.GetRankNumber": self.rank,
                      f"{PLAYER}.GetRelationsWith(Country.Self)|2": self.relation}
        else:
            assert not path
            values = {f"{PLAYER}.GetTagName": OWN, f"{PLAYER}.GetRankNumber": "5",
                      f"{PLAYER}.IsInvolvedInActiveConflict": self.conflict}
        return [values[f] for f in fields]

    def rows(self, name, fields, path=None):
        if name == f"{PLAYER_MUT}.AccessActiveJournalEntries":
            return [["je_earn_recognition"]] if self.recognition else []
        if name in self.table:
            data = self.table[name]
        elif name == "Treaty.GetAllArticles":
            source, index = path[0]
            data = self.table[source][index]["terms"]
        else:
            assert self.open and path == PANEL
            data = self.selected[name]
        return [[record[f] for f in fields] for record in data]

    def exec(self, stmt, path=None):
        self.writes.append(stmt)
        if stmt == OPEN:
            assert path == REF and not self.open
            self.open = True
        elif stmt == PERIOD:
            assert self.open and path == PANEL
            self.days = "1825"
        elif stmt == ADD:
            assert self.open and path == PANEL
            self.selected[DEMANDS] = [deepcopy(self.draft)]
            self.after_add()
        elif stmt == REMOVE:
            assert self.open and path == PANEL + [(DEMANDS, 0)]
            self.selected[DEMANDS].pop()
        elif stmt == CLOSE:
            assert self.open and not path
            self.open = False
        elif stmt == SEND:
            assert self.open and path == PANEL
            if self.delivery in ("pending", "active"):
                pending = self.delivery == "pending"
                self.table[treaties.DRAFTS if pending else TREATIES].append(agreement(pending=pending))
            self.after_send()
            if self.delivery == "lost":
                raise BridgeError("lost acknowledgement")
        else:
            pytest.fail(f"Unexpected operation {stmt}")


@pytest.fixture
def draft(monkeypatch):
    b = Draft()
    monkeypatch.setattr(treaties.LawCommitments, "_draft_path",
                        lambda self, **kwargs: PANEL if b.open else None)
    monkeypatch.setattr(Actions, "country_ref", lambda self, tag: "partner")
    monkeypatch.setattr(treaties.time, "sleep", lambda _: None)
    return b


def request(draft, approve=lambda weekly: weekly == 0):
    return treaties.EmbassyRequests(draft).propose(PARTNER, 0, approve)


@pytest.mark.parametrize("keyword,value", [("max_weekly", x) for x in (-1, 1, True, .01, float("nan"))] +
                         [("binding_days", x) for x in (0, 1826, True, 3.5)]+[("partner", "STATE_LONDON")])
def test_illegal_inputs_cannot_open_or_change_draft(draft, keyword, value):
    request = dict(partner=PARTNER, max_weekly=0, approve=lambda _: True)
    with pytest.raises(ValueError):
        treaties.EmbassyRequests(draft).propose(**{**request, keyword: value})
    assert not draft.writes


@pytest.mark.parametrize("field,value", [("rank", "6"), ("rank", None), ("conflict", "1"),
                         ("relation", "-20"), ("recognition", False), ("open", True)])
def test_existing_panel_or_ineligible_partner_prevents_opening(draft, field, value):
    setattr(draft, field, value)
    assert request(draft).status == ActionStatus.BLOCKED
    assert not draft.writes


@pytest.mark.parametrize("flag", RISKS)
@pytest.mark.parametrize("value", ["1", None, "", "\x01missing"])
def test_unverifiable_draft_side_effects_are_never_sent(draft, flag, value):
    draft.flags[flag] = value
    assert request(draft).status == ActionStatus.BLOCKED
    assert draft.writes == [OPEN]


@pytest.mark.parametrize("fault", ["pending", "active", "frozen", "other_draft", "mixed"])
def test_no_second_treaty_or_interference_with_pending_drafts(draft, fault):
    pending = fault in ("pending", "other_draft")
    terms = [article(source="FRA" if fault == "other_draft" else PARTNER)]
    if fault == "mixed":
        terms.append(article("money_transfer", OWN, PARTNER))
    draft.table[treaties.DRAFTS if pending else TREATIES].append(
        agreement(*terms, pending=pending, frozen=fault == "frozen"))
    assert request(draft).status in (ActionStatus.NOOP, ActionStatus.BLOCKED)
    assert not draft.writes


@pytest.mark.parametrize("fault", ["reversed", "money", "wrong_country", "duplicate", "extra_offer",
                                    "extra_mutual", "lost_flags", "duration", "missing_type"])
def test_mismatched_or_extra_clauses_are_not_removed_or_submitted(draft, fault):
    def changed():
        row = draft.selected[DEMANDS][0]
        if fault == "reversed":
            row["ArticleDraft.GetFirstOrSource.GetTagName"] = OWN
            row["ArticleDraft.GetSecondOrTarget.GetTagName"] = PARTNER
        elif fault == "money":
            row["ArticleDraft.HasType('money_transfer')"] = "1"
        elif fault == "wrong_country":
            draft.partner = "FRA"
        elif fault == "duplicate":
            draft.selected[DEMANDS].append(embassy_draft())
        elif fault in ("extra_offer", "extra_mutual"):
            name = "Offers" if fault == "extra_offer" else "MutualAgreements"
            draft.selected["TreatyDraft.GetSelected"+name].append(embassy_draft())
        elif fault == "lost_flags":
            draft.flags[RISKS[0]] = None
        elif fault == "duration":
            draft.days = "3650"
        elif fault == "missing_type":
            row["ArticleDraft.HasType('offer_embassy')"] = None
    draft.after_add = changed
    assert not request(draft).ok
    assert draft.writes == [OPEN, PERIOD, ADD]


@pytest.mark.parametrize("fault", ["reject", "unavailable", "budget", "indeterminate", "preexisting"])
def test_discard_only_the_untouched_new_draft(draft, fault):
    if fault == "reject":
        draft.accept = "0"
    if fault == "unavailable":
        draft.sign = "0"
    if fault == "indeterminate":
        draft.accept = None
    if fault == "preexisting":
        draft.selected[DEMANDS].append(embassy_draft())
    result = request(draft, lambda fee: fault != "budget")
    assert not result.ok
    assert draft.writes == ([OPEN] if fault == "preexisting" else [OPEN, PERIOD, ADD, REMOVE, CLOSE])
    if fault == "reject":
        assert result.status == ActionStatus.REJECTED


@pytest.mark.parametrize("delivery", ["pending", "active"])
def test_exact_free_agreement_is_verified_and_never_resent(draft, delivery):
    draft.delivery = delivery
    result = request(draft)
    assert result.status == ActionStatus.APPLIED and result.after["status"] == delivery
    assert result.after["weekly"] == 0 and result.after["simple_transfer"]
    assert result.after["target"] == OWN and result.after["partner"] == PARTNER
    assert treaties.EmbassyRequests(draft).verify(PARTNER) == result.after
    assert request(draft).status == ActionStatus.NOOP
    assert draft.writes == [OPEN, PERIOD, ADD, SEND, CLOSE]


@pytest.mark.parametrize("fault", ["lost", "absent", "extra", "reverse", "duration", "expired", "duplicate"])
def test_unconfirmed_submission_never_retries_or_cleans_a_potentially_sent_draft(draft, fault):
    draft.delivery = fault
    if fault == "extra":
        draft.after_send = lambda: draft.table[TREATIES].append(agreement(article(), article("money_transfer", OWN, PARTNER)))
    if fault == "reverse":
        draft.after_send = lambda: draft.table[TREATIES].append(agreement(article(source=OWN, target=PARTNER)))
    if fault == "duration":
        draft.after_send = lambda: draft.table[TREATIES].append(agreement(days="3650"))
    if fault == "expired":
        draft.after_send = lambda: draft.table[TREATIES].append(agreement(frozen=True))
    if fault == "duplicate":
        draft.after_send = lambda: draft.table[TREATIES].extend([agreement(), agreement()])
    service = treaties.EmbassyRequests(draft)
    result = service.propose(PARTNER, 0, lambda _: True)
    assert result.status == ActionStatus.UNKNOWN
    assert service.propose(PARTNER, 0, lambda _: True).status == ActionStatus.UNKNOWN
    assert draft.writes == [OPEN, PERIOD, ADD, SEND]


def test_budget_callback_cannot_change_draft_before_submission(draft):
    def approve(_):
        draft.flags[RISKS[-1]] = "1"
        return True
    assert not request(draft, approve).ok
    assert draft.writes == [OPEN, PERIOD, ADD]


def test_zero_budget_is_rechecked_and_a_changed_partner_cannot_be_sent(draft):
    checks = []

    def approve(amount):
        checks.append(amount)
        draft.rank = "6"
        return True

    assert request(draft, approve).status == ActionStatus.BLOCKED
    assert checks == [0]
    assert draft.writes == [OPEN, PERIOD, ADD, REMOVE, CLOSE]


@pytest.mark.parametrize("field,value", [("accept", "0"), ("sign", "0"), ("conflict", "1"),
                                         ("recognition", False), ("relation", "nan")])
def test_late_invalidity_is_rechecked_before_send(draft, field, value):
    def approve(_):
        setattr(draft, field, value)
        return True
    assert not request(draft, approve).ok
    assert draft.writes == [OPEN, PERIOD, ADD, REMOVE, CLOSE]


def test_new_pending_draft_during_preflight_is_left_untouched(draft):
    def approve(_):
        draft.table[treaties.DRAFTS] = [agreement(article("trade_privilege"), pending=True)]
        return True
    assert request(draft, approve).status == ActionStatus.BLOCKED
    assert draft.writes == [OPEN, PERIOD, ADD]


def test_missing_selection_list_is_not_an_empty_offer(draft, monkeypatch):
    rows = draft.rows

    def incomplete(name, fields, path=None):
        if name == "TreatyDraft.GetSelectedOffers":
            return None
        return rows(name, fields, path)

    monkeypatch.setattr(draft, "rows", incomplete)
    assert request(draft).status == ActionStatus.BLOCKED
    assert draft.writes == [OPEN]


def test_unchanged_draft_can_be_rejected_without_a_paid_fallback(draft):
    draft.draft["ArticleDraft.IsPossible"] = "0"
    result = request(draft, lambda _: pytest.fail("unavailable article reached budget"))
    assert result.status == ActionStatus.BLOCKED
    assert draft.writes == [OPEN, PERIOD, ADD, REMOVE, CLOSE]


def test_draft_belongs_to_wrong_party_even_if_direction_looks_right(draft):
    draft.target = "FRA"
    result = request(draft)
    assert result.status == ActionStatus.BLOCKED
    assert draft.writes == [OPEN]


@pytest.mark.parametrize("timing", ["before_add", "after_add", "budget"])
def test_pre_submission_failure_discards_only_the_confirmed_local_draft(draft, timing, monkeypatch):
    def disconnect(*args):
        raise BridgeError("read interrupted")

    execute = draft.exec

    def guarded(stmt, path=None):
        if timing == "before_add" and stmt == ADD:
            raise GameError("cannot add this article")
        execute(stmt, path)

    monkeypatch.setattr(draft, "exec", guarded)
    if timing == "after_add":
        draft.after_add = disconnect
    result = request(draft, disconnect if timing == "budget" else lambda _: True)
    assert result.status == ActionStatus.BLOCKED
    assert not draft.open
    assert draft.writes == ([OPEN, PERIOD, CLOSE] if timing == "before_add" else
                            [OPEN, PERIOD, ADD, REMOVE, CLOSE])


def test_records_distinguish_active_pending_frozen_and_mixed_without_writing(draft):
    draft.table[TREATIES] = [
        agreement(article("trade_privilege")),
        agreement(article(), days="1,825", left="0"),
        agreement(article(source="FRA"), frozen=True),
        agreement(article(source="USA"), article("money_transfer", OWN, "USA")),
    ]
    draft.table[treaties.DRAFTS] = [agreement(article(source="PRU"), pending=True)]
    service = treaties.EmbassyRequests(draft)
    records = service.records()
    assert [(r["partner"], r["status"], r["target"], r["weekly"]) for r in records] == [
        ("GBR", "active", OWN, 0), ("FRA", "frozen", OWN, 0),
        ("USA", "active", OWN, None), ("PRU", "pending", OWN, 0)]
    assert service.verify("GBR") == records[0]
    assert service.verify("PRU") == records[-1]
    assert service.verify("FRA") is None and service.verify("USA") is None
    assert service.verify("GBR", binding_days=365) is None
    assert not draft.writes


@pytest.mark.parametrize("field,value", [
    ("Treaty.IsDraft", "1"), ("Treaty.IsValid", "0"), ("Treaty.IsFrozenFor(Treaty.GetFirstCountry.Self)", None),
    ("Treaty.GetBindingDays", ""), ("Treaty.GetBindingDaysLeft", "1826"), ("Treaty.GetBindingDays", "5 years"),
    ("terms", []), ("terms", [article(source="")]), ("terms", [article(target="FRA")]),
    ("terms", [dict(article(), **{"Article.HasType('offer_embassy')": "\x01unsupported"})]),
    ("terms", [article(), article()]),
])
def test_invalid_existing_treaties_do_not_become_evidence_of_absence(draft, field, value):
    source = agreement()
    source[field] = value
    draft.table[TREATIES].append(source)
    service = treaties.EmbassyRequests(draft)
    with pytest.raises(GameError):
        service.records()
    assert request(draft).status == ActionStatus.BLOCKED
    assert not draft.writes


def test_ambiguous_send_response_with_exact_receipt_needs_no_second_send(draft):
    def disconnect():
        raise BridgeError("lost response after send")
    draft.after_send = disconnect
    result = request(draft)
    assert result.status == ActionStatus.APPLIED and result.after["status"] == "pending"
    assert draft.writes.count(SEND) == 1 and REMOVE not in draft.writes


def test_missing_then_late_receipt_only_recovers_by_reading(draft):
    draft.delivery = "absent"
    service = treaties.EmbassyRequests(draft)
    assert service.propose(PARTNER, 0, lambda _: True).status == ActionStatus.UNKNOWN
    draft.table[TREATIES].append(agreement())
    assert service.verify(PARTNER)["status"] == "active"
    assert draft.writes == [OPEN, PERIOD, ADD, SEND]


@pytest.mark.parametrize("flag", RISKS)
def test_existing_law_commitment_path_also_refuses_extra_obligations(draft, flag):
    draft.flags[flag] = "1"
    result = treaties.LawCommitments(draft).propose(PARTNER, "law_mercantilism", 0, lambda _: True)
    assert result.status == ActionStatus.BLOCKED and draft.writes == [OPEN]
