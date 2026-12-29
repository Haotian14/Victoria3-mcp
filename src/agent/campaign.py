"""Long-lived, single-writer client of the project's registered MCP tools.

Call the registered Python handlers in-process on the lease-owning thread. This
doesn't need a chat client, an LLM, stdio, or a second bridge connection.
"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from agent import gamedata, paths, save
from agent.bridge import BridgeError, GameError
from agent.campaign_history import (active_log_lines, append_jsonl, capture_decision, checkpoint_history,
                                    log_join, restore_history)
from agent.game import Date
from agent.session import RecoveryRequired, check_checkpoint
from agent.strategy.config import cfg, strategy_file

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / "logs"
END = Date(1936, 1, 1)  # common/defines/00_defines.txt, 1.15.3
OPENING = Date(1836, 1, 1)
ACTIVE = {"starting", "playing", "saving", "recovering"}
TRANSIENT = {"BridgeError", "TimeoutError"}
BACKOFF = (2, 5, 15)
KEYS = ("date", "country", "tag", "population", "gdp", "money", "tax_level", "queue_government",
        "queue_private", "researching", "construction", "law_enactment", "laws")


class MissingAutosave(RecoveryRequired):
    """No new file appeared. A new but unverifiable file is a different failure."""


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def atomic_json(path, data):
    atomic_bytes(path, json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8"))


def atomic_bytes(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid4().hex[:12]}.tmp")
    try:
        with tmp.open("xb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        for delay in (.02, .1, .3, None):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if delay is None:
                    raise
                time.sleep(delay)
    finally:
        tmp.unlink(missing_ok=True)


def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def valid_label(label):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}", label):
        raise ValueError("战役名称限 1–40 个英文字母、数字、下划线或短横线")
    return label


def save_path(name):
    if not re.fullmatch(r"[\w][\w-]{0,119}", name):
        raise ValueError("需要本地存档名，不含路径、空格或 .v3")
    path = Path(paths.save_dir()) / f"{name}.v3"
    if path.is_symlink() or not path.is_file():
        raise RecoveryRequired(f"找不到本地存档 {name}")
    return path


def verified_save(name, version, *, digest=None, date=None, country=None):
    path = save_path(name)
    before = path.stat()
    meta = save.peek_meta(path)
    if (meta.get("version") != version or not meta.get("game_date") or not meta.get("name")
            or (date and date != meta["game_date"]) or (country and country != meta["name"])):
        raise RecoveryRequired(f"存档版本、日期或国家不符 {meta}")
    actual = sha256(path)
    after = path.stat()
    if ((before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns)
            or digest is not None and digest != actual):
        raise RecoveryRequired(f"存档校验失败 {name}")
    return dict(meta, save=name, path=str(path), sha256=actual, size=after.st_size)


def fresh_autosave(since_ns, date, country, version, timeout=90):
    """Wait for a new, complete annual save. Reject last campaign's same-day file."""
    path = Path(paths.save_dir()) / "autosave.v3"
    end = time.monotonic() + timeout
    previous = None
    saw_new_file = False
    while time.monotonic() < end:
        try:
            stat = path.stat()
            key = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
            saw_new_file |= stat.st_mtime_ns >= since_ns
            if (stat.st_mtime_ns >= since_ns and key == previous and stat.st_size > 0
                    and save.peek_meta(path).get("game_date") == date):
                record = verified_save("autosave", version, date=date, country=country)
                after = path.stat()
                if key == (after.st_size, after.st_mtime_ns, after.st_ino):
                    return record
            previous = key
        except FileNotFoundError:
            previous = None
        except PermissionError:
            saw_new_file = True  # Cannot establish absence while access is denied.
            previous = None
        time.sleep(1)
    if saw_new_file:
        raise RecoveryRequired(f"无法核验本战役写完的 {date} 年度自动存档")
    raise MissingAutosave(f"没有找到本战役新写入的 {date} 年度自动存档")


def identity(health):
    if not health.get("ok") or not health.get("pid"):
        raise BridgeError(health.get("error") or "桥接服务不可用")
    return f"{health['pid']}:{health.get('base', '')}"


def signature(world):
    result = {k: world.get(k) for k in KEYS}
    if result["law_enactment"]:
        # Derived calendar projections were added after the original control
        # runs. Preserve all fields used by the v1 checkpoint fingerprint.
        result["law_enactment"] = {k: v for k, v in result["law_enactment"].items()
                                   if k not in ("phase_number", "remaining_days", "total_days")}
    return result


def code_revision():
    """Identify the exact policy and controller loaded by this process, including uncommitted changes."""
    src = ROOT / "src" / "agent"
    files = [*src.glob("*.py"), *(src / "strategy").glob("*.py"),
             src / "data" / "strategy.json", src / "data" / "journal_entries.json", ROOT / "scripts" / "campaign.py"]
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def latest(logs=LOGS):
    return valid_label(load_json(Path(logs) / "campaign.json")["label"])


