# 恢复.py —— 恢复链：失败分类 → 换策略 → 放弃条件（2026-11-28 recovery 从 0 到 1）
# 脊髓现在「一路跑到第一次失败就停」，缺这条链。本模块补上「分类→策略→放弃」的**判定层**，
# 只做判定、不做动作：重试的执行（重新定位/换锚点/再点）仍由调用方（宏.py/序列.py/弧.py）用自己的原语完成。
# 纯 stdlib（不 import numpy/cv2/PIL），可被三文件安全 import、可用假函数单测。

import json
import os
import time

RECOVERY_CONTRACT = "spine-recovery/1"

__all__ = [
    "RECOVERY_CONTRACT",
    "TARGET_MISSING", "HANDLE_STALE", "NO_EFFECT", "BLOCKED_BY_DIALOG",
    "PERMISSION_OR_STOP", "UNKNOWN", "CLASSES",
    "DANGER_WORDS", "READ_KINDS", "WRITE_KINDS",
    "classify", "action_kind", "is_danger_text", "retry_policy",
    "Tracker", "receipt", "decide", "drive",
]

# ==== 六类失败分类 ====
TARGET_MISSING = "target_missing"          # 目标/窗口/模板/类别没定位到 → 重新定位
HANDLE_STALE = "handle_stale"              # 句柄失效/窗口换了/身份变了 → refind 重解析
NO_EFFECT = "no_effect"                    # 动作发出去了但界面没反应 → 重观察/重定位
BLOCKED_BY_DIALOG = "blocked_by_dialog"    # 被弹窗/对话框/突发阻挡 → 交人处置
PERMISSION_OR_STOP = "permission_or_stop"  # 让位闸/STOP/权限/归属拒绝（没发出去）→ 等闸/停
UNKNOWN = "unknown"                        # 归类不上 → 交人看证据
ASSERTION_FAILED = "assertion_failed"      # 断言不成立（expect 失败）→ 结果不对，重试没意义，交人
CLASSES = (TARGET_MISSING, HANDLE_STALE, NO_EFFECT, BLOCKED_BY_DIALOG, PERMISSION_OR_STOP, UNKNOWN,
           ASSERTION_FAILED)

# ==== 危险动作文本（0 次自动重试，human_required=true）====
DANGER_WORDS = ("发布", "提交", "支付", "下单", "登录", "删除")

# ==== 动作类型：只读（可安全重试）vs 写（最多 1 次，不自动重试）====
READ_KINDS = {
    "wait", "stable", "verify", "wait_window", "wait_process", "snapshot", "gate",
    "find", "see", "status", "elements", "selfcheck", "window_list", "preflight", "icons",
}
WRITE_KINDS = {
    "click", "click_kind", "move", "scroll", "key", "type", "drag", "rclick", "dbl",
    "msg", "window", "launch", "close_own", "close_window", "run", "ops", "seq", "arc",
    "call", "post", "submit", "pay", "order", "login", "delete",
}

# ==== 分类关键词（顺序即优先级：谁在前谁先命中）====
_PERM_KEYS = (
    "闸门", "让位", "STOP", "stopped", "blocked", "owner_busy", "owner",
    "权限", "不抢前台", "允许操作", "归属", "她还在动", "急停", "gate", "rc=3",
)
_DIALOG_KEYS = (
    "弹窗", "对话框", "确认框", "阻挡", "blocker", "挡住", "白名单框",
    "应用确认框", "卡顿", "遮挡", "焦点被抢", "安全桌面",
)
_HANDLE_KEYS = (
    "句柄", "handle", "stale", "identity_changed", "rehandle", "refind",
    "窗口关了", "换了页面", "窗口换",
)
_TARGET_KEYS = (
    "没定位", "找不到", "没找到", "定位失败", "解析失败", "重新解析失败",
    "NO_WINDOW", "not_found", "target_missing", "rel_window_missing",
    "没有标题包含", "请写更精确的名字", "没有窗口", "窗口没定位",
    "不在跟踪", "点前校验不过",
)
_NO_EFFECT_KEYS = (
    "no_effect", "没有变化", "无变化", "effect=none", "expect_effect",
    "expect_change", "点了但没变", "没效果", "没变",
)
# wait_window/wait_process 是「等目标出现」的只读步骤，失败默认＝目标没出现
_WAIT_TARGET_KINDS = ("wait_window", "wait_process")
# 断言失败（expect 不成立）：不是没点到，是结果不对——重试没意义，直接交人看证据
_ASSERT_KEYS = ("expect 不成立", "断言不成立", "assertion_failed", "expect_failed", "state 不成立")


