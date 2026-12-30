$ErrorActionPreference = "Stop"
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$entry = Join-Path $dir "launcher.py"
$outExe = Join-Path $dir "AntigravityLauncher.exe"
$tmpRoot = Join-Path $dir "_build_tmp"
$distDir = Join-Path $tmpRoot "dist"
$workDir = Join-Path $tmpRoot "build"
$specDir = Join-Path $tmpRoot "spec"
$icoPath = Join-Path $dir "app.ico"

if (Test-Path $tmpRoot) {
    Remove-Item -Recurse -Force $tmpRoot
}
if (Test-Path $outExe) {
    Remove-Item -Force $outExe
}

$excludes = @(
    "ssl", "_ssl",
    "hashlib", "_hashlib",
    "sqlite3", "_sqlite3",
    "lzma", "_lzma",
    "bz2", "_bz2",
    "decimal", "_decimal",
    "xml", "xmlrpc",
    "pydoc", "doctest", "unittest", "test",
    "setuptools", "pkg_resources", "pip", "ensurepip", "venv",
    "idlelib", "turtle", "turtledemo", "tkinter.test", "curses",
    "multiprocessing", "concurrent", "asyncio",
    "http", "urllib", "ftplib", "smtplib", "poplib", "imaplib", "email", "html",
    "requests", "urllib3", "certifi", "charset_normalizer", "idna",
    "capstone", "pefile", "altgraph", "packaging", "pywin32_ctypes"
)

$pyArgs = @(
    "-m", "PyInstaller",
    "--onefile",
    "--windowed",
    "--clean",
    "--noconfirm",
    "--noupx",
    "--optimize", "2",
    "--name", "AntigravityLauncher",
    "--distpath", $distDir,
    "--workpath", $workDir,
    "--specpath", $specDir
)

if (Test-Path $icoPath) {
    $pyArgs += @("--icon", $icoPath)
}

foreach ($mod in $excludes) {
    $pyArgs += @("--exclude-module", $mod)
}

$pyArgs += $entry

try {
    & python @pyArgs
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller 打包失败，退出码: $LASTEXITCODE"
    }

    $builtExe = Join-Path $distDir "AntigravityLauncher.exe"
    if (-not (Test-Path $builtExe)) {
        throw "未找到打包产物: $builtExe"
    }

    Move-Item -Force $builtExe $outExe
} finally {
    if (Test-Path $tmpRoot) {
        Remove-Item -Recurse -Force $tmpRoot
    }
    $pycache = Join-Path $dir "__pycache__"
    if (Test-Path $pycache) {
        Remove-Item -Recurse -Force $pycache
    }
}

$item = Get-Item $outExe
[PSCustomObject]@{
    Name          = $item.Name
    SizeMB        = [Math]::Round($item.Length / 1MB, 2)
    SizeBytes     = $item.Length
    LastWriteTime = $item.LastWriteTime
}
