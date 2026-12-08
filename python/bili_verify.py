# bili_verify.py —— B站发布前核对（只读）：上传/标题/分区/声明/封面 + 门禁结论
import sys, json, os, time
sys.path.insert(0, r"D:\嘎嘎大鱼\工具\界面反射")
from _cdp import CDP, pick_page

VERIFY = r"""(() => {
  const b = document.body.innerText.replace(/\s+/g, " ");
  const grab = (re) => { const m = b.match(re); return m ? m[1] : null; };
  const t = document.querySelector("input[placeholder*=\"标题\"]");
  const info = {
    uploadDone: b.includes("上传完成"),
    title: t ? t.value : null,
    partition: grab(/\* 分区 ([^ *]{1,12})/),
    declaration: grab(/\* 创作声明 ([^ *]{1,24})/),
    needCover: b.includes("添加封面")
  };
  info.gate = [];
  if (!info.uploadDone) info.gate.push("上传没完成");
  if (!info.title) info.gate.push("标题空");
  if (!info.partition) info.gate.push("分区读不到");
  if (info.needCover) info.gate.push("封面没设（人工）");
  if (!info.declaration) info.gate.push("创作声明没选（人工）");
  info.publishAllowed = info.gate.length === 0;
  return info;
})()"""

p = pick_page(9222, "member.bilibili.com") or pick_page(9222)
if not p: print("没有 B站页面（先 Edge-启动.ps1 + 打开投稿页）"); raise SystemExit(2)
c = CDP(p["webSocketDebuggerUrl"])
info = c.eval(VERIFY)
print(json.dumps(info, ensure_ascii=False, indent=2))
print("门禁：" + ("可发布" if info.get("publishAllowed") else "不能发布 —— " + "；".join(info.get("gate", []))))
c.close()
raise SystemExit(0 if info.get("publishAllowed") else 1)