@contextmanager
def campaign_strategy(folder, previous, supplied):
    """Use the last explicit override for this campaign, never its parent's."""
    original = os.environ.get("V3MCP_STRATEGY")
    override = supplied or original
    expected = None
    if not override and previous.get("strategy_override"):
        expected = previous.get("strategy")
        if not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected):
            raise RecoveryRequired("缺少自定义策略校验码，请显式指定 --strategy")
        override = folder / f"strategy-{expected[:12]}.json"
    path = Path(override or strategy_file()).resolve(strict=True)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected and digest != expected:
        raise RecoveryRequired("自定义策略副本校验失败，请显式指定 --strategy")
    cfg.cache_clear()
    try:
        os.environ["V3MCP_STRATEGY"] = str(path)
        config = cfg()
        if not all(k in config for k in ("construction", "production", "budget", "politics", "tech_priority")):
            raise ValueError("策略 JSON 不完整，未启动游戏")
        if config != json.loads(raw):
            raise RecoveryRequired("加载期间策略文件发生变化，未启动游戏")
        yield raw, digest, bool(override)
    finally:
        if original is None:
            os.environ.pop("V3MCP_STRATEGY", None)
        else:
            os.environ["V3MCP_STRATEGY"] = original
        cfg.cache_clear()


def checkpoint_control(folder, data, record):
    """Check both halves of a pair before allowing a restart or disk restore."""
    path = folder / record["control"]
    if path.resolve().parent != folder.resolve() or path.is_symlink():
        raise RecoveryRequired("断点文件路径不属于本战役")
    payload = path.read_bytes()
    if hashlib.sha256(payload).hexdigest() != record["control_hash"]:
        raise RecoveryRequired("策略记忆与磁盘断点的校验不符")
    saved = json.loads(payload)
    check_checkpoint(saved, data["session"], data["tag"], record["game_date"])
    return saved


def branch_source(logs, label, year, tag, version):
    """Find the verified disk and controller pair without modifying its parent."""
    parent = Path(logs) / "campaigns" / valid_label(label)
    data = load_json(parent / "status.json")
    date = str(Date(year, 1, 1))
    if data["tag"] != tag or data["version"] != version or data["label"] != label:
        raise RecoveryRequired("分支来源的战役、国家或版本不符")
    record = next((s for s in reversed(data["checkpoints"])
                   if s["game_date"] == date and s["save"].startswith("v3mcp_")), None)
    if not record:
        raise RecoveryRequired(f"没有 {label} 在 {date} 的独立副本")
    before = verified_save(record["save"], version, digest=record["sha256"], date=date, country=record["name"])
    return before, checkpoint_control(parent, data, record)


