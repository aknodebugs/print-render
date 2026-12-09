@echo off
rem Doppelklick-Installer fuer print-render Studio (Desktop-Verknuepfung, Autostart, Updates)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
pause
