[CmdletBinding()]
param(
    [string] $BaseDir = '',
    [string] $PythonExe,
    [switch] $OneFile,
    [switch] $SkipTests
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

# Leave $DefaultBaseDir blank for public distribution.
# Set your own absolute installation directory here (e.g. 'D:\CodexAntigravityOrchestrator'),
# or pass -BaseDir, or set the CODEX_AGY_BASE environment variable.
$DefaultBaseDir = ''
$rawBase = if ($BaseDir) { $BaseDir } elseif ($env:CODEX_AGY_BASE) { $env:CODEX_AGY_BASE } else { $DefaultBaseDir }
if ([string]::IsNullOrWhiteSpace($rawBase)) {
    throw '尚未配置构建根目录。请在 build_win.ps1 中填写 $DefaultBaseDir，或使用 -BaseDir "D:\CodexAntigravityOrchestrator"，或设置环境变量 CODEX_AGY_BASE。'
}
$base = [IO.Path]::GetFullPath($rawBase.Trim().TrimEnd('\'))
$driveRoot = [IO.Path]::GetPathRoot($base)
if (-not $driveRoot -or -not (Test-Path -LiteralPath $driveRoot -PathType Container)) {
    throw "未检测到目标磁盘 $driveRoot，请检查路径配置：$base"
}
$source = Join-Path $base 'src_project'
$app = Join-Path $base 'app'
$build = Join-Path $base 'build'
$exe = Join-Path $app 'CodexAntigravity.exe'
$venv = Join-Path $build 'venv'
$python = Join-Path $venv 'Scripts\python.exe'
$dist = Join-Path $build 'dist'
$spec = Join-Path $build 'spec'
$work = Join-Path $build 'work'

function Assert-LocalBuildPath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full -ne $base -and -not $full.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "构建路径越界：$Path"
    }
    $root = [IO.Path]::GetPathRoot($full)
    while ($full -and $full -ne $root) {
        if (Test-Path -LiteralPath $full) {
            $entry = Get-Item -LiteralPath $full -Force
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "构建路径不能经过链接或联接点：$full"
            }
        }
        $full = [IO.Path]::GetDirectoryName($full)
    }
}

function New-BuildDirectory([string]$Path) {
    Assert-LocalBuildPath $Path
    [void][IO.Directory]::CreateDirectory($Path)
}

function Copy-ProjectEntry([string]$From, [string]$To) {
    $item = Get-Item -LiteralPath $From -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw "源码目录包含链接或联接点：$From"
    }
    if ($item.PSIsContainer) {
        New-BuildDirectory $To
        foreach ($child in Get-ChildItem -LiteralPath $From -Force) {
            if ($child.Name -in @('.git', '.venv', '.pytest_cache', '__pycache__', 'node_modules', 'build', 'dist')) { continue }
            if ($child.Extension -in @('.pyc', '.pyo')) { continue }
            Copy-ProjectEntry $child.FullName (Join-Path $To $child.Name)
        }
    } else {
        Assert-LocalBuildPath $To
        [IO.File]::Copy($From, $To, $true)
    }
}

function Invoke-BuildPython([string]$Program, [string[]]$Options) {
    & $Program @Options
    if ($LASTEXITCODE -ne 0) { throw "Python 步骤失败，退出码 $LASTEXITCODE。请查看上方输出。" }
}

function Initialize-BuildPython {
    if ($PythonExe) {
        if ($PythonExe -notmatch '^[A-Za-z]:[\\/]' -or -not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
            throw '请用 -PythonExe 指定本机 Python 解释器的绝对路径。'
        }
        $program = $PythonExe
    } elseif (Test-Path -LiteralPath $python -PathType Leaf) {
        return
    } else {
        $candidate = Get-Command py.exe, python.exe -CommandType Application -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -notlike '*\Microsoft\WindowsApps\python.exe' } | Select-Object -First 1
        if (-not $candidate) { throw '找不到 Python。请安装 Python 3.12 x64，或用 -PythonExe 指定解释器。' }
        $program = $candidate.Source
    }
    $options = @('-m', 'venv', $venv)
    if ([IO.Path]::GetFileName($program) -eq 'py.exe') { $options = @('-3') + $options }
    if ($program -ne $python) { Invoke-BuildPython $program $options }
}

