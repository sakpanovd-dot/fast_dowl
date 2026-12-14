# Выпуск новой версии Fast Dowl.
#
#   1. Поднять "version" в extension\manifest.json (например 1.1.0 -> 1.2.0) и закоммитить.
#   2. powershell -ExecutionPolicy Bypass -File .\release.ps1
#
# Скрипт собирает out\host.exe, подписывает update.json ключом keys\update_signing.pem,
# ставит git-тег и публикует релиз на GitHub. У всех пользователей host.exe сам обновится
# в течение суток (при следующем открытии расширения).
#
#   -DryRun  только собрать и подписать (без git и GitHub) — для проверки.
param([switch]$DryRun)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$repo = 'sakpanovd-dot/fast_dowl'
$key = Join-Path $root 'keys\update_signing.pem'

$ver = (Get-Content (Join-Path $root 'extension\manifest.json') -Raw | ConvertFrom-Json).version
$tag = "v$ver"
Write-Host "=== Fast Dowl $ver ==="

if (-not (Test-Path $key)) { throw "Нет ключа подписи $key. Без него выпустить обновление нельзя." }

$openssl = (Get-Command openssl -ErrorAction SilentlyContinue).Source
if (-not $openssl) { $openssl = 'C:\Program Files\Git\usr\bin\openssl.exe' }
if (-not (Test-Path $openssl)) { throw 'Не найден openssl (ставится вместе с Git for Windows).' }

if (-not $DryRun) {
    if (git -C $root status --porcelain) { throw 'Есть незакоммиченные изменения. Сначала закоммитьте их.' }
    git -C $root fetch --tags --quiet
    if (git -C $root tag --list $tag) { throw "Тег $tag уже существует. Поднимите version в extension\manifest.json." }
}

& (Join-Path $root 'build.ps1')
if ($LASTEXITCODE) { throw 'Сборка не удалась' }

$exe = Join-Path $root 'out\host.exe'
$meta = [ordered]@{
    version = $ver
    url     = "https://github.com/$repo/releases/download/$tag/host.exe"
    sha256  = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
    size    = (Get-Item $exe).Length
}
$json = $meta | ConvertTo-Json -Compress
$metaPath = Join-Path $root 'out\update.json'
[IO.File]::WriteAllText($metaPath, $json, (New-Object Text.UTF8Encoding $false))
& $openssl dgst -sha256 -sign $key -out "$metaPath.sig" $metaPath
if ($LASTEXITCODE) { throw 'Не удалось подписать update.json' }
Write-Host "update.json: $json"

if ($DryRun) { Write-Host "`nDryRun: файлы в $root\out, на GitHub ничего не отправлено."; return }

git -C $root tag -a $tag -m "Fast Dowl $ver"
git -C $root push origin HEAD
git -C $root push origin $tag
gh release create $tag $exe $metaPath "$metaPath.sig" --repo $repo --title "Fast Dowl $ver" --latest `
    --notes "Скачайте **host.exe**, положите в постоянную папку (например C:\FastDowl) и запустите двойным щелчком. Уже установленные копии обновятся сами."
if ($LASTEXITCODE) { throw 'gh release create не удался' }
Write-Host "`nОпубликовано: https://github.com/$repo/releases/tag/$tag"
