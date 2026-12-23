@echo off
setlocal
for /f "tokens=2 delims=:." %%c in ('chcp') do set "OLDCP=%%c"
pushd "%~dp0"
chcp 65001 >nul
title AX 계획 작업판
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "CODE=0"
set "HERE=%~dp0"

rem 파이썬이 있으면 완전한 판(이 폴더의 계획을 고친다)을 켜고, 없으면 설치 없이 여는 HTML 을 연다.
rem 연습용 사본으로 켜기: AX_계획작업판_실행.bat --practice
set "WHY=옆에 planboard 폴더가 없어서"
if not exist "planboard\__main__.py" goto page

rem 사용할 파이썬(3.9 이상): 내장 python\python.exe - python - py -3 - python3 차례로 찾아 진짜 python.exe 의 자리를 받는다
set "PY="
if exist "python\python.exe" call :try python\python.exe
if not defined PY call :try python
if not defined PY call :try py -3
if not defined PY call :try python3
set "WHY=파이썬(3.9 이상)이 없어서"
if not defined PY goto page

echo.
echo   AX 계획 작업판을 켭니다. 잠시 뒤 브라우저가 열립니다.
echo   쓰는 동안 이 창을 그대로 두고, 다 쓰면 이 창을 닫습니다.
if "%HERE:~0,2%"=="\\" echo   네트워크 폴더에서 켰습니다. 내 PC로 옮겨 놓고 쓰는 편이 낫습니다(여기서 쓰면 창을 닫지 말고 Ctrl+C 로 끝냅니다).
echo.
"%PY%" -X utf8 -c "import os, sys, runpy; sys.path.insert(0, os.getcwd()); runpy.run_module('planboard', run_name='__main__', alter_sys=True)" %*
set "CODE=%errorlevel%"
if "%CODE%"=="0" goto end
echo.
if not "%CODE%"=="3" if "%~1"=="" if exist "AX_계획작업판.html" echo   켜지 못했으면 AX_계획작업판.html 을 두 번 눌러 설치 없이 여는 판으로 봅니다.
call :hold
goto end

:page
if not exist "AX_계획작업판.html" goto nofiles
echo.
echo   %WHY%, 설치 없이 여는 판(AX_계획작업판.html)을 브라우저로 엽니다.
start "" "%~dp0AX_계획작업판.html"
timeout /t 5 >nul 2>nul
goto end

:nofiles
echo.
echo   같이 있어야 할 파일을 찾지 못했습니다.
echo   ZIP 을 받았다면 먼저 압축을 풀고(마우스 오른쪽 단추 - 압축 풀기), 풀린 폴더 안에서 다시 누릅니다.
set "CODE=1"
call :hold
goto end

:hold
echo   아무 키나 누르면 이 창이 닫힙니다.
pause >nul
exit /b 0

:try
for /f "usebackq delims=" %%p in (`%* -X utf8 -c "import sys; print(sys.executable if sys.version_info[:2] > (3, 8) else str())" 2^>nul`) do set "PY=%%p"
exit /b 0

:end
popd
if defined OLDCP chcp %OLDCP% >nul
endlocal & exit /b %CODE%
