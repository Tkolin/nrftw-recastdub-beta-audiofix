@echo off
rem Build RecastDub_Beta_AudioFix.exe (requires: python -m pip install pyinstaller)
python -m PyInstaller --noconfirm --onefile --windowed --name RecastDub_Beta_AudioFix ^
  --hidden-import wizard_gui nrftw_recastdub_audiofix.py
echo.
echo Result: dist\RecastDub_Beta_AudioFix.exe
