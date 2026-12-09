$ErrorActionPreference = "SilentlyContinue"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonw = "C:\Users\YourUser\AppData\Local\Programs\Python\Python312\pythonw.exe"
if (-not (Test-Path $pythonw)) {
    $pythonw = "C:\Users\YourUser\AppData\Local\Programs\Python\Python312\python.exe"
}

# 1. Ensure Ollama GPU service is running
if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) {
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 2
}

# 2. Ensure Tailscale Serve proxy on port 8899 -> 127.0.0.1:8899
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    & tailscale serve --bg --http=8899 http://127.0.0.1:8899 2>$null | Out-Null
}

# 3. Start FRIDAY server.py silently if 127.0.0.1:8899 is not already active
$alreadyUp = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8899 -State Listen -ErrorAction SilentlyContinue
if (-not $alreadyUp) {
    Start-Process -FilePath $pythonw -ArgumentList "`"$scriptDir\server.py`"" -WorkingDirectory $scriptDir -WindowStyle Hidden
}
