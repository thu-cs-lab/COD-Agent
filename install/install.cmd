@echo off
rem COD-Agent installer entry for Windows.  This repository file is a TEMPLATE:
rem scripts/build_cod_agent_release.py renders the release copy with CRLF line
rem endings and rewrites the messages block as \uXXXX escapes, so the published
rem file is pure ASCII (cmd.exe reads a batch file in the console code page).
rem
rem Students double-click this file in the extracted COD-Agent folder.  It runs
rem install.ps1 from the same folder with Windows PowerShell 5.1, which every
rem Windows 10 and 11 has, and keeps the window open at the end so the messages
rem can be read.  COD_AGENT_NO_PAUSE=1 skips that pause (CI).
setlocal
rem BEGIN COD-AGENT MESSAGES
set "COD_AGENT_NOT_EXTRACTED=安装失败：这个文件夹里没有 install.ps1。请先把下载的压缩包完整解压（右键 → 全部解压缩），再双击解压出的文件夹里的 install.cmd。"
rem END COD-AGENT MESSAGES
set "COD_AGENT_BUNDLE_DIR=%~dp0"
set "COD_AGENT_POWERSHELL=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%COD_AGENT_POWERSHELL%" set "COD_AGENT_POWERSHELL=powershell.exe"
if not exist "%~dp0install.ps1" goto not_extracted
"%COD_AGENT_POWERSHELL%" -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
set "COD_AGENT_EXIT=%ERRORLEVEL%"
goto finish

:not_extracted
"%COD_AGENT_POWERSHELL%" -NoLogo -NoProfile -Command "Write-Host ([regex]::Unescape($env:COD_AGENT_NOT_EXTRACTED)) -ForegroundColor Red"
set "COD_AGENT_EXIT=1"

:finish
if not "%COD_AGENT_NO_PAUSE%"=="1" pause
exit /b %COD_AGENT_EXIT%
