@echo off
REM Double-click this file to install Cybertob on Windows.
REM It launches the PowerShell installer with the right execution policy.
powershell -ExecutionPolicy Bypass -File "%~dp0install.ps1"
pause