def classify(ev=None, **kw):
    """把一条失败证据归类成六类之一。ev 可以是 dict，也可以散列传参。
    认的字段：state / why / note / error / code / reason / kind(或 do) / effect / stopped / blocked / blocker。
    优先级：显式急停 > 权限类 > 弹窗 > 句柄失效 > 定位失败 > 无效果 > refused 兜底 > unknown。
    """
    d = {}
    if isinstance(ev, dict):
        d.update(ev)
    d.update(kw)
    state = str(d.get("state") or "").strip()
    code = str(d.get("code") or d.get("reason") or "").strip()
    kind = str(d.get("kind") or d.get("do") or "").strip()
    text = " ".join([
        str(d.get("why") or ""), str(d.get("note") or ""),
        str(d.get("error") or ""), str(d.get("blocker") or ""),
        state, code,
    ])
    if bool(d.get("stopped")) or bool(d.get("blocked")):
        return PERMISSION_OR_STOP
    if any(k in text for k in _PERM_KEYS):
        return PERMISSION_OR_STOP
    if any(k in text for k in _DIALOG_KEYS):
        return BLOCKED_BY_DIALOG
    if any(k in text for k in _ASSERT_KEYS):
        return ASSERTION_FAILED
    if code.startswith("handle_") or any(k in text for k in _HANDLE_KEYS):
        return HANDLE_STALE
    if any(k in text for k in _TARGET_KEYS):
        return TARGET_MISSING
    if state == "no_effect" or str(d.get("effect") or "") == "none" or any(k in text for k in _NO_EFFECT_KEYS):
        return NO_EFFECT
    if kind in _WAIT_TARGET_KINDS:
        return TARGET_MISSING
    # refused = 动作没发出去；前面定位/句柄类关键词都没命中 → 归为权限/急停（gate/STOP/guard）
    if state == "refused" or code in ("refused", "guard", "gate_blocked", "owner_busy", "permission_denied"):
        return PERMISSION_OR_STOP
    return UNKNOWN


def action_kind(kind):
    """动作类型：read（可安全重试）/ write（最多 1 次）。未知默认按 write（保守，不自动重试）。"""
    k = str(kind or "").strip().lower()
    if k in READ_KINDS:
        return "read"
    if k in WRITE_KINDS:
        return "write"
    return "write"


def is_danger_text(text):
    """动作文本是否含危险词（发布/提交/支付/下单/登录/删除）。子串匹配，宁可误判为人确认。"""
    t = str(text or "")
    return any(w in t for w in DANGER_WORDS)


