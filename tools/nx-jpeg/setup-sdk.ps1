$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'backend'
if (Test-Path $target) { throw 'backend already exists. Nothing changed.' }
$uri = 'https://github.com/PkmX/nkfl-rs/releases/download/v0.0.0-20260614/nkfl-x86_64-pc-windows-gnu.zip'
Write-Host 'Downloads the pinned nkfl-rs release including proprietary Nikon SDK components.'
Write-Host 'Upstream release and license: https://github.com/PkmX/nkfl-rs/releases/tag/v0.0.0-20260614'
if ((Read-Host 'Type DOWNLOAD to proceed') -cne 'DOWNLOAD') { return }
$tmp = Join-Path $PSScriptRoot ('.setup-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $zip = Join-Path $tmp 'release.zip'
    Invoke-WebRequest -Uri $uri -OutFile $zip -UseBasicParsing
    if ((Get-FileHash $zip -Algorithm SHA256).Hash -ne '42d540eb1a3d192205c711083954b57ba585678f0067921be453beb8d669b100') { throw 'Unexpected ZIP checksum' }
    $stage = Join-Path $tmp 'renderer'
    Expand-Archive -LiteralPath $zip -DestinationPath $stage
    foreach ($file in @('nkfl-cli.exe','NkImgSDK.dll','prm.bin','LICENSE.nikon.txt')) {
        if (-not (Test-Path (Join-Path $stage $file) -PathType Leaf)) { throw "Missing $file" }
    }
    [IO.Directory]::Move($stage,$target)
    Write-Host 'Ready. Read backend/LICENSE.nikon.txt before using the renderer.'
} finally { Remove-Item -LiteralPath $tmp -Recurse -Force }