class Campaign:
    def __init__(self, tools, label, logs=LOGS):
        self.tools = tools
        self.sessions = tools.sessions
        self.logs = Path(logs)
        self.label = valid_label(label)
        self.folder = self.logs / "campaigns" / self.label
        self.path = self.folder / "status.json"
        self.stop_file = self.folder / "stop"
        self.stop_at_save = self.folder / "stop-at-save"
        self.data = {}

    def update(self, status, **fields):
        self.data.update(status=status, updated=time.strftime("%Y-%m-%d %H:%M:%S"),
                         worker=os.getpid(), **fields)
        atomic_json(self.path, self.data)

    def log(self, message):
        print(time.strftime("%H:%M:%S"), self.label, message, flush=True)

    def world(self, full=False):
        return self.tools.get_state(states_limit=999 if full else 0, buildings=full)

    def paused(self):
        result = self.tools.query("[TimeKeeper.IsPaused]")
        if result.get("raw") not in ("0", "1"):
            raise BridgeError(result.get("error") or "桥接未返回有效时钟状态")
        return result["raw"] == "1"

    def generation(self):
        return identity(self.tools.health())

    def read_retry(self, read):
        """Retry post-launch / final observations without repeating any game command."""
        for attempt, delay in enumerate((*BACKOFF, None)):
            try:
                result = read()
            except (BridgeError, TimeoutError) as exc:
                self.data["errors"] += 1
                if delay is None:
                    raise
                self.log(f"状态读取暂时失败，{delay} 秒后重试 {exc}")
                time.sleep(delay)
            else:
                if attempt:
                    self.data["recoveries"] += 1
                return result

    def loaded_world(self, tag, date, country=None, *, full=False):
        generation = self.read_retry(self.generation)
        state = self.read_retry(lambda: self.world(full=full))
        if (state.get("tag") != tag or state.get("date") != date
                or (country and state.get("country") != country) or not self.read_retry(self.paused)
                or self.read_retry(self.generation) != generation):
            raise RecoveryRequired("开局或读档后进程、国家、暂停状态或日期不符")
        return state, generation

    def check_replacement(self, proof):
        """Require an explicit receipt for this paused process, plus two equal files."""
        if not proof:
            return False
        previous_data = None
        if proof == "latest":
            if not self.tools.running():
                return False
            previous = self.logs / "campaigns" / latest(self.logs)
            data = previous_data = load_json(previous / "status.json")
            if data.get("status") not in ("stopped", "milestone", "finished") or not data.get("checkpoints"):
                raise RecoveryRequired("上一局未停在可核验的存档处，拒绝重启")
            last = data["checkpoints"][-1]
            if (data["label"] != previous.name or not last["save"].startswith("v3mcp_")
                    or last["game_date"] != data["date"]
                    or last.get("signature") != data["signature"]):
                raise RecoveryRequired("最近副本与当前战役进度不符，拒绝重启")
            checkpoint_control(previous, data, last)
            proof = previous / f"save-{Date.parse(last['game_date']).year}.json"
        receipt = load_json(proof)
        if previous_data and any(receipt.get(key) != last.get(key) for key in ("sha256", "save", "signature")):
            raise RecoveryRequired("独立存档校验记录不符，拒绝重启")
        h = self.tools.health()
        generation = identity(h)
        state = self.world()
        if (not receipt.get("paused") or receipt.get("pid") != h["pid"] or not self.paused()
                or receipt.get("generation", generation) != generation
                or previous_data and previous_data["generation"] != generation
                or receipt.get("game_date") != state["date"] or receipt.get("name") != state["country"]
                or not receipt.get("sha256") or receipt["save"] == "autosave"
                or receipt.get("signature") != signature(state)):
            raise RecoveryRequired("当前战役未与已暂停的存档记录匹配，拒绝重启")
        checked = verified_save(receipt["save"], gamedata.get().version, digest=receipt["sha256"],
                                date=state["date"], country=state["country"])
        source = save_path("autosave")
        if sha256(source) != checked["sha256"] or source.samefile(checked["path"]):
            raise RecoveryRequired("当前自动存档没有独立的相同副本，拒绝重启")
        control = self.sessions.control()
        if previous_data or control:
            expected_id = previous_data["session"] if previous_data else receipt.get("session", control.get("id"))
            if control.get("generation") != generation:
                raise RecoveryRequired("会话与当前进程不符，拒绝重启")
            check_checkpoint(control, expected_id, state["tag"], state["date"])
        if identity(self.tools.health()) != generation or not self.paused():
            raise RecoveryRequired("核验期间游戏进程或暂停状态变化，拒绝重启")
        return True

    def start(self, mode, tag, until, source="", replace=None, year=None, *, override=None):
        if self.path.exists():
            raise FileExistsError(f"战役 {self.label} 已存在，请换名或使用 resume")
        version = gamedata.get().version
        if not OPENING < until <= END:
            raise ValueError("截止年份应在 1837 至 1936 之间")
        if mode not in ("new", "load", "branch") or not re.fullmatch(r"[A-Z0-9]{3}", tag):
            raise ValueError("启动方式或国家代码无效")
        saved = None
        before = verified_save(source, version) if mode == "load" else None
        if mode == "branch":
            before, saved = branch_source(self.logs, source, year, tag, version)
        first = Date.parse(before["game_date"]) if before else OPENING
        if first >= until:
            raise ValueError("起始存档已到达目标日期")
        restart = self.check_replacement(replace)
        if not restart and self.tools.running():
            raise RecoveryRequired("游戏已在运行，保留当前进度。已有战役请使用 resume")
        self.folder.mkdir(parents=True, exist_ok=True)
        if restart and self.sessions.control():
            atomic_json(self.folder / "prior-session.json", self.sessions.control())
        self.update("starting", label=self.label, mode=mode, version=version, tag=tag, first=str(first),
                    until=str(until), source=before, recoveries=0, errors=0, checkpoints=[], months=0,
                    parent=source if saved else None,
                    started=time.strftime("%Y-%m-%d %H:%M:%S"))
        self.log(f"启动 {tag} {first} → {until}")
        atomic_json(self.logs / "campaign.json", {"label": self.label})
        result = (self.tools.new_game(tag=tag, restart=restart) if mode == "new"
                  else self.tools.launch_game(save=before["save"], restart=restart))
        if not result.get("ok"):
            raise RecoveryRequired(result.get("error", "游戏启动失败"))
        if not before and result.get("version") != version:
            raise RecoveryRequired("开局版本不符")
        live, generation = self.loaded_world(tag, str(first), before["name"] if before else None, full=True)
        atomic_json(self.folder / "opening.json", live)
        if saved:
            self.sessions.restore_control(saved)
        # A preview can fail after the game has been launched and verified.
        # Keep enough evidence to retry that read without launching again.
        pending = {"control": saved["id"] if saved else None}
        if override:
            raw, digest = override
            atomic_bytes(self.folder / f"strategy-{digest[:12]}.json", raw)
            pending.update(strategy=digest, strategy_override=True)
        self.update("starting", generation=generation, date=live["date"], signature=signature(live),
                    country=live["country"], save_since_ns=time.time_ns(), pending_opening=pending)
        self.finish_opening()

    def finish_opening(self):
        pending, before = self.data["pending_opening"], self.data.get("source")
        generation, tag, date = self.data["generation"], self.data["tag"], self.data["first"]
        if self.data.get("months") != 0 or self.data.get("runs") or self.data["date"] != date:
            raise RecoveryRequired("已有战役进度，禁止重复开局")
        control = self.sessions.control()
        if pending.get("control") and control.get("id") != pending["control"]:
            raise RecoveryRequired("分支开局的策略记忆不符")
        if control:
            check_checkpoint(control, control["id"], tag, date)
            if control.get("generation") != generation or control["memory"].get("last_step_date"):
                raise RecoveryRequired("开局会话不符或已有当月操作")
        opening_plan = self.read_retry(self.tools.advise)
        control = self.sessions.control()
        if (self.read_retry(self.generation) != generation or control.get("generation") != generation
                or control.get("tag") != tag or control.get("last_date") != date
                or (pending.get("control") and control.get("id") != pending["control"])
                or not self.read_retry(self.paused)):
            raise RecoveryRequired("开局身份不符")
        check_checkpoint(control, control["id"], tag, date)
        atomic_json(self.folder / "plan.json", opening_plan)
        self.data.pop("pending_opening")
        self.update("playing", session=control["id"], error=None)
        if before:
            self.remember_save(before, control)
        self.log("开局已核验 " + " / ".join(opening_plan["plan"][:8]))

    def remember_save(self, record, control):
        date = record["game_date"]
        check_checkpoint(control, self.data["session"], self.data["tag"], self.data["date"])
        live, saved = Date.parse(self.data["date"]), Date.parse(date)
        last_step = control["memory"].get("last_step_date")
        if (control.get("generation") != self.data["generation"] or live < saved
                or live.months_since(saved) != 0 or last_step and Date.parse(last_step) >= saved):
            raise RecoveryRequired("存档与策略记录的进程或决策日期不符，不能配对")
        sidecar = deepcopy(control)
        # Overshoot by a day at speed 5 is possible. Autosaves precede the
        # first decision of the new year. Do not carry an old step receipt.
        sidecar["last_date"] = date
        sidecar["memory"].update(last_observed_date=date, last_step_result=None, last_step_date=None)
        path = self.folder / f"control-{date}-{record['sha256'][:10]}.json"
        atomic_json(path, sidecar)
        history = checkpoint_history(self.folder, self.logs, self.data)
        self.data["checkpoints"].append(dict(record, control=path.name, control_hash=sha256(path), **history))
        self.update("playing", last_save=record["save"])

    def archive(self, state):
        date = Date.parse(state["date"])
        expected = f"{date.year}.1.1"
        self.update("saving")
        try:
            record = fresh_autosave(self.data["save_since_ns"], expected, state["country"], self.data["version"])
        except MissingAutosave:
            # The end screen may precede the 1936 autosave. Only an observed,
            # completed December advance can count without a new disk receipt.
            if date < END or date.month != 1 or self.data["until"] != str(END):
                raise
            control = self.sessions.control()
            check_checkpoint(control, self.data["session"], self.data["tag"], str(date))
            memory = control["memory"]
            step = memory.get("last_step_date")
            if (control.get("generation") != self.data["generation"] or not step
                    or Date.parse(step).next_month() != END or memory.get("last_observed_date") != str(date)):
                raise
            warning = f"已到达 {date}，未发现新的终局自动存档。最近可用存档为 {self.data.get('last_save', '无')}。"
            self.update("playing", final_save_warning=warning, signature=signature(state))
            self.log(warning)
            return
        years = date.year - Date.parse(self.data["first"]).year
        if (years % 5 == 0 or date.year == END.year - 1 or date >= Date.parse(self.data["until"])
                or self.stop_at_save.exists()):
            label = f"{self.label}_{date.year}"
            try:
                result = self.tools.checkpoint(label=label, date=expected, country=state["country"])
            except FileExistsError:
                # A previous branch or interrupted checkpoint owns that name.
                # Give the new immutable copy its own name.
                result = self.tools.checkpoint(label=label + "_" + uuid4().hex[:8],
                                               date=expected, country=state["country"])
            record = verified_save(result["save"], self.data["version"], digest=record["sha256"],
                                   date=expected, country=state["country"])
        health = self.tools.health()
        if identity(health) != self.data["generation"] or not self.paused():
            raise RecoveryRequired("存档期间游戏进程或暂停状态变化")
        record.update(pid=health["pid"], generation=self.data["generation"], session=self.data["session"],
                      paused=True, signature=signature(state))
        self.data.pop("final_save_warning", None)
        atomic_json(self.folder / f"save-{date.year}.json", record)
        self.remember_save(record, self.sessions.control())
        self.log(f"已核验存档 {record['save']} {expected} {record['sha256'][:12]}")
        if self.stop_at_save.exists() and record["save"] != "autosave":
            self.stop_file.touch()

    def restore(self, *, restart=False):
        """A missing game process permits a verified disk restore, never a blind restart."""
        for index in reversed(range(len(self.data["checkpoints"]))):
            record = self.data["checkpoints"][index]
            try:
                verified_save(record["save"], self.data["version"], digest=record["sha256"],
                              date=record["game_date"], country=record["name"])
                saved = checkpoint_control(self.folder, self.data, record)
            except (OSError, RecoveryRequired) as exc:
                if restart:
                    raise
                self.log(f"跳过不可用的断点 {exc}")
                continue
            if restart:
                if (record["game_date"] != self.data["date"] or record["save"] == "autosave"
                        or record.get("signature") != self.data["signature"]):
                    raise RecoveryRequired("不能用旧存档覆盖当前进度")
                proof = self.folder / f"save-{Date.parse(record['game_date']).year}.json"
                if load_json(proof)["sha256"] != record["sha256"] or not self.check_replacement(proof):
                    raise RecoveryRequired("重启凭据与存档不符")
            elif self.tools.running():
                raise RecoveryRequired("已有游戏进程，禁止自动覆盖")
            self.log(f"从 {record['save']} 回到 {record['game_date']}")
            result = self.tools.launch_game(save=record["save"], restart=restart)
            if not result["ok"]:
                raise RecoveryRequired(result["error"])
            state, generation = self.loaded_world(self.data["tag"], record["game_date"], record["name"])
            self.sessions.restore_control(saved)
            control = self.sessions.control()
            if (control.get("generation") != generation or self.read_retry(self.generation) != generation
                    or not self.read_retry(self.paused)):
                raise RecoveryRequired("恢复期间游戏进程或暂停状态变化")
            check_checkpoint(control, self.data["session"], self.data["tag"], state["date"])
            transition = restore_history(self.folder, self.logs, self.data, record)
            if transition.get("log_errors"):
                self.log(f"游戏和控制断点已验证，部分统计无法还原 {transition['log_errors']}")
            if index < len(self.data["checkpoints"]) - 1:
                self.data.setdefault("superseded", []).extend(self.data["checkpoints"][index+1:])
                self.data["checkpoints"] = self.data["checkpoints"][:index+1]
            if (state["date"] != self.data["date"] or transition.get("log_errors")
                    or transition["months"][0] != transition["months"][1]):
                self.data.pop("metrics", None)
            self.data.pop("final_save_warning", None)
            self.update("playing", generation=generation,
                        date=state["date"], signature=signature(state), save_since_ns=time.time_ns(), error=None,
                        recoveries=self.data["recoveries"]+1, last_save=record["save"],
                        months=Date.parse(state["date"]).months_since(Date.parse(self.data["first"])))
            return
        raise RecoveryRequired("没有可验证的已落盘断点。首年需保留原游戏进程")

    def _reconcile_pending(self, control, generation, date):
        """Bound readback retries to one paused session and one original receipt."""
        def check_stop():
            if self.stop_file.exists() or (self.logs / "stop-play").exists():
                raise RecoveryRequired("收到停止请求，保留未核验的动作，禁止重放")

        args = self.data["session"], generation, self.data["tag"], date
        detail = "尚未观察到目标状态"
        for delay in (0, *BACKOFF):
            check_stop()
            if delay:
                self.log(f"动作未核验，{delay} 秒后只读复查 {detail}")
                while delay > 0:
                    tick = min(delay, 1)
                    time.sleep(tick)
                    delay -= tick
                    check_stop()
            try:
                item = self.sessions.reconcile_pending(*args, expected_control=control, check_stop=check_stop)
            except (BridgeError, GameError, TimeoutError) as exc:
                check_stop()
                detail = str(exc)
                continue
            if item:
                return item
            detail = "尚未观察到目标状态"
        # Do not let drive() re-enter general transport recovery or disk fallback.
        raise RecoveryRequired(f"动作多次读回仍未核验，禁止重放 {detail}")

    def resume(self, until=None, *, reload_save=False, automatic=False):
        if self.data["status"] == "finished":
            raise RecoveryRequired("本战役已到达终点。请使用 branch 从独立副本开始新分支")
        if self.data["version"] != gamedata.get().version:
            raise RecoveryRequired("战役版本与本机数据版本不符")
        if until:
            if not Date.parse(self.data["date"]) < until <= END:
                raise ValueError("截止年须晚于当前日期且不超过 1936")
            self.data["until"] = str(until)
        if self.data.get("pending_opening"):
            if automatic or reload_save or not self.tools.running():
                raise RecoveryRequired("开局尚未完成，仅能在原进程核验后重试预览")
            live, generation = self.loaded_world(self.data["tag"], self.data["first"], self.data["country"])
            if generation != self.data["generation"] or signature(live) != self.data["signature"]:
                raise RecoveryRequired("待核验的开局状态已经改变，未接管")
            if source := self.data.get("source"):
                verified_save(source["save"], self.data["version"], digest=source["sha256"],
                              date=self.data["first"], country=self.data["country"])
            self.data["recoveries"] += 1
            self.finish_opening()
            return
        control = self.sessions.control()
        memory = control.get("memory", {})
        pending = memory.get("unconfirmed")
        if not self.tools.running():
            if automatic or pending:
                if (control.get("operation") not in (None, "play")
                        or any(memory.get(k) for k in ("unconfirmed", "step_in_progress", "interrupt_in_progress"))):
                    raise RecoveryRequired("游戏进程已退出，有未核验的写操作，禁止自动读档重放")
            self.restore()
            return
        if pending and (reload_save or control.get("operation") != "play"):
            raise RecoveryRequired("有未核验的写操作，禁止重载或重放")
        if reload_save:
            if self.data.get("status") not in ("stopped", "milestone"):
                raise RecoveryRequired("仅可在本程序已暂停并存档的节点重启")
            self.restore(restart=True)
            return
        generation = self.generation() if automatic else self.read_retry(self.generation)
        if generation != self.data["generation"]:
            raise RecoveryRequired("正在运行另一场游戏，不接管也不重启")
        if not self.paused():
            if pending:
                raise RecoveryRequired("未核验动作的原局已不在暂停状态，未操作时钟")
            if self.data.get("status") not in ("playing", "blocked", "recovering"):
                raise RecoveryRequired("外部恢复了时间，当前游戏未接管")
            self.sessions.stabilize_play(self.data["session"], generation, self.data["tag"])
        state = self.world()
        if not self.paused() or state.get("tag") != self.data["tag"]:
            raise RecoveryRequired("当前局未暂停或国家变化，停止接管")
        date = Date.parse(state["date"])
        previous = Date.parse(self.data["date"])
        if date < previous or date.months_since(previous) > 1:
            raise RecoveryRequired("当前日期超出本次月度操作范围，拒绝接管")
        if self.data["status"] in ("stopped", "milestone", "finished") and signature(state) != self.data["signature"]:
            raise RecoveryRequired("暂停后局面发生外部变化，未接管")
        if pending:
            item = self._reconcile_pending(control, generation, date)
            self.log(f"{item} 已于恢复时读回确认，本月不重放")
            self.data.setdefault("reconciled", []).append(dict(date=str(date), item=item, status="applied"))
            self.data["recoveries"] += 1
        elif (control.get("operation") == "play" and control["memory"].get("step_in_progress")
              and (self.folder / "months.jsonl").is_file()):
            row = self.last_report()
            item = self.sessions.reconcile_draft(row, self.data["session"], generation, self.data["tag"], date)
            if item:
                self.log(f"{item} 草稿未发送，完整核验后进入冷却")
                self.data.setdefault("reconciled", []).append(dict(date=str(date), item=item, status="not_sent"))
                self.data["recoveries"] += 1
        self.sessions.resume_clock(self.data["session"], generation, self.data["tag"], date)
        if date.months_since(previous) == 1:
            self.recover_endpoint(previous, state)
        first = Date.parse(self.data["first"])
        self.update("playing", date=str(date), signature=signature(state), error=None, months=date.months_since(first))
        if (date.month == 1 and date.year > first.year
                and not any(c["game_date"] == f"{date.year}.1.1" for c in self.data["checkpoints"])):
            self.year_boundary(date)

    def last_report(self):
        try:
            rows = active_log_lines(self.folder / "months.jsonl", self.data)
            tail = deque((raw for raw in rows if raw.strip()), maxlen=1)
            if not tail:
                return {}
            row = json.loads(tail[0])
            if not isinstance(row, dict) or not tail[0].endswith(b"\n"):
                raise ValueError("末行不完整")
            return row
        except ValueError as exc:
            # Never substitute a previous action for a torn or retired receipt.
            raise RecoveryRequired(f"无法核验最后一条月度回执，禁止重放 {exc}") from exc

    def recover_endpoint(self, previous, state):
        """Account for an observed clock advance when only its last read was lost."""
        date = Date.parse(state["date"])
        control = self.sessions.control()
        check_checkpoint(control, self.data["session"], self.data["tag"], str(date))
        memory = control["memory"]
        decision = memory.get("last_step_date")
        if (not decision or Date.parse(decision).months_since(previous) != 0
                or Date.parse(decision) > previous or memory.get("last_observed_date") != str(date)
                or control.get("generation") != self.data["generation"]
                or self.generation() != self.data["generation"] or not self.paused()):
            raise RecoveryRequired("跨月恢复缺少匹配的决策、暂停或时钟回执")
        last = self.last_report()
        # A pause/read failure can occur *after* a complete receipt was appended.
        if last.get("end") == str(date) and (last.get("metrics") or {}).get("date") == str(date):
            if (self.data.get("metrics") or {}).get("date") != str(date):
                self.record_metrics(last)
            return
        start = previous
        if last.get("end"):
            start = Date.parse(last["end"])
            if start.months_since(previous) != 0 or start < previous:
                raise RecoveryRequired("无法将已核验的月末与原月度记录配对")
        # Only the MCP field values read at recovery are evidence. Do not
        # invent monthly observations, turn an unknown action into a success,
        # or count the previous attempt's receipts twice.
        metrics = {k: v for k, v in state.items() if k not in ("prices", "states", "interest_groups", "laws")}
        if isinstance(state.get("laws"), dict):
            metrics.update(law_keys=state["laws"], laws=len(state["laws"]))
        if metrics.get("population"):
            for key, source in (("gdp_per_capita", "gdp"), ("radical_share", "radicals")):
                if metrics.get(source) is not None:
                    metrics[key] = metrics[source] / metrics["population"]
        self.save_report(dict(start=str(start), end=str(date), seconds=0, stopped="已走满 1 个月，恢复时核验月末",
                              end_metrics=metrics, action_outcomes={}, endpoint_recovered=True,
                              log_tail=["时钟已到达下月，读回实际国情，未重放月度动作"]))

    def record_metrics(self, row):
        outcomes = Counter(self.data.get("outcomes", {}))
        for values in row["actions"].values():
            outcomes.update(values)
        self.data.update(outcomes=dict(outcomes), metrics=row["metrics"])
        self.data["readback_recoveries"] = self.data.get("readback_recoveries", 0) + sum(
            1 for r in row.get("receipts", []) if r.get("recovered"))
        for key, count in (("snapshot_retries", row.get("snapshot_retries")),
                           ("recovered_endpoints", row.get("endpoint_recovered"))):
            if count:
                self.data[key] = self.data.get(key, 0) + int(count)

    def save_report(self, report):
        metrics = report.get("end_metrics") or {}
        row = dict(start=report["start"], end=report["end"], seconds=report["seconds"],
                   stopped=report["stopped"], metrics=metrics, actions=report["action_outcomes"],
                   construction=(report.get("start_metrics") or {}).get("construction_plan"),
                   reform_preparation=(report.get("start_metrics") or {}).get("reform_preparation"),
                   trade_reform=(report.get("start_metrics") or {}).get("trade_reform"),
                   journal_review=(report.get("start_metrics") or {}).get("journal_review"),
                   journal_updates=report.get("journal_updates", []),
                   snapshot_retries=report.get("snapshot_retries", 0),
                   endpoint_recovered=bool(report.get("endpoint_recovered")),
                   receipts=report.get("action_log", []), log=report["log_tail"])
        if report.get("replay"):
            row["replay"] = report["replay"]
        if report.get("replay_error"):
            row["replay_error"] = report["replay_error"]
            self.log(f"诊断快照未保存 {row['replay_error']}")
        append_jsonl(self.folder / "months.jsonl", row)
        self.record_metrics(row)
        self.log(f"{row['start']} → {row['end']}  GDP {metrics.get('gdp')}  建造 {metrics.get('construction_used')}"
                 f"/{metrics.get('construction')}  生活 {metrics.get('sol')}  周结余 {metrics.get('balance')}"
                 f"  行政 {metrics.get('bureaucracy')}  {row['seconds']}s")

    def advance(self):
        start = Date.parse(self.data["date"])
        if identity(self.tools.health()) != self.data["generation"]:
            raise RecoveryRequired("游戏进程变化，停止下发")
        if not self.paused():
            raise RecoveryRequired("月度决策前没有暂停")
        if start.month == 12:
            self.update("playing", save_since_ns=time.time_ns())
        with self.sessions.expect(self.data["session"], self.data["generation"], self.data["tag"], start):
            with capture_decision(self.folder) as snapshot:
                report = self.tools.play(months=1, label=self.label)
            report.update(snapshot)
        self.save_report(report)
        if report["stopped"].startswith("出错"):
            if report.get("error_type") in TRANSIENT:
                raise BridgeError(report["stopped"])
            if report.get("error_type") == "ExecutionUncertain" and self.sessions.control().get("memory", {}).get("unconfirmed"):
                self.data["errors"] += 1
                self.update("recovering", error=report["stopped"])
                self.resume(automatic=True)
                return
            raise RecoveryRequired(report["stopped"])
        end = Date.parse(report["end"])
        if report["start"] != str(start) or end < start:
            raise RecoveryRequired("月度操作的起止日期与当前战役不符")
        if not self.paused():
            raise RecoveryRequired("月末暂停未核验")
        if report["stopped"] == "主动停止":
            self.stop_file.touch()
        elif end.months_since(start) != 1 or report["months"] != 1:
            raise RecoveryRequired(f"月份推进异常 {start} → {end}")
        self.update("playing", date=str(end), months=end.months_since(Date.parse(self.data["first"])))
        if start.year != end.year:
            self.year_boundary(end)

    def year_boundary(self, date):
        if identity(self.tools.health()) != self.data["generation"]:
            raise RecoveryRequired("存档前游戏进程变化")
        state = self.world(full=True)
        if state["date"] != str(date) or state["tag"] != self.data["tag"] or not self.paused():
            raise RecoveryRequired("存档前日期、国家或暂停状态发生变化")
        atomic_json(self.folder / f"year-{date.year}.json", state)
        self.archive(state)

    def drive(self):
        retries = 0
        furthest = Date.parse(self.data["date"])
        until = Date.parse(self.data["until"])
        while Date.parse(self.data["date"]) < until:
            if self.stop_file.exists() or (self.logs / "stop-play").exists():
                break
            try:
                self.advance()
                # Replaying already reached months after disk fallback must
                # not let a recurring crash reset its own retry budget.
                current = Date.parse(self.data["date"])
                if current > furthest:
                    retries = 0
                    furthest = current
            except (BridgeError, TimeoutError) as exc:
                self.data["errors"] += 1
                self.update("recovering", error=str(exc))
                self.log(f"连接中断 {exc}")
                for delay in BACKOFF:
                    if retries >= len(BACKOFF):
                        raise RecoveryRequired("连续三次恢复失败") from exc
                    retries += 1
                    time.sleep(delay)
                    try:
                        previous = self.data["recoveries"]
                        self.resume(automatic=True)
                        if self.data["recoveries"] == previous:
                            self.data["recoveries"] += 1
                        break
                    except (BridgeError, TimeoutError):
                        continue
                else:
                    raise RecoveryRequired("无法重新连接原战役") from exc
        state = self.read_retry(self.world)
        if (not self.read_retry(self.paused) or self.read_retry(self.generation) != self.data["generation"]
                or state.get("tag") != self.data["tag"] or state["date"] != self.data["date"]):
            raise RecoveryRequired("最终国家、日期或暂停状态不符")
        if self.data.get("final_save_warning") and signature(state) != self.data["signature"]:
            raise RecoveryRequired("终局两次读回的局面不一致，未确认完成")
        status = "stopped" if Date.parse(state["date"]) < until else "finished" if until == END else "milestone"
        self.update(status, signature=signature(state))
        self.log(f"{status}  已暂停在 {state['date']}，推进 {self.data['months']} 个月")

    def run(self, mode, *, tag="CHI", until=None, source="", replace=None, reload_save=False, year=None,
            strategy=None):
        gamedata.validate_installed_version()
        with self.sessions.write():
            if (self.logs / "stop-play").exists():
                raise RecoveryRequired("旧的 logs/stop-play 仍存在，请先确认原停止请求")
            revision = code_revision()
            if mode == "resume":
                self.data = load_json(self.path)
                if self.data.get("label") != self.label or not (self.data.get("session") or self.data.get("pending_opening")):
                    raise RecoveryRequired("不是可续玩的战役记录")
            previous = (self.data.get("runs") or [self.data.get("pending_opening", {})])[-1] if mode == "resume" else {}
            try:
                with campaign_strategy(self.folder, previous, strategy) as (raw, config_hash, custom):
                    if mode == "resume":
                        if self.data["status"] == "milestone" and not until:
                            until = END
                        self.stop_file.unlink(missing_ok=True)
                        self.stop_at_save.unlink(missing_ok=True)
                        self.resume(until, reload_save=reload_save)
                    else:
                        self.start(mode, tag, until or END, source, replace, year,
                                   override=(raw, config_hash) if custom else None)
                    atomic_json(self.logs / "campaign.json", {"label": self.label})
                    atomic_bytes(self.folder / f"strategy-{config_hash[:12]}.json", raw)
                    self.data.setdefault("runs", []).append(dict(start=self.data["date"], mode=mode, revision=revision,
                                                                 strategy=config_hash, strategy_override=custom,
                                                                 worker=os.getpid(), started=time.time()))
                    self.update("playing")
                    self.drive()
            except Exception as exc:
                if self.data.get("worker") == os.getpid() and self.data.get("status") in ACTIVE:
                    self.update("blocked", error=f"{type(exc).__name__}: {exc}")
                raise