def retry_policy(cls, kind="", text=""):
    """失败分类 + 动作类型 + 动作文本 → 重试策略。
    attempts = 总尝试次数上限（含第一次）；auto_retry = 自动重试次数。
    规则：危险词 0 次自动重试（human）；未知失败类型交人（human_required=true，不自动重试）；
    写操作最多重试 1 次（她 11-28 口径「写操作可自己重试 1 次，发布/支付/登录/删除必停」）；
    只读最多重试 2 次（重新定位→换锚点→放弃）。
    """
    is_write = action_kind(kind) == "write"
    if is_danger_text(text):
        return {"attempts": 1, "auto_retry": 0, "plan": ["human"],
                "human_required": True,
                "why": "动作文本含危险词（发布/提交/支付/下单/登录/删除），0 次自动重试，交人确认"}
    if cls == ASSERTION_FAILED:
        # 断言是判据不是动作：重试只会重复同一次失败，还把「结果不对」糊成「没点到」。
        return {"attempts": 1, "auto_retry": 0, "plan": ["give_up"],
                "human_required": True,
                "why": "断言不成立＝结果不对，重试没意义；停下交人看证据，别当没点到"}
    if cls == UNKNOWN:
        # 未知失败类型优先于写操作判定：分类不上就交人，不自动重试（不猜、不重发）。
        return {"attempts": 1, "auto_retry": 0, "plan": ["give_up"],
                "human_required": True,
                "why": "未知失败类型，不自动重试，交人看证据决定下一步"}
    if is_write:
        return {"attempts": 2, "auto_retry": 1, "plan": ["relocate", "give_up"],
                "human_required": False,
                "why": "写操作最多重试 1 次（先重新定位再发，避免照旧坐标双写）；仍失败就停、交证据"}
    # —— 只读 ——
    if cls == PERMISSION_OR_STOP:
        return {"attempts": 1, "auto_retry": 0, "plan": ["wait_gate", "give_up"],
                "human_required": False,
                "why": "让位闸/STOP 挡下，只读步骤也不硬试，等闸门或停"}
    if cls == BLOCKED_BY_DIALOG:
        return {"attempts": 1, "auto_retry": 0, "plan": ["human"],
                "human_required": True,
                "why": "被弹窗/确认框阻挡，不自动处置应用确认框，交人"}
    if cls == HANDLE_STALE:
        return {"attempts": 3, "auto_retry": 2, "plan": ["refind", "relocate", "give_up"],
                "human_required": False,
                "why": "句柄失效：先 refind 重解析，再换锚点重定位，仍失败放弃"}
    if cls == TARGET_MISSING:
        return {"attempts": 3, "auto_retry": 2, "plan": ["relocate", "change_anchor", "give_up"],
                "human_required": False,
                "why": "定位失败：重新定位→换锚点→放弃（最多 2 次重试）"}
    if cls == NO_EFFECT:
        return {"attempts": 3, "auto_retry": 2, "plan": ["reobserve", "relocate", "give_up"],
                "human_required": False,
                "why": "动作发出但没效果：重观察→重定位→放弃"}
    return {"attempts": 1, "auto_retry": 0, "plan": ["human"],
            "human_required": True,
            "why": "未知失败类型，交人看证据"}


class Tracker:
    """连续失败 + 同目标定位失败计数，决定何时放弃。
    放弃条件：连续 3 步失败，或同一目标定位失败 2 次 → 立即停。
    """

    def __init__(self, max_consecutive=3, max_same_target=2):
        self.max_consecutive = max_consecutive
        self.max_same_target = max_same_target
        self.consecutive = 0
        self.target_fails = {}   # target -> 定位失败次数
        self.total = 0
        self.gave_up = False
        self.give_up_reason = ""

    def on_success(self):
        """一步成功：连续失败清零。同目标定位失败是跨步累积的，成功后不清零（保守）。"""
        self.consecutive = 0

    def on_failure(self, cls, target=None):
        self.total += 1
        self.consecutive += 1
        if cls == TARGET_MISSING and target:
            self.target_fails[target] = self.target_fails.get(target, 0) + 1

    def should_give_up(self):
        """返回 True 表示应立即停。give_up_reason 说清为什么。"""
        if self.consecutive >= self.max_consecutive:
            self.gave_up = True
            self.give_up_reason = "连续 %d 步失败" % self.consecutive
            return True
        for t, c in self.target_fails.items():
            if c >= self.max_same_target:
                self.gave_up = True
                self.give_up_reason = "同一目标「%s」定位失败 %d 次" % (t, c)
                return True
        return False

    def snapshot(self):
        return {"consecutive": self.consecutive, "target_fails": dict(self.target_fails),
                "total": self.total, "gave_up": self.gave_up,
                "give_up_reason": self.give_up_reason}


def receipt(cls, *, ok=False, reason, next="", evidence_path="", human_required=False,
            target=None, step=None, kind=None, tracker=None, extra=None):
    """统一恢复回执。reason=为什么停/为什么失败；next=建议下一步；evidence_path=证据路径。"""
    r = {
        "recovery": RECOVERY_CONTRACT,
        "ok": bool(ok),
        "cls": cls,
        "reason": str(reason),
        "next": str(next or ""),
        "evidence_path": str(evidence_path or ""),
        "human_required": bool(human_required),
    }
    if target is not None:
        r["target"] = target
    if step is not None:
        r["step"] = step
    if kind is not None:
        r["kind"] = kind
    if tracker is not None:
        r["tracker"] = tracker.snapshot()
    if extra:
        r.update(extra)
    return r


def decide(ev, kind="", text="", target=None):
    """一步判定（无状态）：分类 + 策略，给调用方快速用。返回 {cls, policy}。"""
    cls = classify(ev)
    pol = retry_policy(cls, kind, text)
    return {"cls": cls, "policy": pol, "target": target}


