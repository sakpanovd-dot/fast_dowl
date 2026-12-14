# Сборка dist\host.exe (расширение встраивается внутрь).
# Запуск:  powershell -ExecutionPolicy Bypass -File .\build.ps1
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$venv = Join-Path $root '.venv-build'

$py = $env:FASTDOWL_PYTHON
if (-not $py) {
    $py = (Get-Command py -ErrorAction SilentlyContinue) | ForEach-Object { 'py' }
    if (-not $py) { $py = 'python' }
}

if (-not (Test-Path "$venv\Scripts\python.exe")) {
    Write-Host 'Создаю venv для сборки...'
    if ($py -eq 'py') { & py -3 -m venv $venv } else { & $py -m venv $venv }
}
$vpy = "$venv\Scripts\python.exe"
& $vpy -m pip install --quiet --upgrade pip pyinstaller
if ($LASTEXITCODE) { throw 'pip install failed' }

& $vpy "$root\tools\make_icons.py" "$root\extension\icons" "$root\host\icon.ico"
if ($LASTEXITCODE) { throw 'make_icons failed' }

Push-Location $root
try {
    & $vpy -m PyInstaller --noconfirm --clean --onefile --console `
        --name host `
        --icon "$root\host\icon.ico" `
        --add-data "$root\extension;extension" `
        --distpath "$root\out" `
        --workpath "$root\build" `
        --specpath "$root\build" `
        "$root\host\host.py"
    if ($LASTEXITCODE) { throw 'PyInstaller failed' }
} finally { Pop-Location }

Write-Host "`nГотово: $root\out\host.exe"
