@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0dashboard_process.ps1" stop
if errorlevel 1 pause
exit
