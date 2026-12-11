# 打包成单文件 Windows 程序（图形界面，双击直接打开；命令行用法也保留）
# 用法：powershell -File build_exe.ps1
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

$py = (Get-Command python).Source
$extra = @()
if (Test-Path "$here\icon\c3dat.ico") {
    $extra += @("--icon", "$here\icon\c3dat.ico")
}
if (Test-Path "$here\icon\c3dat.png") {
    $extra += @("--add-data", "$here\icon\c3dat.png;icon")
}
if (Test-Path "$here\tests\fixtures\baseline") {
    # 把格式基准样本打进 exe，updata 命令在发行版里也能工作
    $extra += @("--add-data", "$here\tests\fixtures\baseline;tests\fixtures\baseline")
}

& $py -m PyInstaller --noconfirm --onefile --windowed --name c3dat `
    --paths $here @extra c3dat.py
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "完成：dist\c3dat.exe" -ForegroundColor Green
