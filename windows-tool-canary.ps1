$ErrorActionPreference = 'Stop'
$homeDir = 'C:\lspec-bench\home\toolcanary'
New-Item -ItemType Directory -Force -Path $homeDir, "$homeDir\AppData\Roaming", "$homeDir\AppData\Local" | Out-Null
$env:USERPROFILE = $homeDir
$env:HOME = $homeDir
$env:APPDATA = "$homeDir\AppData\Roaming"
$env:LOCALAPPDATA = "$homeDir\AppData\Local"
$env:PATH = 'C:\lspec-bench\bin;' + $env:PATH
$env:OPENCODE_CONFIG_CONTENT = Get-Content -Raw 'C:\lspec-bench\oc-oper.json'
Set-Location 'C:\lspec-bench\canary-repo'
$start = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
& 'C:\lspec-bench\opencode\opencode.exe' run --standalone --format json -m 'fireworks-ai/accounts/fireworks/models/deepseek-v4p1-flash-1017#high' 'Use the shell tool to run exactly these three commands: python3 --version; git --version; python --version. Then reply with the three output lines only.' | Set-Content -Path 'C:\lspec-bench\toolcanary.jsonl' -Encoding UTF8
$rc = $LASTEXITCODE
$end = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
Set-Content -Path 'C:\lspec-bench\toolcanary.stamp' -Value "rc=$rc start=$start end=$end" -Encoding ASCII
exit $rc
