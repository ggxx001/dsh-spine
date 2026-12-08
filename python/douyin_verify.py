# douyin_verify.py —— 抖音发布前核对（只读）+ 可写标题（原生 setter，React 才认）
import sys, json, os, time
sys.path.insert(0, r"D:\嘎嘎大鱼\工具\界面反射")
from _cdp import CDP, pick_page

VERIFY = r"""(() => {
  const body = document.body.innerText;
  const cands = [...document.querySelectorAll("input,textarea")].map(e => ({
    tag: e.tagName, ph: e.placeholder || "", val: e.value || "", cls: (e.className||"").toString().slice(0,40)
  })).filter(x => x.ph || x.val);
  return {
    url: location.href,
    uploadDone: /上传成功|上传完成/.test(body),
    coverMissing: /封面缺失|横\/竖双封面缺失|建议同时设置/.test(body),
    progress: (body.match(/\d+%/g) || []).slice(0, 5),
    inputs: cands.slice(0, 12),
    publishBtn: !![...document.querySelectorAll("button,span,div")].find(e => /^(发布|立即发布)$/.test((e.innerText||"").trim()))
  };
})()"""

SET_TITLE = r"""(() => {
  const el = [...document.querySelectorAll("input,textarea")].find(e => (e.placeholder||"").includes("标题") || (e.placeholder||"").includes("作品"));
  if (!el) return "NO_INPUT";
  const proto = el.tagName === "TEXTAREA" ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value").set;
  setter.call(el, ARG);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
  return el.value;
})()"""

title = sys.argv[1] if len(sys.argv) > 1 else None
p = pick_page(9222, "creator.douyin.com") or pick_page(9222)
c = CDP(p["webSocketDebuggerUrl"])
info = c.eval(VERIFY)
print(json.dumps(info, ensure_ascii=False, indent=2))
if title:
    js = SET_TITLE.replace("ARG", json.dumps(title, ensure_ascii=False))
    print("set title ->", c.eval(js))
    time.sleep(1)
    print("recheck ->", json.dumps(c.eval("(()=>{const e=[...document.querySelectorAll('input,textarea')].find(x=>(x.placeholder||'').includes('标题'));return e?e.value:null})()"), ensure_ascii=False))
d = os.path.join(r"D:\嘎嘎大鱼\训练\ui-detect\shots\抖音", time.strftime("%Y%m%d"))
os.makedirs(d, exist_ok=True)
q = os.path.join(d, time.strftime("%H%M%S") + "-verify.png")
c.shot(q); print("shot", q)
c.close()