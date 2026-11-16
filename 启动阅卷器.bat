@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0runtime\python\pythonw.exe" goto missing_python
if not exist "%~dp0runtime\node\node.exe" goto missing_node
"%~dp0runtime\python\python.exe" -I -X utf8 -c "import tkinter" >nul 2>nul
if errorlevel 1 goto missing_tk
if not exist "%~dp0app.py" goto missing_app
set "ENTRY=%~dp0launcher.py"
if not exist "%ENTRY%" set "ENTRY=%~dp0app.py"
start "" "%~dp0runtime\python\pythonw.exe" -I -X utf8 "%ENTRY%"
exit /b 0

:missing_python
echo Bundled Python is missing. Keep the entire examiner folder together.
pause
exit /b 1

:missing_tk
echo The bundled Tkinter component could not be loaded.
pause
exit /b 1

:missing_node
echo Bundled Node.js is missing. Keep the entire examiner folder together.
pause
exit /b 1

:missing_app
echo app.py was not found. Keep this launcher inside the examiner folder.
pause
exit /b 1
