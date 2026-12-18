@echo off
setlocal
echo === Building RK61-RGB-Studio.exe ===

python -m venv .venv-win
call .venv-win\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements-windows.txt

pyinstaller --noconfirm --clean rk61_studio.spec

echo.
echo Done! Standalone executable created at: dist\RK61-RGB-Studio.exe
endlocal
