# Workbench 控制台 / Workbench Console — 启动 / 停止 Workbench 本地服务并修改常用设置。
# Start / stop the local Workbench server and change its common settings.
#
# No switches: open the window.
#   -Status                     print "running <pid>" or "stopped"
#   -Start / -Stop              start or stop the server in the background
#   -Apply "1,3,3"              save settings: desktop discovery (0/1), max parallel jobs, timeout hours
#   -Shortcut                   create a Desktop shortcut that opens this panel
#   -Lang zh|en                 force the window language (default: the system UI language)
param([switch]$Status, [switch]$Start, [switch]$Stop, [string]$Apply, [switch]$Shortcut, [string]$Lang)

$Root = $PSScriptRoot
if (-not $Root) { $Root = Split-Path -Parent $MyInvocation.MyCommand.Path }
$DataDir = $env:WORKBENCH_DATA
if (-not $DataDir) { $DataDir = Join-Path $env:LOCALAPPDATA 'Workbench' }
$DataDir = [System.IO.Path]::GetFullPath($DataDir)
$ConfigFile = Join-Path $DataDir 'config.json'
$PassFile   = Join-Path $DataDir 'passcode.txt'
$LogOut  = Join-Path $env:TEMP 'workbench-run.out'
$LogErr  = Join-Path $env:TEMP 'workbench-run.err'
$Port    = 18473
$Url     = "http://127.0.0.1:$Port"

$env:WORKBENCH_DATA = $DataDir

