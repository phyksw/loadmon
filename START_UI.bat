@echo off
rem lensrestore: opens the program's page in the web browser (double-click this file).
rem The program comes with its own Python: runtime\python-3.12.10-amd64.zip, python.org's own Windows package, unchanged.
rem The first time, this file checks it against python.org's SHA-256, unpacks it into this folder (.python) and makes a Python
rem environment with it (.venv); the page then installs the packages. Nothing is installed on the computer and no internet is
rem needed for this step. Without the zip file a 64-bit Python 3.12 or newer already on the computer is used.
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || goto nofolder
if not exist "lensrestore\__main__.py" goto notall
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PY=.venv\Scripts\python.exe"
set "NEED=import sys, struct; sys.exit(0 if sys.version_info >= (3, 12) and struct.calcsize('P') == 8 else 1)"
set "PYV=3.12.10"
set "PYZIP=runtime\python-3.12.10-amd64.zip"
set "PYSHA=8649692de846c56a7189d6dae5c322ab20deb1b5908b6f39426b62a36f39415d"
if exist ".venv" "%PY%" -c "import pip; %NEED%" >nul 2>nul && goto run
rem setting up: one window at a time (the lock is the open file .setup.lock, released when this window ends)
set "GOTLOCK="
2>nul (
  9>>".setup.lock" (
    set "GOTLOCK=1"
    call :setup 2>&1
  )
)
if not defined GOTLOCK goto locked
if errorlevel 1 goto wait
:run
"%PY%" -m lensrestore ui %*
if errorlevel 1 pause
exit /b
:locked
echo.
if not exist ".setup.lock" goto nowrite0
echo The program is being set up in another window. Wait until that window opens the page, then run START_UI.bat again.
goto wait
:nowrite0
echo This folder cannot be written to. Copy the program to a short folder you can write to (for example C:\lensrestore),
echo then run START_UI.bat again.
goto wait
:notall
echo The program's files are not next to this file. Unpack the whole download first (right-click the zip file, Extract All),
echo then run START_UI.bat in the unpacked folder.
goto wait
:nofolder
echo Cannot open the folder of this file.
:wait
echo.
pause
exit /b 1

:setup
rem makes .venv (inside the lock); errorlevel 0 when it works, otherwise 1 after a message
set "RETRIED="
if exist ".venv" "%PY%" -c "import pip; %NEED%" >nul 2>nul && exit /b 0
if not exist ".venv" goto own
echo The Python environment in .venv does not work (its Python was removed or moved, or it is older than 3.12).
if exist ".venv.broken" goto broken
echo It is kept as .venv.broken and a new one is made.
move ".venv" ".venv.broken" >nul || goto broken
:own
if exist ".python\python.exe" goto usecopy
if exist ".python" if exist "%PYZIP%" if not defined RETRIED goto redo
if exist ".python" goto badcopy
if not exist "%PYZIP%" goto nozip
if not exist "%SystemRoot%\System32\tar.exe" goto notar
echo Checking and unpacking the program's own Python %PYV% into this folder (.python) ...
if exist ".python.part" rmdir /s /q ".python.part"
mkdir ".python.part\python" 2>nul
if not exist ".python.part\python\" goto nowrite
"%SystemRoot%\System32\certutil.exe" -hashfile "%PYZIP%" SHA256 >".python.part\hash.txt" 2>&1 || goto nocheck
set "GOT="
for /f "usebackq skip=1 delims=" %%H in (".python.part\hash.txt") do if not defined GOT set "GOT=%%H"
if defined GOT set "GOT=%GOT: =%"
if /i not "%GOT%"=="%PYSHA%" goto damaged
"%SystemRoot%\System32\tar.exe" -xf "%PYZIP%" -C ".python.part\python" || goto nounpack
if not exist ".python.part\python\python.exe" goto nounpack
".python.part\python\python.exe" -c "%NEED%" >nul 2>nul || goto norun
move ".python.part\python" ".python" >nul 2>nul || goto nounpack
rmdir /s /q ".python.part" 2>nul
:usecopy
set FOUND=".python\python.exe"
call :makevenv
if not errorlevel 1 exit /b 0
if exist "%PYZIP%" if not defined RETRIED goto redo
echo.
echo The program's own Python (.python) could not make the environment in this folder.
goto writable
:redo
set "RETRIED=1"
echo The program's own Python (.python) is not complete or does not work. It is unpacked again.
rmdir /s /q ".python" 2>nul
if exist ".python" goto badcopy
goto own
:badcopy
echo The folder .python in this folder is not complete (delete it to use the program's own Python again).
echo A Python already on this computer is looked for.
goto system
:damaged
rmdir /s /q ".python.part" 2>nul
echo The file %PYZIP% is damaged: it is not python.org's file (its SHA-256 differs), so it is not used.
echo A Python already on this computer is looked for.
goto system
:nocheck
echo The file %PYZIP% could not be checked (certutil did not run):
type ".python.part\hash.txt" 2>nul
rmdir /s /q ".python.part" 2>nul
echo A Python already on this computer is looked for.
goto system
:norun
rmdir /s /q ".python.part" 2>nul
echo The program's own Python does not run on this computer (it needs 64-bit Windows 10 or newer).
echo A Python already on this computer is looked for.
goto system
:nozip
echo The program's own Python (%PYZIP%) is not in this folder. A Python already on this computer is looked for.
goto system
:notar
echo This Windows cannot unpack the program's own Python (tar.exe comes with Windows 10 version 1803 and newer).
echo A Python already on this computer is looked for.
:system
set "FOUND="
for %%C in ("py -3.12" "py -3.13" "py -3" "python" "python3") do (
  if not defined FOUND (
    call %%~C -c "%NEED%" >nul 2>nul && set "FOUND=%%~C"
  )
)
for %%P in ("%LOCALAPPDATA%\Programs\Python\Python312\python.exe" "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" "%ProgramFiles%\Python312\python.exe" "%ProgramFiles%\Python313\python.exe") do (
  if not defined FOUND if exist "%%~P" (
    call "%%~P" -c "%NEED%" >nul 2>nul && set FOUND="%%~P"
  )
)
if not defined FOUND goto nopython
call :makevenv
if not errorlevel 1 exit /b 0
echo.
echo Python %FOUND% could not make the environment in this folder.
goto writable
:nopython
echo.
echo 64-bit Python 3.12 or newer was not found on this computer either.
echo Download the program again (it comes with its own Python), or install 64-bit Python 3.12 from
echo https://www.python.org/downloads/ (tick "Add python.exe to PATH"), then run START_UI.bat again.
exit /b 1
:nowrite
echo.
echo This folder cannot be written to.
goto writable
:nounpack
rmdir /s /q ".python.part" 2>nul
echo.
echo The program's own Python could not be unpacked in this folder (the disk may be full, or the folder path too long).
:writable
echo Copy the program to a short folder you can write to (for example C:\lensrestore), delete .venv there if it exists,
echo then run START_UI.bat again.
exit /b 1
:broken
echo Delete the folders .venv and .venv.broken in this folder, then run START_UI.bat again.
exit /b 1
:makevenv
rem makes .venv with %FOUND%; errorlevel 0 when the new environment works, otherwise the new .venv is removed
echo Making the Python environment (.venv) with %FOUND% ...
call %FOUND% -m venv .venv
"%PY%" -c "import pip; %NEED%" >nul 2>nul && exit /b 0
if exist ".venv" rmdir /s /q ".venv"
exit /b 1
