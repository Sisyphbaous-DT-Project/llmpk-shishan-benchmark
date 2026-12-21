@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0runtime\python\python.exe" goto missing
if not exist "%~dp0runtime\node\node.exe" goto missing
if not exist "%~dp0runtime\desktop\Examiner.exe" goto missing
if not exist "%~dp0app.py" goto missing
if not exist "%~dp0interface\index.html" goto missing
start "" "%~dp0runtime\desktop\Examiner.exe"
exit /b 0

:missing
echo Extract the entire Windows grader before launching.
pause
exit /b 1