function Publish-Build([string]$Candidate) {
    # Only swap the two PyInstaller products. Leave sibling files and data untouched.
    $internal = Join-Path $app '_internal'
    $candidateInternal = Join-Path (Split-Path -Parent $Candidate) '_internal'
    foreach ($path in @($app, $exe, $internal, $Candidate, $candidateInternal)) { Assert-LocalBuildPath $path }
    if (-not [IO.File]::Exists($Candidate)) { throw "未找到打包结果：$Candidate" }
    if (-not $OneFile) {
        foreach ($asset in @('src\web\index.html', 'config\providers.default.yaml', 'assets\app.ico')) {
            if (-not [IO.File]::Exists((Join-Path $candidateInternal $asset))) { throw "打包缺少资源：$asset" }
        }
    }
    if ([IO.Directory]::Exists($internal) -and
        -not [IO.File]::Exists((Join-Path $internal 'config\providers.default.yaml'))) {
        throw "无法确认 $internal 属于本程序，已保留原目录并停止部署。"
    }
    if (Get-Process -Name CodexAntigravity -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
        throw '程序仍在运行。请关闭编排器后重新打包。'
    }
    $backup = Join-Path $build ('backup\' + (Get-Date -Format 'yyyyMMdd_HHmmss_fff'))
    $oldExe = Join-Path $backup 'CodexAntigravity.exe'
    $oldInternal = Join-Path $backup '_internal'
    New-BuildDirectory $backup
    $placed = $false
    try {
        if ([IO.File]::Exists($exe)) { [IO.File]::Move($exe, $oldExe) }
        if ([IO.Directory]::Exists($internal)) { [IO.Directory]::Move($internal, $oldInternal) }
        if (-not $OneFile) {
            [IO.Directory]::Move($candidateInternal, $internal)
            $placed = $true
        }
        [IO.File]::Move($Candidate, $exe)
    } catch {
        if ($placed) { [IO.Directory]::Move($internal, $candidateInternal) }
        if ([IO.Directory]::Exists($oldInternal)) { [IO.Directory]::Move($oldInternal, $internal) }
        if ([IO.File]::Exists($oldExe)) { [IO.File]::Move($oldExe, $exe) }
        throw
    }
}

function Set-DesktopShortcut {
    $desktop = [Environment]::GetFolderPath('DesktopDirectory')
    if (-not $desktop) { throw '无法获取当前用户的桌面目录。' }
    $link = Join-Path $desktop 'Codex × Antigravity 编排器.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($link)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $app
    $shortcut.Arguments = ''
    $shortcut.IconLocation = "$exe,0"
    $shortcut.Description = 'Codex × Antigravity 协作编排器'
    $shortcut.WindowStyle = 1
    $shortcut.Save()
    $check = $shell.CreateShortcut($link)
    if (-not [IO.File]::Exists($link) -or $check.TargetPath -ne $exe -or
        $check.WorkingDirectory -ne $app -or ($check.IconLocation -split ',')[0] -ne $exe) {
        throw "桌面快捷方式校验失败：$link"
    }
    Write-Host "快捷方式已校验：$link"
}

foreach ($dir in @($base, $app, $source, "$base\data", $build, $dist, $spec, $work,
                   "$build\tmp", "$build\pip-cache", "$build\pyi-cache")) {
    New-BuildDirectory $dir
}
Assert-LocalBuildPath $python
if ([IO.Path]::GetFullPath($PSScriptRoot) -ne $source) {
    foreach ($entry in @('src', 'config', 'tests', 'assets', 'requirements.txt', 'pytest.ini',
                         'README.md', 'build_win.ps1', 'build_win.bat')) {
        if (Test-Path -LiteralPath (Join-Path $PSScriptRoot $entry)) {
            Copy-ProjectEntry (Join-Path $PSScriptRoot $entry) (Join-Path $source $entry)
        }
    }
}

$settings = @{
    PYTHONUTF8 = '1'; PYTHONIOENCODING = 'utf-8:replace'; PYTHONDONTWRITEBYTECODE = '1'
    PIP_CACHE_DIR = "$build\pip-cache"; PYINSTALLER_CONFIG_DIR = "$build\pyi-cache"
    TEMP = "$build\tmp"; TMP = "$build\tmp"; PYTHONPATH = $null; PYTHONHOME = $null
}
$saved = @{}
$oldEncoding = [Console]::OutputEncoding
Push-Location -LiteralPath $source
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    foreach ($key in $settings.Keys) {
        $saved[$key] = [Environment]::GetEnvironmentVariable($key)
        [Environment]::SetEnvironmentVariable($key, $settings[$key])
    }
    Initialize-BuildPython
    Invoke-BuildPython $python @('--version')
    Invoke-BuildPython $python @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', 'requirements.txt')
    if (-not $SkipTests) { Invoke-BuildPython $python @('-m', 'pytest', '-q') }
    $options = @(
        '-m', 'PyInstaller', '--noconsole', '--noconfirm', '--clean', '--noupx',
        '--name', 'CodexAntigravity', '--icon', "$source\assets\app.ico",
        '--specpath', $spec, '--distpath', $dist, '--workpath', $work,
        '--paths', "$source\src",
        '--add-data', "$source\src\web;src/web",
        '--add-data', "$source\config;config",
        '--add-data', "$source\assets\app.ico;assets",
        '--hidden-import', 'webview.platforms.winforms',
        '--hidden-import', 'webview.platforms.edgechromium',
        '--exclude-module', 'webview.platforms.cef', '--exclude-module', 'webview.platforms.qt',
        '--exclude-module', 'tkinter', '--exclude-module', 'pytest'
    )
    if ($OneFile) {
        New-BuildDirectory "$base\data\runtime"
        $options += @('--onefile', '--runtime-tmpdir', "$base\data\runtime")
        $product = Join-Path $dist 'CodexAntigravity.exe'
    } else {
        $options += '--onedir'
        $product = Join-Path $dist 'CodexAntigravity\CodexAntigravity.exe'
    }
    Assert-LocalBuildPath $product
    Invoke-BuildPython $python ($options + @("$source\src\main.py"))
    Publish-Build $product
    Set-DesktopShortcut
    Write-Host "构建和部署完成：$exe"
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    [Console]::OutputEncoding = $oldEncoding
    Pop-Location
}