if ($Lang -ne 'zh' -and $Lang -ne 'en') {
    $ui = [System.Globalization.CultureInfo]::CurrentUICulture.Name
    if ($ui -notlike 'zh*') { $ui = [System.Globalization.CultureInfo]::CurrentCulture.Name }
    if ($ui -like 'zh*') { $Lang = 'zh' } else { $Lang = 'en' }
}
if ($Lang -eq 'zh') {
    $T = @{
        title = 'Workbench 控制台'
        status_checking = '● 检查中...'
        status_running = '● 运行中（PID {0}）'
        status_stopped = '● 未运行'
        status_foreign = '● 端口 {0} 被其他程序占用'
        status_starting = '● 正在启动...'
        status_stopping = '● 正在停止...'
        status_restarting = '● 正在重启...'
        data_folder = '数据目录'
        btn_start = '启动'
        btn_stop = '停止'
        btn_open = '打开界面'
        sec_settings = '设置'
        chk_desktop = '桌面发现（读取本机已有的 Claude / Codex / Kimi 会话）'
        lbl_max = '最大并行任务数'
        hint_max = '同时运行的任务上限（1–8，默认 3）'
        lbl_timeout = '单任务超时（小时）'
        hint_timeout = '最长运行时间（0.5–24，默认 3）'
        btn_save = '保存设置'
        sec_info = '当前配置（只读）'
        lbl_root = '项目根目录'
        lbl_port = '监听端口'
        lbl_port_hint = '（改端口需用 setup 命令，原生双控会失效）'
        lbl_passfile = '口令文件'
        sec_pass = '登录口令'
        btn_show = '显示'
        btn_hide = '隐藏'
        btn_copy = '复制'
        btn_reset = '重置口令'
        pass_hint = '重置后所有已登录设备（含手机）都会退出，需要用新口令重新登录。'
        footer = '关闭本窗口不会停止服务；「保存设置」会重启服务，运行中的任务不受影响。'
        feedback_saved = '设置已保存，服务已重启。'
        feedback_saved_stopped = '设置已保存（服务未运行，下次启动生效）。'
        feedback_copied = '口令已复制到剪贴板。'
        feedback_reset = '新口令已生成，旧登录已全部失效。'
        msg_start_timeout = "启动超时：16 秒内未监听 {0}。`n请查看日志：{1}"
        msg_stop_timeout = '未能在 5 秒内停止服务，请稍后重试。'
        msg_stop_confirm = "停止 Workbench 服务？`n界面会暂时无法访问；正在运行的任务会继续在后台运行，重新启动后仍可查看。"
        msg_save_confirm = '保存设置需要重启服务才能生效，界面会短暂断开；正在运行的任务不受影响。继续吗？'
        msg_restart_failed = '设置已保存，但服务重启失败，请点「启动」重试。'
        msg_reset_confirm = "重置口令后，所有已登录的设备（包括手机）都会退出登录，需要用新口令重新登录。`n确定继续吗？"
        msg_reset_failed = '口令重置失败（退出码 {0}）。'
        msg_read_pass_failed = '读取口令失败：{0}'
        msg_copy_failed = '复制失败：{0}'
        err_no_uv = '找不到 uv.exe，请先按 README 安装 uv。'
        err_no_config = '找不到配置文件：{0}。请先按 docs/setup.md 运行 setup。'
        err_port_busy = '端口 {0} 被其他程序占用，不是本目录的 Workbench。'
        msg_shortcut_created = '已创建快捷方式：{0}'
        not_configured = '（未配置）'
        apply_format = '格式：-Apply "桌面发现(0/1),最大并行数,超时小时"'
        apply_max_range = '最大并行任务数需在 1–8 之间。'
        apply_timeout_range = '单任务超时需在 0.5–24 小时之间。'
    }
} else {
    $T = @{
        title = 'Workbench Console'
        status_checking = '● Checking...'
        status_running = '● Running (PID {0})'
        status_stopped = '● Not running'
        status_foreign = '● Port {0} is in use by another program'
        status_starting = '● Starting...'
        status_stopping = '● Stopping...'
        status_restarting = '● Restarting...'
        data_folder = 'data folder'
        btn_start = 'Start'
        btn_stop = 'Stop'
        btn_open = 'Open'
        sec_settings = 'Settings'
        chk_desktop = 'Desktop discovery (find open Claude / Codex / Kimi sessions on this PC)'
        lbl_max = 'Max parallel jobs'
        hint_max = 'Jobs running at once (1–8, default 3)'
        lbl_timeout = 'Job timeout (hours)'
        hint_timeout = 'Longest a turn may run (0.5–24, default 3)'
        btn_save = 'Save settings'
        sec_info = 'Current configuration (read-only)'
        lbl_root = 'Project root'
        lbl_port = 'Port'
        lbl_port_hint = '(change with setup; the native terminal needs 18473)'
        lbl_passfile = 'Passcode file'
        sec_pass = 'Passcode'
        btn_show = 'Show'
        btn_hide = 'Hide'
        btn_copy = 'Copy'
        btn_reset = 'Reset'
        pass_hint = 'Resetting signs out every device, phones included; sign in again with the new passcode.'
        footer = 'Closing this window leaves the server running. Saving settings restarts it; running jobs continue.'
        feedback_saved = 'Settings saved and the server restarted.'
        feedback_saved_stopped = 'Settings saved. They apply the next time the server starts.'
        feedback_copied = 'Passcode copied to clipboard.'
        feedback_reset = 'New passcode generated; earlier sign-ins no longer work.'
        msg_start_timeout = "Start timed out: nothing is listening on {0} after 16 seconds.`nSee the log: {1}"
        msg_stop_timeout = 'The server did not stop within 5 seconds. Try again.'
        msg_stop_confirm = "Stop the Workbench server?`nThe page becomes unavailable; running jobs keep running and can be followed again after you start it."
        msg_save_confirm = 'Saving restarts the server to apply the change; the page briefly disconnects and running jobs are unaffected. Continue?'
        msg_restart_failed = 'Settings saved, but the server did not restart. Choose Start to try again.'
        msg_reset_confirm = "Resetting the passcode signs out every device, phones included; you will need the new passcode to sign in again.`nContinue?"
        msg_reset_failed = 'Resetting the passcode failed (exit code {0}).'
        msg_read_pass_failed = 'Could not read the passcode: {0}'
        msg_copy_failed = 'Could not copy: {0}'
        err_no_uv = 'uv.exe was not found. Install uv as the README describes.'
        err_no_config = 'No config found: {0}. Run setup as docs/setup.md describes first.'
        err_port_busy = 'Port {0} is in use by another program, not this Workbench folder.'
        msg_shortcut_created = 'Shortcut created: {0}'
        not_configured = '(not configured)'
        apply_format = 'Format: -Apply "desktop(0/1),max parallel,timeout hours"'
        apply_max_range = 'Max parallel jobs must be between 1 and 8.'
        apply_timeout_range = 'Job timeout must be between 0.5 and 24 hours.'
    }
}

function Get-UvPath {
    $c = Get-Command uv.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c -and $c.Source) { return $c.Source }
    foreach ($p in @((Join-Path $env:USERPROFILE '.local\bin\uv.exe'), (Join-Path $env:LOCALAPPDATA 'Programs\uv\uv.exe'))) {
        if ($p -and (Test-Path -LiteralPath $p)) { return $p }
    }
    return $null
}

$Uv = Get-UvPath

function Get-ListenerPid {
    $out = & netstat.exe -ano -p TCP 2>$null
    foreach ($line in $out) {
        if ($line -match '^\s*TCP\s+127\.0\.0\.1:' + $Port + '\s+\S+\s+LISTENING\s+(\d+)\s*$') {
            return [int]$Matches[1]
        }
    }
    return $null
}

function Get-ProcessChain([int]$ProcessId) {
    $chain = @()
    $cur = $ProcessId
    for ($i = 0; $i -lt 8 -and $cur; $i++) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$cur" -ErrorAction SilentlyContinue
        if (-not $p) { break }
        $chain += $p
        $cur = [int]$p.ParentProcessId
    }
    return $chain
}

function Test-InRoot([string]$ExePath) {
    if (-not $ExePath) { return $false }
    try {
        $root = [System.IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
        return ([System.IO.Path]::GetFullPath($ExePath)).StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)
    } catch { return $false }
}

