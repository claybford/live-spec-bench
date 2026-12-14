$ErrorActionPreference = 'Stop'
$homeDir = 'C:\lspec-bench\home\canary'
New-Item -ItemType Directory -Force -Path $homeDir, "$homeDir\AppData\Roaming", "$homeDir\AppData\Local" | Out-Null
$env:USERPROFILE = $homeDir
$env:HOME = $homeDir
$env:APPDATA = "$homeDir\AppData\Roaming"
$env:LOCALAPPDATA = "$homeDir\AppData\Local"
$env:OPENCODE_CONFIG_CONTENT = Get-Content -Raw 'C:\lspec-bench\oc-oper.json'
Set-Location 'C:\lspec-bench\canary-repo'
$start = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
& 'C:\lspec-bench\opencode\opencode.exe' run --standalone --format json -m 'fireworks-ai/accounts/fireworks/models/deepseek-v4p1-flash-1017#high' 'Reply with exactly READY.' | Set-Content -Path 'C:\lspec-bench\canary.jsonl' -Encoding UTF8
$rc = $LASTEXITCODE
$end = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
Set-Content -Path 'C:\lspec-bench\canary.stamp' -Value "rc=$rc start=$start end=$end" -Encoding ASCII
exit $rc
