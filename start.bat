@echo off
cd /d "%~dp0"
set PYTHONPATH=%~dp0src
set PYTHON="C:\Users\DHARM DARSHAN\AppData\Local\Python\bin\python.exe"
if not exist %PYTHON% set PYTHON=python
echo Starting IOIF-Desktop Live Agent at http://127.0.0.1:8765 ...
start "" http://127.0.0.1:8765
%PYTHON% -m overlay.web_gui --sandbox "D:\IOIF\gui_sandbox" --trace-dir "D:\IOIF\runs" --port 8765
