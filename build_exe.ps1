# Build the online-bootstrap EXE with a bundled Python runtime.
# Keep this file ASCII-only for Windows PowerShell 5 compatibility.
param([switch]$NoInstall, [string]$Version = "2026.12.19.1")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$projectRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
Set-Location -LiteralPath $projectRoot
$py = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) { throw "Create a Python 3.11 .venv first." }
if ($Version -notmatch '^\d{1,4}\.\d{1,4}\.\d{1,4}\.\d{1,4}$') { throw "Version must have four numeric components." }

$packaging = Join-Path $projectRoot "packaging"
New-Item -ItemType Directory -Force -Path $packaging | Out-Null
$zip = Join-Path $packaging "python-3.11.9-embed-amd64.zip"
if (-not (Test-Path -LiteralPath $zip)) {
    Write-Host "[build] downloading official portable Python 3.11.9 ..."
    Invoke-WebRequest -Uri "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip" -OutFile "$zip.download" -UseBasicParsing
    Move-Item -LiteralPath "$zip.download" -Destination $zip
}
& $py -c "import sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); assert z.testzip() is None; assert {'python.exe','python311.dll','python311.zip','LICENSE.txt'} <= set(z.namelist())" $zip
if ($LASTEXITCODE -ne 0) { throw "Portable Python archive validation failed." }

$bootstrap = Join-Path $packaging "bootstrap"
if (-not (Test-Path -LiteralPath (Join-Path $bootstrap "pip"))) {
    & $py -m pip install --target $bootstrap --no-warn-script-location pip setuptools wheel
    if ($LASTEXITCODE -ne 0) { throw "pip bootstrap installation failed." }
}

# Use the launcher's explicit allowlist, never local settings or model caches.
$fileJson = & $py -c "import json,launcher; print(json.dumps(launcher.SOURCE_FILES))"
if ($LASTEXITCODE -ne 0) { throw "Could not read launcher source manifest." }
$files = $fileJson | ConvertFrom-Json
$app = [IO.Path]::GetFullPath((Join-Path $packaging "app"))
if (-not $app.StartsWith($projectRoot + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw "Unsafe payload path." }
if (Test-Path -LiteralPath $app) { Remove-Item -LiteralPath $app -Recurse -Force }
New-Item -ItemType Directory -Path $app | Out-Null
foreach ($file in $files) {
    $source = Join-Path $projectRoot $file
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing payload file: $file" }
    Copy-Item -LiteralPath $source -Destination (Join-Path $app $file)
}

if (-not $NoInstall) {
    & $py -m pip install "pyinstaller==6.22.3"
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller installation failed." }
}

$versionTuple = $Version.Replace('.', ', ')
$versionFile = Join-Path $packaging "version_info.txt"
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($versionTuple), prodvers=($versionTuple), mask=0x3f,
                   flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
    StringStruct('CompanyName', 'Neonration'),
    StringStruct('FileDescription', 'DeltaForceScript Launcher'),
    StringStruct('FileVersion', '$Version'),
    StringStruct('ProductName', 'DeltaForceScript'),
    StringStruct('ProductVersion', '$Version'),
    StringStruct('OriginalFilename', 'DeltaForceScript.exe')
  ])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])]
)
"@ | Set-Content -LiteralPath $versionFile -Encoding ASCII

$exe = Join-Path $projectRoot "dist\DeltaForceScript.exe"
if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe -Force }
& $py -m PyInstaller --noconfirm --clean --onefile --console --name DeltaForceScript `
    --version-file $versionFile `
    --add-data "$zip;payload" `
    --add-data "$bootstrap;payload\bootstrap" `
    --add-data "$app;payload\app" `
    launcher.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw "Build output is missing." }
Write-Host ("[build] done: {0} ({1} MB)" -f $exe, [math]::Round((Get-Item -LiteralPath $exe).Length / 1MB, 1))
Get-FileHash -LiteralPath $exe -Algorithm SHA256
