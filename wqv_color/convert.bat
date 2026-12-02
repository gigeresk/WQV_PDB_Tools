@echo off
SETLOCAL ENABLEDELAYEDEXPANSION
cd /d "%~dp0"

::Pick a Python launcher (py if installed, otherwise python)
set PY=python
where py >nul 2>nul && set PY=py -3

::Clean work directory from previous runs
del /q work\*.jpg 2>nul

::First use Jpeg the Ripper to convert pdb files into jpegs
::Jpeg the ripper is supposed to handle multiple jpegs in one bin,
::not a bunch of individual files. So rename the output jpgs manually.
set /a Index=1
for %%I in (pdb\*.pdb) do (
	echo Ripping: %%~nxI
	"%~dp0jpegrip.exe" "%%I" >nul
	if exist "jpg00000000.jpg" (
		move /y "jpg00000000.jpg" "work\!Index!.jpg" >nul
		set /a Index+=1
	) else (
		echo   no JPEG found in %%~nxI
	)
)

::Execute python script on work files to clean up corruption
%PY% wqv3.py
echo.
echo Done. Converted images are in the "out" folder.
pause
