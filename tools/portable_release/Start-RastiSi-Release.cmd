@echo off
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0RastiSi-Release-Sync.ps1" %*
pause
