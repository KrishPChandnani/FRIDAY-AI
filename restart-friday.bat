@echo off
call "%~dp0stop-friday.bat"
timeout /t 1 /nobreak >nul
wscript.exe "%~dp0start-friday-silent.vbs"
echo FRIDAY restarted silently in the background!