# A listener on the port only counts when its process chain contains a Workbench server started from this folder.
$script:portVerdict = @{ Pid = $null; State = '' }
function Get-WorkbenchState {
    $lp = Get-ListenerPid
    if (-not $lp) {
        $script:portVerdict = @{ Pid = $null; State = '' }
        return @{ State = 'stopped' }
    }
    if ($script:portVerdict.Pid -eq $lp) { return $script:portVerdict }
    $ours = Get-ProcessChain $lp | Where-Object {
        $_.ExecutablePath -and (Test-InRoot $_.ExecutablePath) -and ($_.CommandLine -match '-m\s+workbench\s+run')
    } | Select-Object -First 1
    if ($ours) { $script:portVerdict = @{ State = 'running'; Pid = $lp } }
    else { $script:portVerdict = @{ State = 'foreign'; Pid = $lp } }
    return $script:portVerdict
}

function Start-Workbench {
    $state = Get-WorkbenchState
    if ($state.State -eq 'running') { return $true }
    if ($state.State -eq 'foreign') { throw ($T.err_port_busy -f $Port) }
    if (-not $Uv) { throw $T.err_no_uv }
    if (-not (Test-Path -LiteralPath $ConfigFile)) { throw ($T.err_no_config -f $ConfigFile) }
    Start-Process -FilePath $Uv -ArgumentList @('run', '--locked', 'python', '-m', 'workbench', 'run') `
        -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $LogOut -RedirectStandardError $LogErr | Out-Null
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 400
        if (Get-ListenerPid) { return $true }
    }
    return $false
}

function Stop-Workbench {
    $state = Get-WorkbenchState
    if ($state.State -eq 'stopped') { return $true }
    if ($state.State -ne 'running') { throw ($T.err_port_busy -f $Port) }
    # End only the server process itself: running jobs and native terminal windows are
    # separate processes and survive a service restart (see the note at the top of workbench/jobs.py).
    & taskkill.exe /PID $state.Pid /F 2>$null | Out-Null
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 200
        if (-not (Get-ListenerPid)) { return $true }
    }
    return (-not (Get-ListenerPid))
}

function Read-Config {
    try { return (Get-Content -LiteralPath $ConfigFile -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json) } catch { return $null }
}

function Save-ConfigSettings([bool]$desktop, [int]$maxParallel, [double]$timeoutSeconds) {
    $cfg = Read-Config
    if (-not $cfg) { throw ($T.err_no_config -f $ConfigFile) }
    $cfg | Add-Member -NotePropertyName scan_desktop -NotePropertyValue $desktop -Force
    $cfg | Add-Member -NotePropertyName max_parallel -NotePropertyValue $maxParallel -Force
    $cfg | Add-Member -NotePropertyName job_timeout -NotePropertyValue $timeoutSeconds -Force
    $json = $cfg | ConvertTo-Json -Depth 6
    # Write a temporary file first and replace the original, like write_private() in workbench/config.py.
    $tmp = Join-Path (Split-Path -Parent $ConfigFile) ('.config-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
        foreach ($delay in @(10, 30, 80, 200, 400, 0)) {
            try {
                [System.IO.File]::Replace($tmp, $ConfigFile, [System.Management.Automation.Language.NullString]::Value)
                $tmp = $null
                break
            } catch {
                if ($delay -eq 0) { throw }
                Start-Sleep -Milliseconds $delay
            }
        }
    } finally {
        if ($tmp -and (Test-Path -LiteralPath $tmp)) { Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue }
    }
}

$config = Read-Config
if ($config -and $config.PSObject.Properties['port'] -and $config.port) {
    $Port = [int]$config.port
    $Url = "http://127.0.0.1:$Port"
}
$cfgDesktop = $false
$cfgMax = 3
$cfgTimeoutH = 3.0
$rootShown = $T.not_configured
if ($config) {
    if ($config.PSObject.Properties['scan_desktop']) { $cfgDesktop = [bool]$config.scan_desktop }
    if ($config.PSObject.Properties['max_parallel'] -and $config.max_parallel) { $cfgMax = [int]$config.max_parallel }
    if ($config.PSObject.Properties['job_timeout'] -and $config.job_timeout) { $cfgTimeoutH = [double]$config.job_timeout / 3600 }
    if ($config.PSObject.Properties['root'] -and $config.root) { $rootShown = [string]$config.root }
}
if ($cfgMax -lt 1) { $cfgMax = 1 }
if ($cfgMax -gt 8) { $cfgMax = 8 }
if ($cfgTimeoutH -lt 0.5) { $cfgTimeoutH = 0.5 }
if ($cfgTimeoutH -gt 24) { $cfgTimeoutH = 24 }
$cfgTimeoutH = [math]::Round($cfgTimeoutH, 1)

if ($Status) {
    $state = Get-WorkbenchState
    if ($state.State -eq 'running') { Write-Output "running $($state.Pid)" }
    elseif ($state.State -eq 'foreign') { Write-Output "port-in-use $($state.Pid)" }
    else { Write-Output 'stopped' }
    exit 0
}
if ($Stop) {
    try {
        if (Stop-Workbench) { Write-Output 'stopped'; exit 0 } else { Write-Output 'stop failed'; exit 1 }
    } catch {
        Write-Output $_.Exception.Message
        exit 1
    }
}
if ($Start) {
    try {
        if (Start-Workbench) { Write-Output 'started'; exit 0 } else { Write-Output 'start failed'; exit 1 }
    } catch {
        Write-Output $_.Exception.Message
        exit 1
    }
}
if ($Apply) {
    try {
        $parts = $Apply.Split(',')
        if ($parts.Count -ne 3) { throw $T.apply_format }
        $d = $parts[0].Trim() -eq '1'
        $m = [int]$parts[1].Trim()
        $h = [double]$parts[2].Trim()
        if ($m -lt 1 -or $m -gt 8) { throw $T.apply_max_range }
        if ($h -lt 0.5 -or $h -gt 24) { throw $T.apply_timeout_range }
        Save-ConfigSettings $d $m ($h * 3600)
        Write-Output 'saved'
        exit 0
    } catch {
        Write-Output $_.Exception.Message
        exit 1
    }
}
if ($Shortcut) {
    try {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $name = if ($Lang -eq 'zh') { 'Workbench 控制台.lnk' } else { 'Workbench Console.lnk' }
        $lnk = Join-Path $desktop $name
        $vbs = Join-Path $Root 'workbench-control.vbs'
        $ws = New-Object -ComObject WScript.Shell
        $sc = $ws.CreateShortcut($lnk)
        $sc.TargetPath = Join-Path $env:WINDIR 'System32\wscript.exe'
        $sc.Arguments = '"' + $vbs + '"'
        $sc.WorkingDirectory = $Root
        $sc.Description = $T.title
        $sc.Save()
        Write-Output ($T.msg_shortcut_created -f $lnk)
        exit 0
    } catch {
        Write-Output $_.Exception.Message
        exit 1
    }
}

# ---------------- GUI ----------------
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Windows.Forms;

public static class WbTheme {
    public static readonly Color Canvas = Color.FromArgb(245, 245, 247);
    public static readonly Color Surface = Color.White;
    public static readonly Color Border = Color.FromArgb(210, 210, 215);
    public static readonly Color Text = Color.FromArgb(29, 29, 31);
    public static readonly Color TextSecondary = Color.FromArgb(110, 110, 115);
    public static readonly Color Accent = Color.FromArgb(0, 113, 236);
    public static readonly Color AccentHover = Color.FromArgb(0, 96, 204);
    public static readonly Color AccentPressed = Color.FromArgb(0, 84, 179);
    public static readonly Color Fill = Color.FromArgb(233, 233, 238);
    public static readonly Color FillHover = Color.FromArgb(223, 223, 230);
    public static readonly Color FillPressed = Color.FromArgb(212, 212, 220);
    public static readonly Color DisabledFill = Color.FromArgb(237, 237, 240);
    public static readonly Color DisabledText = Color.FromArgb(154, 154, 161);
    public static readonly Color Success = Color.FromArgb(29, 122, 45);
    public static readonly Color Danger = Color.FromArgb(222, 51, 42);
    public static readonly Color DangerHover = Color.FromArgb(250, 234, 232);
    public static readonly Color DangerPressed = Color.FromArgb(245, 222, 219);
    public static GraphicsPath Round(Rectangle r, int radius) {
        var p = new GraphicsPath();
        int d = radius * 2;
        if (d > r.Width) d = r.Width;
        if (d > r.Height) d = r.Height;
        if (d <= 0) { p.AddRectangle(r); return p; }
        p.AddArc(r.X, r.Y, d, d, 180, 90);
        p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        p.CloseFigure();
        return p;
    }
}

public class WbCard : Panel {
    public WbCard() {
        BackColor = WbTheme.Surface;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
    }
    protected override void OnHandleCreated(EventArgs e) { base.OnHandleCreated(e); RefreshRegion(); }
    protected override void OnResize(EventArgs e) { base.OnResize(e); RefreshRegion(); }
    void RefreshRegion() {
        if (Width <= 0 || Height <= 0) return;
        using (var p = WbTheme.Round(new Rectangle(0, 0, Width, Height), 12)) {
            if (Region != null) Region.Dispose();
            Region = new Region(p);
        }
    }
    protected override void OnPaint(PaintEventArgs e) {
        e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
        using (var path = WbTheme.Round(new Rectangle(0, 0, Width - 1, Height - 1), 12))
        using (var b = new SolidBrush(BackColor)) e.Graphics.FillPath(b, path);
        using (var path = WbTheme.Round(new Rectangle(0, 0, Width - 1, Height - 1), 12))
        using (var pen = new Pen(WbTheme.Border, 1f)) e.Graphics.DrawPath(pen, path);
    }
}

public class WbButton : Button {
    public Color Fill, FillHover, FillPressed, TextColor, DisabledFill, DisabledText, FocusRing;
    bool hover, down;
    public WbButton() {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        UseVisualStyleBackColor = false;
        Fill = WbTheme.Fill; FillHover = WbTheme.FillHover; FillPressed = WbTheme.FillPressed;
        TextColor = WbTheme.Text; DisabledFill = WbTheme.DisabledFill; DisabledText = WbTheme.DisabledText;
        FocusRing = WbTheme.Accent;
        Cursor = Cursors.Hand;
    }
    protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
    protected override void OnMouseLeave(EventArgs e) { hover = false; down = false; Invalidate(); base.OnMouseLeave(e); }
    protected override void OnMouseDown(MouseEventArgs e) { down = true; Invalidate(); base.OnMouseDown(e); }
    protected override void OnMouseUp(MouseEventArgs e) { down = false; Invalidate(); base.OnMouseUp(e); }
    protected override void OnEnabledChanged(EventArgs e) { Invalidate(); base.OnEnabledChanged(e); }
    protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
    protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
    protected override void OnPaint(PaintEventArgs e) {
        var g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        Color fill = !Enabled ? DisabledFill : (down ? FillPressed : (hover ? FillHover : Fill));
        Color text = !Enabled ? DisabledText : TextColor;
        using (var path = WbTheme.Round(new Rectangle(0, 0, Width - 1, Height - 1), 8))
        using (var b = new SolidBrush(fill)) g.FillPath(b, path);
        TextRenderer.DrawText(g, Text, Font, new Rectangle(0, 0, Width, Height), text,
            TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
        if (Focused && ShowFocusCues) {
            using (var path = WbTheme.Round(new Rectangle(3, 3, Width - 7, Height - 7), 6))
            using (var pen = new Pen(FocusRing, 2f)) g.DrawPath(pen, path);
        }
    }
}
'@ -ReferencedAssemblies @('System.Windows.Forms', 'System.Drawing')

[System.Windows.Forms.Application]::EnableVisualStyles()

$script:fBody = New-Object System.Drawing.Font('Microsoft YaHei UI', 10)
$script:fSection = New-Object System.Drawing.Font('Microsoft YaHei UI', 10.5, [System.Drawing.FontStyle]::Bold)
$script:fHeadline = New-Object System.Drawing.Font('Microsoft YaHei UI', 15, [System.Drawing.FontStyle]::Bold)

function New-Label2 {
    param([string]$Text, [System.Drawing.Font]$Font, [System.Drawing.Color]$Color, [int]$X, [int]$Y, $Parent)
    $l = New-Object System.Windows.Forms.Label
    $l.AutoSize = $true
    $l.Text = $Text
    $l.Font = $Font
    $l.ForeColor = $Color
    $l.BackColor = $Parent.BackColor
    $l.Location = New-Object System.Drawing.Point($X, $Y)
    $Parent.Controls.Add($l)
    return $l
}

function New-Button2 {
    param([string]$Text, [int]$X, [int]$Y, [int]$W, [int]$H, $Parent, [string]$Kind = 'secondary')
    $b = New-Object WbButton
    $b.Text = $Text
    $b.Font = $script:fBody
    $b.Location = New-Object System.Drawing.Point($X, $Y)
    $b.Size = New-Object System.Drawing.Size($W, $H)
    if ($Kind -eq 'primary') {
        $b.Fill = [WbTheme]::Accent
        $b.FillHover = [WbTheme]::AccentHover
        $b.FillPressed = [WbTheme]::AccentPressed
        $b.TextColor = [System.Drawing.Color]::White
        $b.FocusRing = [System.Drawing.Color]::White
    } elseif ($Kind -eq 'danger') {
        $b.Fill = [WbTheme]::Surface
        $b.FillHover = [WbTheme]::DangerHover
        $b.FillPressed = [WbTheme]::DangerPressed
        $b.TextColor = [WbTheme]::Danger
    }
    $Parent.Controls.Add($b)
    return $b
}

$script:form = New-Object System.Windows.Forms.Form
$script:form.Text = $T.title
$script:form.ClientSize = New-Object System.Drawing.Size(680, 634)
$script:form.BackColor = [WbTheme]::Canvas
$script:form.ForeColor = [WbTheme]::Text
$script:form.Font = $script:fBody
$script:form.StartPosition = 'CenterScreen'
$script:form.FormBorderStyle = 'FixedSingle'
$script:form.MaximizeBox = $false

# --- status and actions ---
$script:card1 = New-Object WbCard
$script:card1.Location = New-Object System.Drawing.Point(20, 18)
$script:card1.Size = New-Object System.Drawing.Size(640, 132)
$script:form.Controls.Add($script:card1)

$script:lblState = New-Label2 -Text $T.status_checking -Font $script:fHeadline -Color ([WbTheme]::TextSecondary) -X 18 -Y 16 -Parent $script:card1
$script:lblSub = New-Label2 -Text "$Url  ·  $($T.data_folder) $DataDir" -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 18 -Y 46 -Parent $script:card1

$script:btnStart = New-Button2 -Text $T.btn_start -X 18 -Y 82 -W 92 -H 36 -Parent $script:card1 -Kind 'primary'
$script:btnStop = New-Button2 -Text $T.btn_stop -X 120 -Y 82 -W 92 -H 36 -Parent $script:card1
$script:btnOpen = New-Button2 -Text $T.btn_open -X 222 -Y 82 -W 120 -H 36 -Parent $script:card1 -Kind 'primary'

# --- settings ---
$script:card2 = New-Object WbCard
$script:card2.Location = New-Object System.Drawing.Point(20, 164)
$script:card2.Size = New-Object System.Drawing.Size(640, 146)
$script:form.Controls.Add($script:card2)

[void](New-Label2 -Text $T.sec_settings -Font $script:fSection -Color ([WbTheme]::Text) -X 18 -Y 14 -Parent $script:card2)

$script:cbDesktop = New-Object System.Windows.Forms.CheckBox
$script:cbDesktop.Text = $T.chk_desktop
$script:cbDesktop.AutoSize = $true
$script:cbDesktop.Font = $script:fBody
$script:cbDesktop.ForeColor = [WbTheme]::Text
$script:cbDesktop.BackColor = [WbTheme]::Surface
$script:cbDesktop.Location = New-Object System.Drawing.Point(18, 46)
$script:cbDesktop.Checked = $cfgDesktop
$script:card2.Controls.Add($script:cbDesktop)

[void](New-Label2 -Text $T.lbl_max -Font $script:fBody -Color ([WbTheme]::Text) -X 18 -Y 76 -Parent $script:card2)

$script:numMax = New-Object System.Windows.Forms.NumericUpDown
$script:numMax.Location = New-Object System.Drawing.Point(170, 74)
$script:numMax.Size = New-Object System.Drawing.Size(76, 26)
$script:numMax.Font = $script:fBody
$script:numMax.Minimum = 1
$script:numMax.Maximum = 8
$script:numMax.DecimalPlaces = 0
$script:numMax.Increment = 1
$script:numMax.Value = [decimal]$cfgMax
$script:numMax.BorderStyle = 'FixedSingle'
$script:numMax.AccessibleName = $T.lbl_max
$script:card2.Controls.Add($script:numMax)

[void](New-Label2 -Text $T.hint_max -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 258 -Y 76 -Parent $script:card2)

[void](New-Label2 -Text $T.lbl_timeout -Font $script:fBody -Color ([WbTheme]::Text) -X 18 -Y 108 -Parent $script:card2)

$script:numTimeout = New-Object System.Windows.Forms.NumericUpDown
$script:numTimeout.Location = New-Object System.Drawing.Point(170, 106)
$script:numTimeout.Size = New-Object System.Drawing.Size(76, 26)
$script:numTimeout.Font = $script:fBody
$script:numTimeout.Minimum = 0.5
$script:numTimeout.Maximum = 24
$script:numTimeout.DecimalPlaces = 1
$script:numTimeout.Increment = 0.5
$script:numTimeout.Value = [decimal]$cfgTimeoutH
$script:numTimeout.BorderStyle = 'FixedSingle'
$script:numTimeout.AccessibleName = $T.lbl_timeout
$script:card2.Controls.Add($script:numTimeout)

[void](New-Label2 -Text $T.hint_timeout -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 258 -Y 108 -Parent $script:card2)

$script:btnSave = New-Button2 -Text $T.btn_save -X 512 -Y 10 -W 110 -H 32 -Parent $script:card2

# --- current configuration (read-only) ---
$script:card3 = New-Object WbCard
$script:card3.Location = New-Object System.Drawing.Point(20, 324)
$script:card3.Size = New-Object System.Drawing.Size(640, 130)
$script:form.Controls.Add($script:card3)

[void](New-Label2 -Text $T.sec_info -Font $script:fSection -Color ([WbTheme]::Text) -X 18 -Y 14 -Parent $script:card3)

[void](New-Label2 -Text $T.lbl_root -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 18 -Y 46 -Parent $script:card3)
[void](New-Label2 -Text $rootShown -Font $script:fBody -Color ([WbTheme]::Text) -X 120 -Y 46 -Parent $script:card3)

[void](New-Label2 -Text $T.lbl_port -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 18 -Y 70 -Parent $script:card3)
[void](New-Label2 -Text "$Port" -Font $script:fBody -Color ([WbTheme]::Text) -X 120 -Y 70 -Parent $script:card3)
[void](New-Label2 -Text $T.lbl_port_hint -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 172 -Y 70 -Parent $script:card3)

[void](New-Label2 -Text $T.lbl_passfile -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 18 -Y 94 -Parent $script:card3)
[void](New-Label2 -Text $PassFile -Font $script:fBody -Color ([WbTheme]::Text) -X 120 -Y 94 -Parent $script:card3)

# --- passcode ---
$script:card4 = New-Object WbCard
$script:card4.Location = New-Object System.Drawing.Point(20, 468)
$script:card4.Size = New-Object System.Drawing.Size(640, 124)
$script:form.Controls.Add($script:card4)

[void](New-Label2 -Text $T.sec_pass -Font $script:fSection -Color ([WbTheme]::Text) -X 18 -Y 14 -Parent $script:card4)

$script:txtPass = New-Object System.Windows.Forms.TextBox
$script:txtPass.Location = New-Object System.Drawing.Point(18, 46)
$script:txtPass.Width = 300
$script:txtPass.ReadOnly = $true
$script:txtPass.BorderStyle = 'FixedSingle'
$script:txtPass.Font = $script:fBody
$script:txtPass.BackColor = [System.Drawing.Color]::White
$script:txtPass.UseSystemPasswordChar = $true
$script:txtPass.AccessibleName = $T.sec_pass
$script:card4.Controls.Add($script:txtPass)

$script:btnShow = New-Button2 -Text $T.btn_show -X 326 -Y 42 -W 64 -H 32 -Parent $script:card4
$script:btnCopy = New-Button2 -Text $T.btn_copy -X 398 -Y 42 -W 64 -H 32 -Parent $script:card4
$script:btnReset = New-Button2 -Text $T.btn_reset -X 470 -Y 42 -W 88 -H 32 -Parent $script:card4 -Kind 'danger'

[void](New-Label2 -Text $T.pass_hint -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 18 -Y 84 -Parent $script:card4)

$script:defaultFooter = $T.footer
$script:lblFooter = New-Label2 -Text $script:defaultFooter -Font $script:fBody -Color ([WbTheme]::TextSecondary) -X 22 -Y 602 -Parent $script:form

$script:passShown = $false
try { $script:txtPass.Text = (Get-Content -LiteralPath $PassFile -Raw -Encoding UTF8 -ErrorAction Stop).Trim() } catch { }

$script:footerTimer = New-Object System.Windows.Forms.Timer
$script:footerTimer.Interval = 2600
$script:footerTimer.Add_Tick({
    $script:footerTimer.Stop()
    $script:lblFooter.ForeColor = [WbTheme]::TextSecondary
    $script:lblFooter.Text = $script:defaultFooter
})

function Show-Feedback([string]$text) {
    $script:lblFooter.ForeColor = [WbTheme]::Text
    $script:lblFooter.Text = $text
    $script:footerTimer.Stop()
    $script:footerTimer.Start()
}

$script:update = {
    $state = Get-WorkbenchState
    if ($state.State -eq 'running') {
        $script:lblState.Text = ($T.status_running -f $state.Pid)
        $script:lblState.ForeColor = [WbTheme]::Success
        $script:btnStart.Enabled = $false
        $script:btnStop.Enabled = $true
        $script:btnOpen.Enabled = $true
    } elseif ($state.State -eq 'foreign') {
        $script:lblState.Text = ($T.status_foreign -f $Port)
        $script:lblState.ForeColor = [WbTheme]::Danger
        $script:btnStart.Enabled = $false
        $script:btnStop.Enabled = $false
        $script:btnOpen.Enabled = $false
    } else {
        $script:lblState.Text = $T.status_stopped
        $script:lblState.ForeColor = [WbTheme]::TextSecondary
        $script:btnStart.Enabled = $true
        $script:btnStop.Enabled = $false
        $script:btnOpen.Enabled = $false
    }
}

$script:btnStart.Add_Click({
    try {
        $script:form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor
        $script:lblState.Text = $T.status_starting
        $script:lblState.ForeColor = [WbTheme]::TextSecondary
        [System.Windows.Forms.Application]::DoEvents()
        if (-not (Start-Workbench)) {
            [System.Windows.Forms.MessageBox]::Show(($T.msg_start_timeout -f $Url, $LogErr), $T.title, 'OK', 'Warning') | Out-Null
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, $T.title, 'OK', 'Error') | Out-Null
    } finally {
        $script:form.Cursor = [System.Windows.Forms.Cursors]::Default
        & $script:update
    }
})
$script:btnStop.Add_Click({
    try {
        $ans = [System.Windows.Forms.MessageBox]::Show($T.msg_stop_confirm, $T.title, 'YesNo', 'Question')
        if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        $script:form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor
        $script:lblState.Text = $T.status_stopping
        $script:lblState.ForeColor = [WbTheme]::TextSecondary
        [System.Windows.Forms.Application]::DoEvents()
        if (-not (Stop-Workbench)) {
            [System.Windows.Forms.MessageBox]::Show($T.msg_stop_timeout, $T.title, 'OK', 'Warning') | Out-Null
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, $T.title, 'OK', 'Error') | Out-Null
    } finally {
        $script:form.Cursor = [System.Windows.Forms.Cursors]::Default
        & $script:update
    }
})
$script:btnOpen.Add_Click({
    try { Start-Process $Url } catch {}
})

$script:btnSave.Add_Click({
    try {
        $desk = [bool]$script:cbDesktop.Checked
        $maxp = [int]$script:numMax.Value
        $hours = [double]$script:numTimeout.Value
        if ($maxp -lt 1 -or $maxp -gt 8) { throw $T.apply_max_range }
        if ($hours -lt 0.5 -or $hours -gt 24) { throw $T.apply_timeout_range }
        $state = Get-WorkbenchState
        if ($state.State -eq 'foreign') { throw ($T.err_port_busy -f $Port) }
        $running = $state.State -eq 'running'
        if ($running) {
            $ans = [System.Windows.Forms.MessageBox]::Show($T.msg_save_confirm, $T.title, 'YesNo', 'Question')
            if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        }
        Save-ConfigSettings $desk $maxp ($hours * 3600)
        if ($running) {
            $script:form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor
            $script:lblState.Text = $T.status_restarting
            $script:lblState.ForeColor = [WbTheme]::TextSecondary
            [System.Windows.Forms.Application]::DoEvents()
            [void](Stop-Workbench)
            if (Start-Workbench) {
                Show-Feedback $T.feedback_saved
            } else {
                [System.Windows.Forms.MessageBox]::Show($T.msg_restart_failed, $T.title, 'OK', 'Warning') | Out-Null
            }
        } else {
            Show-Feedback $T.feedback_saved_stopped
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, $T.title, 'OK', 'Error') | Out-Null
    } finally {
        $script:form.Cursor = [System.Windows.Forms.Cursors]::Default
        & $script:update
    }
})

$script:btnShow.Add_Click({
    try {
        if (-not $script:passShown) {
            if (-not $script:txtPass.Text) {
                $script:txtPass.Text = (Get-Content -LiteralPath $PassFile -Raw -Encoding UTF8 -ErrorAction Stop).Trim()
            }
            $script:txtPass.UseSystemPasswordChar = $false
            $script:btnShow.Text = $T.btn_hide
            $script:passShown = $true
        } else {
            $script:txtPass.UseSystemPasswordChar = $true
            $script:btnShow.Text = $T.btn_show
            $script:passShown = $false
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show(($T.msg_read_pass_failed -f $_.Exception.Message), $T.title, 'OK', 'Error') | Out-Null
    }
})

$script:btnCopy.Add_Click({
    try {
        $code = (Get-Content -LiteralPath $PassFile -Raw -Encoding UTF8 -ErrorAction Stop).Trim()
        [System.Windows.Forms.Clipboard]::SetText($code)
        Show-Feedback $T.feedback_copied
    } catch {
        [System.Windows.Forms.MessageBox]::Show(($T.msg_copy_failed -f $_.Exception.Message), $T.title, 'OK', 'Error') | Out-Null
    }
})

$script:btnReset.Add_Click({
    try {
        $ans = [System.Windows.Forms.MessageBox]::Show($T.msg_reset_confirm, $T.title, 'YesNo', 'Warning')
        if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
        $script:form.Cursor = [System.Windows.Forms.Cursors]::WaitCursor
        $state = Get-WorkbenchState
        if ($state.State -eq 'foreign') { throw ($T.err_port_busy -f $Port) }
        $wasRunning = $state.State -eq 'running'
        if ($wasRunning) { [void](Stop-Workbench) }
        if (-not $Uv) { throw $T.err_no_uv }
        Push-Location -LiteralPath $Root
        try {
            & $Uv run --locked python -m workbench passcode 2>&1 | Out-Null
            if ($LASTEXITCODE -ne 0) { throw ($T.msg_reset_failed -f $LASTEXITCODE) }
        } finally { Pop-Location }
        $script:lblState.Text = $T.status_restarting
        $script:lblState.ForeColor = [WbTheme]::TextSecondary
        [System.Windows.Forms.Application]::DoEvents()
        if ($wasRunning) { [void](Start-Workbench) }
        $script:txtPass.Text = (Get-Content -LiteralPath $PassFile -Raw -Encoding UTF8 -ErrorAction Stop).Trim()
        $script:txtPass.UseSystemPasswordChar = $false
        $script:btnShow.Text = $T.btn_hide
        $script:passShown = $true
        Show-Feedback $T.feedback_reset
    } catch {
        [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, $T.title, 'OK', 'Error') | Out-Null
    } finally {
        $script:form.Cursor = [System.Windows.Forms.Cursors]::Default
        & $script:update
    }
})

$script:timer = New-Object System.Windows.Forms.Timer
$script:timer.Interval = 1500
$script:timer.Add_Tick({ & $script:update })

$script:form.Add_Shown({
    & $script:update
    $script:timer.Start()
})
$script:form.Add_FormClosed({
    $script:timer.Stop()
    $script:footerTimer.Stop()
})

[void]$script:form.ShowDialog()
