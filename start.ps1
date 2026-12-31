$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$env:PYTHONPATH = Join-Path $PSScriptRoot "src"

$python = "C:\Users\DHARM DARSHAN\AppData\Local\Python\bin\python.exe"
if (-not (Test-Path $python)) {
    $python = "python"
}

Write-Host "Starting IOIF-Desktop Live Agent at http://127.0.0.1:8765 ..." -ForegroundColor Cyan
Start-Process "http://127.0.0.1:8765"
& $python -m overlay.web_gui --sandbox "D:\IOIF\gui_sandbox" --trace-dir "D:\IOIF\runs" --port 8765
