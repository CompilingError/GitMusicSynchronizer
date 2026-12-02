@echo off
where python.exe >nul 2>nul
if errorlevel 1 (
    py -3 "%~dp0git_music_sync.py" %*
) else (
    python "%~dp0git_music_sync.py" %*
)