def _step_text(step):
    """失败步骤的人类可读文本（用来判危险词：发布/提交/支付/下单/登录/删除）。"""
    if isinstance(step, dict):
        try:
            return json.dumps(step, ensure_ascii=False)[:400]
        except Exception:
            return str(step)[:400]
    return str(step or "")[:400]


def _step_target(step):
    """失败步骤的「目标短名」：同一目标定位失败两次就停，靠它计数。"""
    if not isinstance(step, dict):
        return None
    for k in ("click", "click_kind", "find", "name", "window", "key", "type", "gate", "run"):
        v = step.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()[:40]
        if isinstance(v, dict):
            for kk in ("name", "script", "platform"):
                if isinstance(v.get(kk), str) and v[kk].strip():
                    return v[kk].strip()[:40]
    return None


def _step_kind(step):
    """步骤的动作名：字典第一个键，或显式的 kind/do。"""
    if not isinstance(step, dict):
        return ""
    for k in ("kind", "do"):
        if isinstance(step.get(k), str) and step[k].strip():
            return step[k].strip()
    for k in step.keys():
        if k in READ_KINDS or k in WRITE_KINDS:
            return k
    return next(iter(step.keys()), "") if step else ""


def can_backtrack(steps, fabs):
    """失败步 fabs（1 基）能不能「回放到上一步」：上一步必须是只读、且不含危险词。

    为什么要回放上一步：很多失败不是这一步点错了，是上一步（等/看/确认）没把界面带到该在的地方；
    写操作不能回放（点两次＝真的点两次），所以只回放只读步。
    """
    try:
        f = int(fabs)
    except Exception:
        return False
    if f <= 1:
        return False
    prev = steps[f - 2] if 0 <= f - 2 < len(steps) else None
    k = _step_kind(prev)
    if not k or action_kind(k) != "read":
        return False
    return not is_danger_text(_step_text(prev))


def _dedupe(out):
    """回放会让同一个绝对步号出现两次；按 step 留最后一次（后跑的是新证据）。
    但「这一步曾经回放过」要留在回执上，否则证据被覆盖、看不出走过回溯。"""
    seen, keep, used = {}, [], set()
    for r in out or []:
        if isinstance(r, dict) and isinstance(r.get("step"), int):
            k = r["step"]
            old = seen.get(k) or {}
            if (old.get("recovery") or {}).get("backtrack") or old.get("backtracked"):
                used.add(k)
            if k in used:
                r["backtracked"] = True
            seen[k] = r
        else:
            keep.append(r)
    return [seen[k] for k in sorted(seen)] + keep


