# 输入序列.ps1 —— 键鼠动作封装（反射层的一部分）：每个动作先过让位闸，再执行，再记日志。
# 用法（在别的脚本里）：  . "$PSScriptRoot\输入序列.ps1"   然后 Human-Click 100 200
# 自检（不动键鼠）：      pwsh -NoProfile -File 输入序列.ps1 -SelfTest
param([switch]$SelfTest)
$ErrorActionPreference = "Stop"
# 2026-11-21 修（D9）：输出统一 UTF-8——原来中文报错到上层是 mojibake + ANSI 转义，读不出原因
try {
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  $OutputEncoding = [System.Text.Encoding]::UTF8
} catch { }
Add-Type -AssemblyName System.Windows.Forms
if (-not ("InputWin" -as [type])) {
Add-Type -TypeDefinition @"
using System; using System.Runtime.InteropServices;
public class InputWin {
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, int e);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  // 2026-11-20：发键时记下前台窗口标题。SendKeys 没有窗口参数，只认"前台+焦点"，
  // 原来日志只有一行 "KEY ^L" —— 能证明"我发了"，证明不了"它到了谁那儿"，排查时白绕一圈。
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, System.Text.StringBuilder lp, int nMax);
  // 2026-11-23：移动途中判断"是不是她本人在动"——注入的 SetCursorPos 不产生输入事件，
  // 所以移动途中 lastInput 突然变新，只可能是她真动键鼠；此时立刻停手。
  [StructLayout(LayoutKind.Sequential)] public struct LII { public uint cbSize; public uint dwTime; }
  [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LII plii);
  [DllImport("kernel32.dll")] public static extern uint GetTickCount();
}
"@
}
[void][InputWin]::SetProcessDPIAware()

$script:GateDir = "D:\嘎嘎大鱼\eye-test"
$script:LogPath = "D:\嘎嘎大鱼\工具\界面反射\反射日志.txt"

function Log-I($m) {
    $line = (Get-Date -Format "MM-dd HH:mm:ss") + "  " + $m
    Write-Host $line
    try { Add-Content -Path $script:LogPath -Value $line -Encoding UTF8 } catch {}
}

# 让位闸：允许操作关了 → 不动；她 4 秒内动过 → 不动。返回理由，不抛错。
function Test-Gate {
    $perm = Join-Path $script:GateDir "perm.json"
    if (Test-Path $perm) {
        try { $j = Get-Content $perm -Raw | ConvertFrom-Json; if ($j.allow -eq $false) { return @{ ok = $false; why = "允许操作已关闭" } } } catch {}
    }
    # 2026-11-20 红队：原 user_idle.json 已停更 44 小时，闸永远是开的。
    # 现在统一问 闸门.py（GetLastInputInfo + 排除我自己注入的输入），两套执行层同一判据。
    try {
        $py = "C:\Users\28579\AppData\Local\Programs\Python\Python311\python.exe"
        $out = & $py (Join-Path $PSScriptRoot "闸门.py") check 2>&1
        $rc = $LASTEXITCODE
        if ($rc -ne 0) {
            $why = "让位闸拒绝"
            try { $j3 = ($out | Where-Object { $_ -match '^\{' } | Select-Object -Last 1) | ConvertFrom-Json; if ($j3.why) { $why = $j3.why } } catch {}
            return @{ ok = $false; why = $why }
        }
        return @{ ok = $true; why = "闸门通过（闸门.py）" }
    } catch {
        return @{ ok = $false; why = "闸门.py 调不通（fail-closed）" }
    }
}

function Assert-Gate {
    $g = Test-Gate
    if (-not $g.ok) { Log-I ("SKIP  " + $g.why); throw $g.why }
}

function Get-MovePath($x0, $y0, $x1, $y1) {
    # 2026-11-23：最小加加速度（minimum jerk）轨迹——起步慢、中间快、收尾慢，和人手一致。
    # 时长按 Fitts 律随距离增长，夹在 90–420ms（人点一下通常 250–400ms）。
    $dx = $x1 - $x0; $dy = $y1 - $y0
    $dist = [math]::Sqrt($dx * $dx + $dy * $dy)
    $dur = [int]([math]::Min(420, [math]::Max(90, 90 + 70 * [math]::Log($dist / 40 + 1, 2))))
    $n = [math]::Max(6, [int]($dur / 12))
    $pts = @()
    for ($i = 1; $i -le $n; $i++) {
        $t = $i / $n
        $s = 10 * [math]::Pow($t, 3) - 15 * [math]::Pow($t, 4) + 6 * [math]::Pow($t, 5)
        $pts += , @([int][math]::Round($x0 + $dx * $s), [int][math]::Round($y0 + $dy * $s))
    }
    $pts[$pts.Count - 1] = @($x1, $y1)   # 末点必须精确，别让曲线差一两像素
    return @{ points = $pts; ms = $dur; dist = [int]$dist }
}

