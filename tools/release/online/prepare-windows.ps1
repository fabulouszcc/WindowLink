param([Parameter(Mandatory=$true)][string]$Stage)
$ErrorActionPreference = 'Stop'
$runtime = Join-Path $Stage '.venv\Scripts'
$lockPath = Join-Path $PSScriptRoot 'windows-x64.json'
$lock = Get-Content -LiteralPath $lockPath -Encoding UTF8 -Raw | ConvertFrom-Json
$archive = Join-Path $Stage 'python-runtime.zip'
$curl = Join-Path $env:SystemRoot 'System32\curl.exe'
if (!(Test-Path $curl) -and (Test-Path "$env:SystemRoot\Sysnative\curl.exe")) {
    $curl = "$env:SystemRoot\Sysnative\curl.exe"
}
& $curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 20 --max-time 900 --output $archive $lock.runtime.url
if ($LASTEXITCODE) { throw "CPython download failed ($LASTEXITCODE)" }
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $lock.runtime.sha256) {
    throw 'CPython SHA-256 mismatch'
}
Expand-Archive -LiteralPath $archive -DestinationPath $runtime -Force
Remove-Item -LiteralPath $archive
$pathFile = Join-Path $runtime 'python314._pth'
@('python314.zip', '.', 'Lib\site-packages', '..\..', 'import site') | Set-Content -LiteralPath $pathFile -Encoding Ascii
$python = Join-Path $runtime 'python.exe'
& $python -I -B (Join-Path $PSScriptRoot 'install_wheels.py') $lockPath
if ($LASTEXITCODE) { throw "Wheel installation failed ($LASTEXITCODE)" }
& $python -E -s -B -c 'import av, win32gui, pythoncom, cryptography, zstandard; from PIL import Image; from PySide6 import QtWidgets'
if ($LASTEXITCODE) { throw 'Runtime import check failed' }
