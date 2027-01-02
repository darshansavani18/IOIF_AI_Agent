# Launch IOIF-Desktop Flagship UI (http://127.0.0.1:8765/app/)
$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$env:PYTHONPATH = Join-Path $ProjectRoot "src"

$PythonExe = "C:\Users\DHARM DARSHAN\AppData\Local\Python\bin\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python"
}

Start-Process "http://127.0.0.1:8765/app/"
& $PythonExe -m overlay.web_gui --sandbox "D:\IOIF\gui_sandbox" --trace-dir "D:\IOIF\runs" --port 8765