function Test-StopFile {
    return (Test-Path (Join-Path $PSScriptRoot "STOP"))
}

function Get-IdleMs {
    # 距她上一次真实输入多少毫秒。注入的 SetCursorPos 不产生输入事件，所以途中变新＝她在动。
    try {
        $li = New-Object InputWin+LII
        $li.cbSize = [uint32][System.Runtime.InteropServices.Marshal]::SizeOf($li)
        if ([InputWin]::GetLastInputInfo([ref]$li)) {
            return [int]([uint32][InputWin]::GetTickCount() - [uint32]$li.dwTime)
        }
    } catch { }
    return 99999
}

function Human-Move($x, $y, $ms = 0, [bool]$noIdle = $false) {
    Assert-Gate
    $p = [System.Windows.Forms.Cursor]::Position
    $path = Get-MovePath $p.X $p.Y $x $y
    $pts = $path.points
    $i = 0
    foreach ($pt in $pts) {
        $i++
        # 每走 3 步（约 36ms）查一次：STOP 急停、她本人在动 → 立刻停手，不点不挪
        if (($i % 3) -eq 0) {
            if (Test-StopFile) { Log-I ("MOVE 中止：STOP 急停（走 " + $i + "/" + $pts.Count + "）"); throw "STOP 急停" }
            if ((Get-IdleMs) -lt 150 -and -not $noIdle) { Log-I ("MOVE 中止：她动了键鼠（走 " + $i + "/" + $pts.Count + "）"); throw "她动了键鼠，让开" }
        }
        [void][InputWin]::SetCursorPos($pt[0], $pt[1])
        Start-Sleep -Milliseconds 12
    }
    [void][InputWin]::SetCursorPos($x, $y)
    if ($env:SPINE_MOVE_TRACE -eq "1") {
        try {
            $tf = "D:\嘎嘎大鱼\训练\ui-detect\轨迹.jsonl"
            $line = @{ ts = [int][double]::Parse((Get-Date -UFormat %s)); x0 = $p.X; y0 = $p.Y; x1 = $x; y1 = $y;
                       dist = $path.dist; ms = $path.ms; steps = $pts.Count; aborted = $false;
                       at = (Get-Date -Format "yyyy-MM-ddTHH:mm:ss") } | ConvertTo-Json -Compress
            Add-Content -Path $tf -Value $line -Encoding UTF8
        } catch { }
    }
}

function Human-Click($x, $y, [string]$button = "left", [int]$count = 1) {
    Human-Move $x $y 120
    switch ($button) {
        "right" { $down = 0x0008; $up = 0x0010 }
        "middle" { $down = 0x0020; $up = 0x0040 }
        default { $down = 0x0002; $up = 0x0004 }
    }
    for ($i = 0; $i -lt [math]::Max(1, $count); $i++) {
        [InputWin]::mouse_event($down, 0, 0, 0, 0)
        Start-Sleep -Milliseconds 60
        [InputWin]::mouse_event($up, 0, 0, 0, 0)
        Start-Sleep -Milliseconds 90
    }
    Log-I ("CLICK " + $button + " x" + $count + " (" + $x + "," + $y + ")")
}

function Human-Drag($x1, $y1, $x2, $y2) {
    Human-Move $x1 $y1 150
    [InputWin]::mouse_event(0x0002, 0, 0, 0, 0)
    Start-Sleep -Milliseconds 120
    # 2026-11-29：拖拽第二段不查「她动了没」——按下那一下本身就会刷新 lastInput，
    # 原来第二段一开始就判成「她动了键鼠」直接 throw，所以 Unity 里拖牌永远拖不动。
    # STOP 急停仍然在查。
    Human-Move $x2 $y2 300 $true
    Start-Sleep -Milliseconds 120
    [InputWin]::mouse_event(0x0004, 0, 0, 0, 0)
    Log-I ("DRAG (" + $x1 + "," + $y1 + ") -> (" + $x2 + "," + $y2 + ")")
}

function Human-Scroll([string]$dir = "down", [int]$amount = 3) {
    Assert-Gate
    $d = switch ($dir) { "up" { 120 } default { -120 } }
    $du = if ($d -lt 0) { [uint32](4294967296 + $d) } else { [uint32]$d }   # dy 是 UInt32，负数转补码
    for ($i = 0; $i -lt $amount; $i++) { [InputWin]::mouse_event(0x0800, 0, 0, $du, 0); Start-Sleep -Milliseconds 80 }
    Log-I ("SCROLL " + $dir + " x" + $amount)
}