def drive(run_once, steps, max_rounds=8):
    """跨步恢复驱动（2026-11-28）：把「失败一次就整串停」变成「按策略重试、该停才停」。

    run_once(slice, base, tracker) -> (results, failed_abs)：
      - slice = 还没跑完的步骤（失败后从失败步重新切）
      - base  = 这些步骤在整串里的起始绝对步号（0 基）
      - failed_abs = 失败步的绝对步号（1 基）；0 表示这一段全过
    返回 (results, failed_abs, tracker)：failed_abs>0 表示停下，results 最后一条带 recovery 回执。

    为什么放在这里：序列/弧/宏各有一份循环，重试逻辑复制三遍必然漂；判定层统一，
    执行仍由调用方用自己的原语（定位/点击/等）完成，符合「本模块只做判定、不做动作」。
    """
    tr = Tracker()
    out, rest, base, tried, rounds, bt = [], list(steps), 0, {}, 0, {}
    while rest and rounds < max_rounds:
        rounds += 1
        res, frel = run_once(rest, base, tr)
        out.extend(res or [])
        if not frel:
            return _dedupe(out), 0, tr
        fabs = int(frel)
        li = fabs - base - 1
        step = rest[li] if 0 <= li < len(rest) else None
        r = (res or [{}])[-1] if isinstance(res, list) and res else {}
        cls = classify(r)
        pol = retry_policy(cls, (r or {}).get("kind") or "", _step_text(step))
        tgt = _step_target(step)
        tr.on_failure(cls, tgt)
        n = tried.get(fabs, 0)
        ev = ((r or {}).get("recovery") or {}).get("evidence_path") or ""
        give, why = tr.should_give_up(), tr.give_up_reason
        if not give and pol["human_required"]:
            give, why = True, pol["why"]
        if not give and n >= pol["auto_retry"]:
            give, why = True, "重试 %d 次仍失败（策略上限 %d）" % (n, pol["auto_retry"])
        # 回溯：失败在「等/看/确认」后面的步骤时，先回放那个只读步，再重试失败步（最多 1 次/步）
        back = (not give) and cls in (TARGET_MISSING, NO_EFFECT, HANDLE_STALE) \
            and bt.get(fabs, 0) < 1 and can_backtrack(steps, fabs)
        rec = receipt(cls, ok=False, reason=why or pol["why"] or "失败",
                      next=" → ".join(pol["plan"]), evidence_path=ev,
                      human_required=pol["human_required"], target=tgt, step=fabs,
                      kind=(r or {}).get("kind"), tracker=tr,
                      extra={"retries": n, "auto_retry": pol["auto_retry"], "policy": pol,
                             "backtrack": bool(back), "backtrack_used": bt.get(fabs, 0) > 0})
        if isinstance(r, dict):
            r["recovery"] = rec
        if give:
            return _dedupe(out), fabs, tr
        tried[fabs] = n + 1
        if back:
            bt[fabs] = bt.get(fabs, 0) + 1
            start = li - 1
            if start >= 0:
                rest = rest[start:]
                base = fabs - 2
                continue
        rest = rest[li:] if li >= 0 else rest
        base = fabs - 1
    if rest:
        r = out[-1] if out else {}
        if isinstance(r, dict):
            r["recovery"] = receipt(UNKNOWN, ok=False, reason="恢复轮次超过 %d 轮" % max_rounds,
                                    next="交人看证据", evidence_path=((r.get("recovery") or {}).get("evidence_path") or ""),
                                    human_required=True, step=base + 1, tracker=tr)
        return _dedupe(out), base + 1, tr
    return _dedupe(out), 0, tr


if __name__ == "__main__":
    # 假函数自检：六类分类 + 只读/写/危险三类策略 + 两种放弃条件，输出 JSON（供交接文档取「假函数测试输出」）。
    out = []
    # —— 六类分类（用只读动词，演示各自分类）——
    for name, ev, kind in [
        ("分类·定位失败", {"why": "没定位到 模板"}, "find"),
        ("分类·句柄失效", {"code": "handle_stale", "why": "句柄指向的窗口关了"}, "see"),
        ("分类·没效果", {"state": "no_effect", "why": "点了但没变"}, "verify"),
        ("分类·被弹窗挡", {"why": "突发阻挡（应用确认框）"}, "verify"),
        ("分类·让位闸", {"why": "闸门不过（等了 6 秒）"}, "gate"),
        ("分类·未知", {"why": "未知步骤 foo"}, "foo"),
    ]:
        cls = classify(ev)
        out.append({"case": name, "cls": cls, "kind": kind,
                    "policy": retry_policy(cls, kind, "")})
    # —— 策略三档：只读重试2次 / 写最多1次 / 危险词0次 ——
    out.append({"case": "策略·只读定位失败（重试2次）", "cls": TARGET_MISSING,
                "policy": retry_policy(TARGET_MISSING, "find", "找按钮")})
    out.append({"case": "策略·只读句柄失效（重试2次）", "cls": HANDLE_STALE,
                "policy": retry_policy(HANDLE_STALE, "wait_window", "")})
    out.append({"case": "策略·写操作（最多1次）", "cls": TARGET_MISSING,
                "policy": retry_policy(TARGET_MISSING, "click", "点按钮")})
    out.append({"case": "策略·危险词（0次+human）", "cls": TARGET_MISSING,
                "policy": retry_policy(TARGET_MISSING, "click", "提交表单")})
    # —— 放弃条件 ——
    tr = Tracker()
    tr.on_failure(TARGET_MISSING, "发布按钮")
    tr.on_failure(TARGET_MISSING, "发布按钮")
    out.append({"case": "放弃·同目标定位失败2次", "give_up": tr.should_give_up(),
                "tracker": tr.snapshot()})
    tr2 = Tracker()
    for _ in range(3):
        tr2.on_failure(NO_EFFECT, None)
    out.append({"case": "放弃·连续3步失败", "give_up": tr2.should_give_up(),
                "tracker": tr2.snapshot()})
    print(json.dumps({"contract": RECOVERY_CONTRACT, "cases": out}, ensure_ascii=False, indent=1))
