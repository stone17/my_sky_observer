@echo off
setlocal
echo --- My Sky Observer Installer ---

echo [1/3] Installing Python dependencies...
python -m pip install -r requirements-desktop.txt
if errorlevel 1 goto :fail

echo [2/3] Installing frontend dependencies...
pushd frontend
call npm ci --ignore-scripts
if errorlevel 1 (popd & goto :fail)

echo [3/3] Building frontend...
call npm run build
if errorlevel 1 (popd & goto :fail)
popd

echo --- Installation complete ---
echo Run with: uvicorn backend.main:app --reload   (or: python run.py for the desktop window)
exit /b 0

:fail
echo.
echo Installation FAILED. See the error above.
exit /b 1
