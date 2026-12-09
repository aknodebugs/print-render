<#
 print-render Studio installieren (lokal, nicht vom Netzlaufwerk).
 Aufruf:  powershell -ExecutionPolicy Bypass -File tools\install.ps1 [-Repo owner/name] [-Dir <Zielordner>]
          [-AssetsFrom <Ordner mit assets\polyhaven>] [-Output <Ausgabeordner>]
 Was passiert: Git-Klon nach %LOCALAPPDATA%\Programs\print-render, PySide6 prüfen, Assets kopieren,
 Verknüpfungen (Desktop + Startmenü) anlegen. Der Windows-Autostart wird beim ersten Start der App eingeschaltet
 und lässt sich in der App unter "Automatik & Leistung" ändern.
#>
param(
    [string]$Repo = "aknodebugs/print-render",
    [string]$Dir = (Join-Path $env:LOCALAPPDATA "Programs\print-render"),
    [string]$AssetsFrom = "",
    [string]$Output = ""
)
$ErrorActionPreference = "Stop"

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Git fehlt (https://git-scm.com)" }
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { throw "Python 3.12 fehlt" }
$pyw = Join-Path (Split-Path $py) "pythonw.exe"

if (Test-Path (Join-Path $Dir ".git")) {
    git -C $Dir pull --ff-only
} else {
    git clone "https://github.com/$Repo.git" $Dir
}

& $py -c "import PySide6" 2>$null
if ($LASTEXITCODE -ne 0) { & $py -m pip install --quiet PySide6 }

$assets = Join-Path $Dir "assets\polyhaven"
if (-not (Test-Path $assets)) {
    if ($AssetsFrom -and (Test-Path $AssetsFrom)) {
        robocopy $AssetsFrom $assets /E /NFL /NDL /NJH /NJS /NP | Out-Null
    } else {
        & $py (Join-Path $Dir "tools\fetch_assets.py")
    }
}

if ($Output) {
    $cfgDir = Join-Path $env:LOCALAPPDATA "print-render"
    New-Item -ItemType Directory -Force $cfgDir | Out-Null
    $cfgFile = Join-Path $cfgDir "config.json"
    $cfg = if (Test-Path $cfgFile) { Get-Content $cfgFile -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
    $cfg | Add-Member -NotePropertyName output -NotePropertyValue $Output -Force
    $cfg | ConvertTo-Json -Depth 8 | Set-Content $cfgFile -Encoding utf8
}

$sh = New-Object -ComObject WScript.Shell
foreach ($lnk in @((Join-Path ([Environment]::GetFolderPath("Desktop")) "print-render Studio.lnk"),
                   (Join-Path ([Environment]::GetFolderPath("Programs")) "print-render Studio.lnk"))) {
    $s = $sh.CreateShortcut($lnk)
    $s.TargetPath = $pyw
    $s.Arguments = '"' + (Join-Path $Dir "studio\app.pyw") + '"'
    $s.WorkingDirectory = $Dir
    $s.Description = "print-render Studio"
    $s.Save()
}
Write-Host "Installiert nach $Dir. Start: Verknüpfung 'print-render Studio' auf dem Desktop."
