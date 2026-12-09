# Baut tools\dist\Setup.exe (ein Doppelklick-Installer mit Assistent). Benoetigt: pip install pyinstaller
$root = Split-Path $PSScriptRoot
Set-Location $root
python -m PyInstaller --noconfirm --onefile --windowed --name Setup --distpath "$PSScriptRoot\dist" `
  --workpath "$env:TEMP\pr_build" --specpath "$env:TEMP\pr_build" --paths $root `
  --hidden-import studio.theme "$PSScriptRoot\setup_gui.py"
