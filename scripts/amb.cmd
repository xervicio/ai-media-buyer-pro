@echo off
rem Windows cmd / Task Scheduler launcher for the AI Media Buyer Pro engine.
setlocal
set "DIR=%~dp0"
where py >nul 2>nul && (py -3 "%DIR%amb.py" %* & exit /b %ERRORLEVEL%)
where python >nul 2>nul && (python "%DIR%amb.py" %* & exit /b %ERRORLEVEL%)
where python3 >nul 2>nul && (python3 "%DIR%amb.py" %* & exit /b %ERRORLEVEL%)
echo ai-media-buyer-pro: Python 3.10+ not found (tried py -3, python, python3) 1>&2
exit /b 127
