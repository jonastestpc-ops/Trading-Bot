@echo off
cd /d "%~dp0"
echo Starte Paper-Trading Dashboard...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0dashboard_process.ps1" start
if errorlevel 1 pause
exit