# 键：SendKeys 记法（^=Ctrl %=Alt +=Shift）
# 2026-11-20 修 bug：SendKeys 里回车必须写 {ENTER}，写 ENTER 会被当成六个字母打进去
#（剪辑师实测 spine key keys=ENTER → 正文真的多出 "ENTER" 六个字母；工具说明里"如 ENTER"也是错的）
function Normalize-Keys([string]$k) {
    if (-not $k) { return $k }
    $t = $k.Trim()
    # 已带花括号的，原样
    if ($t.Contains('{') -or $t.Contains('}')) { return $t }
    # 单个修饰前缀（^ % + ~）的，原样
    if ($t.StartsWith('^') -or $t.StartsWith('%') -or $t.StartsWith('+') -or $t.StartsWith('~')) { return $t }
    # 组合键：ctrl+shift+s / alt+f4（用 char 拼接，避免正则反斜杠）
    if ($t.Contains('+')) {
        $parts = $t.Split([char]43)
        $prefix = ''
        $last = $parts[$parts.Count - 1]
        for ($i = 0; $i -lt $parts.Count - 1; $i++) {
            switch ($parts[$i].ToLower()) {
                'ctrl'  { $prefix = $prefix + '^' }
                'alt'   { $prefix = $prefix + '%' }
                'shift' { $prefix = $prefix + '+' }
                'win'   { $prefix = $prefix + '^%' }
                default { }
            }
        }
        if ($last.Length -eq 1) { return $prefix + $last }
        return $prefix + '{' + $last.ToUpper() + '}'
    }
    if ($t.Length -eq 1) { return $t }
    if ($t -match '^[A-Za-z0-9]+$') { return '{' + $t.ToUpper() + '}' }
    return $t
}
function Get-FgTitle {
    # 前台窗口标题：发键前/后各记一次，才知道键进了谁
    try {
        $h = [InputWin]::GetForegroundWindow()
        $sb = New-Object System.Text.StringBuilder 260
        [void][InputWin]::GetWindowText($h, $sb, 260)
        $t = $sb.ToString()
        if (-not $t) { return "(无标题 hwnd=" + $h + ")" }
        return $t
    } catch { return "?" }
}

function Human-Key([string]$keys) {
    Assert-Gate
    $norm = Normalize-Keys $keys
    if ($norm -ne $keys) { Log-I ("KEY 规范化: '" + $keys + "' -> '" + $norm + "'") }
    # 2026-11-20：SendKeys 把键打进"当前前台窗口的焦点控件"，没有窗口参数。
    # 前台不是你以为的那个窗口时，日志照样写 KEY ^L，地址栏当然不会进输入态。
    # 现在把前台标题写进日志；要指定窗口/要落焦点，走 脊髓统.py key（它会先验前台再发）。
    $fg = Get-FgTitle
    [System.Windows.Forms.SendKeys]::SendWait($norm)
    Log-I ("KEY " + $norm + "  前台=" + $fg)
}

# 打字：走剪贴板粘贴（中文/特殊字符都安全），不逐键模拟
function Human-Type([string]$text) {
    Assert-Gate
    # 2026-11-21 修（D5）：原来只 Set-Clipboard，整份文件没有一次 Get-Clipboard——
    # 她的剪贴板会被无提示覆盖（可能是密码/链接/文稿）。改成「存 → 贴 → 尽力恢复 + 回执声明」。
    $saved = $null
    $savedOk = $false
    try { $saved = Get-Clipboard -Raw -ErrorAction Stop; $savedOk = $true } catch { }
    Set-Clipboard -Value $text
    Start-Sleep -Milliseconds 120
    [System.Windows.Forms.SendKeys]::SendWait("^v")
    Start-Sleep -Milliseconds 250
    $restored = $false
    try {
        if ($savedOk -and $null -ne $saved) { Set-Clipboard -Value $saved; $restored = $true }
        elseif ($savedOk) { Set-Clipboard -Value ''; $restored = $true }
    } catch { }
    Log-I ("TYPE " + $text.Length + " chars (clipboard); clipboard_saved=" + $savedOk + " restored=" + $restored)
}

if ($SelfTest) {
    $g = Test-Gate
    Log-I ("SELFTEST 闸门=" + $(if ($g.ok) { "通过" } else { $g.why }))
    Log-I "SELFTEST 函数：Human-Move / Human-Click / Human-Drag / Human-Scroll / Human-Key / Human-Type"
    Log-I "SELFTEST 本模式不移动键鼠"
    exit 0
}