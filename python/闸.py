# -*- coding: utf-8 -*-
"""闸.py —— 脊髓的抑制机制（对应 Kimi 建议 + 神经学「抑制性中间神经元」）
   规则：
   - 同路径 + 同观察签名 失败 2 次 → 该路径进本次任务黑名单
   - 连续 3 次观察零变化 → 立即停（在反复点一个没反应的东西）
   - 全任务总尝试 ≤ 5
   - 退避 1s → 2s → 4s（带 ±20% 抖动）
   用法（被 点到位.py import）:
       g = 闸.Guard(task_id="ddd", max_total=5)
       g.should_stop(path, obs) -> (bool, reason)
       g.note_fail(path, obs)
       g.note_ok()
"""
import json, os, time, random, hashlib

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "闸状态.json")


import re as _re

_TS_PAT = [
    _re.compile(r"\b\d{1,2}:\d{2}(:\d{2})?\b"),      # 12:34 / 12:34:56
    _re.compile(r"\b1[0-9]{9}\b"),                       # 秒级时间戳
    _re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),             # 日期
    _re.compile(r"\b\d+(\.\d+)?\s*(s|秒|ms|毫秒)\b"),  # 用时
]


def norm_title(t, keep_digits=False):
    """把标题里会变的部分抹掉（时间/日期/用时/长数字），保留可辨识的文字。
       2026-11-20 Kimi 建议：标题天然最易变，不能拿它当签名主键，但要保留信息量。"""
    s = str(t or "")
    for p in _TS_PAT:
        s = p.sub("<TS>", s)
    if not keep_digits:
        s = _re.sub(r"\d{2,}", "<N>", s)
    return s.strip()


def sig(*parts):
    return hashlib.md5(("|".join(str(p) for p in parts)).encode("utf-8", "replace")).hexdigest()[:10]


class Guard:
    def __init__(self, task_id="default", max_total=5, same_path_limit=2, zero_change_limit=3, backoff=(1, 2, 4)):
        self.task_id = task_id
        self.max_total = max_total
        self.same_path_limit = same_path_limit
        self.zero_change_limit = zero_change_limit
        self.backoff = list(backoff)
        self.attempts = 0
        self.fail = {}          # path -> {obs_sig: count}
        self.blacklist = {}     # path -> reason
        self.zero_streak = 0
        self.log = []

    # ---------- 判断 ----------
    def should_stop(self, path):
        if path in self.blacklist:
            return True, "路径已拉黑：" + self.blacklist[path]
        if self.attempts >= self.max_total:
            return True, "总尝试已达上限 %d" % self.max_total
        if self.zero_streak >= self.zero_change_limit:
            return True, "连续 %d 次观察零变化，判定无响应" % self.zero_streak
        return False, ""

    # ---------- 记账 ----------
    def observe(self, before_sig, after_sig):
        """返回本次观察是否零变化"""
        same = (before_sig == after_sig)
        if same:
            self.zero_streak += 1
        else:
            self.zero_streak = 0
        return same

    def note_fail(self, path, obs_sig):
        self.attempts += 1
        d = self.fail.setdefault(path, {})
        d[obs_sig] = d.get(obs_sig, 0) + 1
        if d[obs_sig] >= self.same_path_limit:
            self.blacklist[path] = "同签名失败 %d 次（%s）" % (d[obs_sig], obs_sig)
        self.log.append({"t": round(time.time(), 2), "ev": "fail", "path": path, "obs": obs_sig,
                         "cnt": d[obs_sig], "attempts": self.attempts})
        return d[obs_sig]

    def note_ok(self):
        self.attempts += 1
        self.zero_streak = 0
        self.log.append({"t": round(time.time(), 2), "ev": "ok", "attempts": self.attempts})

    def backoff_sleep(self):
        n = min(self.attempts, len(self.backoff) - 1)
        base = self.backoff[n]
        time.sleep(base * random.uniform(0.8, 1.2))

    def dump(self):
        return {"task": self.task_id, "attempts": self.attempts, "zero_streak": self.zero_streak,
                "blacklist": self.blacklist, "fail": self.fail, "log": self.log}
