# 筛图.py —— 先本地筛（检测/图标），只把候选拼成一张小表给我看；整屏不给我
import sys, json, os, time, urllib.request
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
try:
    import 本地鉴权  # noqa: F401  （给访问 :8811 的请求自动加 token，服务开 SPINE_AUTH=on 时必需）
except Exception:
    pass
from PIL import Image, ImageDraw, ImageGrab
OUT = r'D:\嘎嘎大鱼\训练\ui-detect\shots\_手眼\_pick_sheet.png'
WIN = None
for _i, _a in enumerate(sys.argv):
    if _a == '--window' and _i + 1 < len(sys.argv): WIN = sys.argv[_i + 1]
    if _a == '--out' and _i + 1 < len(sys.argv): OUT = sys.argv[_i + 1]
SERVICE = 'http://127.0.0.1:8811'
def post(path, body):
    req = urllib.request.Request(SERVICE + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    return json.loads(urllib.request.urlopen(req, timeout=90).read().decode('utf-8', 'replace'))
def main():
    t0 = time.time()
    # 2026-11-21 修（剪辑线报的坏点1）：原来 --window 只用于裁剪，候选是全屏找的，
    # 在 DSH 常驻前台的机器上永远先命中 DSH。现在先算窗口 rect，再把候选过滤到该窗口内。
    wr = None
    if WIN:
        import importlib.util
        spec = importlib.util.spec_from_file_location('tt', r'D:\嘎嘎大鱼\工具\界面反射\探针.py')
        tt = importlib.util.module_from_spec(spec); spec.loader.exec_module(tt)
        wr = tt.win_rect(WIN)
        if not wr:
            print(json.dumps({'ok': False, 'why': '找不到窗口「%s」' % WIN}, ensure_ascii=False)); return 2
    def _in_window(items):
        if not wr:
            return items, 0
        wx, wy, ww, wh = wr
        keep = []
        for c in items:
            b = c.get('box') or c.get('bbox')
            if not b:
                continue
            cx, cy = int(b[0]) + int(b[2]) // 2, int(b[1]) + int(b[3]) // 2
            if wx <= cx <= wx + ww and wy <= cy <= wy + wh:
                keep.append(c)
        return keep, len(items) - len(keep)

    r = post('/locate2', {'kind': 'input_box'})
    cands = r.get('candidates') or []
    cands, dropped = _in_window(cands)
    if len(cands) < 3:
        try:
            ic = post('/icons', {'want': 12, 'conf': 0.3})
            more, d2 = _in_window(ic.get('icons') or [])
            cands += more
            dropped += d2
        except Exception:
            pass
    if wr:
        print(json.dumps({'window_filter': WIN, 'kept': len(cands), 'dropped': dropped}, ensure_ascii=False))
    cands = cands[:12]
    im = ImageGrab.grab(all_screens=True).convert('RGB')
    ox = oy = 0
    if wr:
        wx, wy, ww, wh = wr
        im = im.crop((wx, wy, wx + ww, wy + wh))
        ox, oy = wx, wy
    W, H = im.size
    cell = (240, 110); cols = 3
    rows = max(1, (len(cands) + cols - 1)//cols)
    sheet = Image.new('RGB', (cell[0]*cols, cell[1]*rows), (28,28,36))
    d = ImageDraw.Draw(sheet)
    kept = 0
    for i, c in enumerate(cands):
        b = c.get('box') or c.get('bbox')
        if not b: continue
        x,y,w,h = [int(v) for v in b[:4]]
        x=max(0,min(x-ox,W-2)); y=max(0,min(y-oy,H-2)); w=max(2,min(w,W-x)); h=max(2,min(h,H-y))
        crop = im.crop((x,y,x+w,y+h)); crop.thumbnail((cell[0]-8, cell[1]-22))
        cx, cy = (i%cols)*cell[0], (i//cols)*cell[1]
        sheet.paste(crop, (cx+4, cy+18))
        d.text((cx+4, cy+3), '#%d %dx%d' % (i+1, w, h), fill=(255,235,120))
        kept += 1
    sheet.save(OUT)
    full_kb = round(W*H*3/1024)
    print(json.dumps({'ok': True, 'candidates': kept, 'sheet': OUT, 'sheet_kb': round(os.path.getsize(OUT)/1024),
                      'full_screen_est_kb': full_kb, 'save_ratio': round(full_kb/max(1,os.path.getsize(OUT)/1024), 1),
                      # 2026-11-19（黑盒验收）：把口径写出来，别让人猜这个倍数怎么来的
                      'basis': {'full_screen_est': '窗口像素 W*H*3 字节（未压缩 RGB 估算）',
                                'sheet_kb': '磁盘上拼图 PNG 的实际大小（已压缩）'},
                      'ratio_note': '倍数是「未压缩整屏估算 / 压缩后拼图实际大小」，两者不同基准，只作数量级参考',
                      'ms': int((time.time()-t0)*1000), 'used': r.get('used')}, ensure_ascii=False))
    return 0
if __name__ == '__main__': raise SystemExit(main())