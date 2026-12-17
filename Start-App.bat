@echo off
title Academic Recovery - Starting...
cd /d "%~dp0"
powershell -ExecutionPolicy Bypass -File "%~dp0start_local.ps1"
start "" http://localhost:5176
exit
