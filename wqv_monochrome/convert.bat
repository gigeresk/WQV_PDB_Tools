@echo off
cd /d "%~dp0"

::Pick a Python launcher (py if installed, otherwise python)
set PY=python
where py >nul 2>nul && set PY=py -3

::clean work directory
del /q work\*.pdr* 2>nul

::Start by dividing the pdb into individual files
"%~dp0par.exe" x pdb\wqvlinkdb.pdb

::move all extracted files to work directory
move /y *.pdr work >nul

::execute python script to extract bitmaps
%PY% wqv.py
echo.
echo Done. Converted images are in the "out" folder.
pause
