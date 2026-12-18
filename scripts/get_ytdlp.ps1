# Baixa a versão mais recente do yt-dlp (em pasta, que abre mais rápido que o .exe único) para vendor\ytdlp\.
# Vai dentro do instalador.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # a barra de progresso deixa o download muito lento
$root = Split-Path -Parent $PSScriptRoot
$dest = Join-Path $root "vendor\ytdlp"
$zip = Join-Path $root "vendor\yt-dlp_win.zip"  # o Expand-Archive só aceita .zip
$url = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_win.zip"

New-Item -ItemType Directory -Force (Split-Path $dest) | Out-Null
Write-Host "Baixando $url"
Invoke-WebRequest $url -OutFile $zip -UseBasicParsing
if (Test-Path $dest) { Remove-Item -Recurse -Force $dest }
Expand-Archive $zip -DestinationPath $dest
Remove-Item $zip
$exe = Join-Path $dest "yt-dlp.exe"
if (-not (Test-Path (Join-Path $dest "_internal"))) { throw "yt-dlp_win.zip veio sem a pasta _internal." }
Write-Host "yt-dlp $(& $exe --version) em $dest"
