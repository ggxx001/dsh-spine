# 设值.py —— 用 UIA 的 ValuePattern 直接给输入控件写值（不点鼠标、不抢焦点）
# 用法: python 设值.py --window 正则 --name 控件名 --text 要写的字
# 2026-11-21 修（剪辑线报的坏点2）：写不进时必须给 why，不能只给 ok:false。
import sys, json, time, argparse
import uiautomation as ua

def diagnose(ctl, want, got):
    """读回不等于写入值时，给出可执行的原因。"""
    cls = (ctl.ClassName or '')
    ct = (ctl.ControlTypeName or '')
    if not got:
        return '写入被忽略：读回为空（控件可能只读、或被网页/自绘层接管）'
    if got == want.rstrip('\\'):
        return '只写进了前缀：控件对路径做了归一（如自动补盘符/去掉末尾反斜杠）'
    if 'Chrome' in cls or 'WebView' in cls:
        return 'Chromium/WebView 控件不支持 ValuePattern 写入（网页请走 CDP）'
    return '读回与写入不一致（类名 %s，控件类型 %s）：该控件可能忽略 ValuePattern，建议改用点击+键盘输入' % (cls[:24], ct)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--window', required=True)
    ap.add_argument('--name', required=True)
    ap.add_argument('--text', required=True)
    a = ap.parse_args()
    ua.SetGlobalSearchTimeout(1.0)
    win = ua.WindowControl(searchDepth=1, RegexName=a.window)
    if not win.Exists(1, 1):
        print(json.dumps({'ok': False, 'why': '找不到窗口（--window 按正则匹配）', 'window_pattern': a.window}, ensure_ascii=False)); return 1
    ctl = win.EditControl(Name=a.name)
    if not ctl.Exists(1, 1):
        print(json.dumps({'ok': False, 'why': '没找到该输入控件（--name 需精确匹配 Name）', 'window': win.Name}, ensure_ascii=False)); return 1
    vp = ctl.GetValuePattern()
    if vp is None:
        print(json.dumps({'ok': False, 'why': '该控件不支持 ValuePattern（Edit 之外的控件常见）',
                          'window': win.Name, 'class': (ctl.ClassName or '')[:30]}, ensure_ascii=False)); return 1
    vp.SetValue(a.text)
    time.sleep(0.4)
    back = vp.Value
    ok = (back == a.text)
    out = {'ok': ok, 'wrote': a.text, 'readback': back, 'window': win.Name}
    if not ok:
        out['why'] = diagnose(ctl, a.text, back)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if ok else 3

if __name__ == '__main__':
    raise SystemExit(main())