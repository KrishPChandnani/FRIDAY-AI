$python = "C:\Users\YourUser\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $python)) { $python = "python" }
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$tailscaleUrl = "http://YOUR-LAPTOP.tailnet.ts.net:8899/"

Write-Host "=== F.R.I.D.A.Y. AI SERVER (GPU + READ-ONLY FILES + TELEGRAM) ===" -ForegroundColor Cyan

# Ensure Ollama is running
if (-not (Get-Process ollama -ErrorAction SilentlyContinue)) {
    Write-Host "Starting Ollama GPU backend..." -ForegroundColor Cyan
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}

# Ensure Tailscale Serve proxy is active on port 8899
if (Get-Command tailscale -ErrorAction SilentlyContinue) {
    Write-Host "Enabling Tailscale Serve proxy ($tailscaleUrl)..." -ForegroundColor Cyan
    & tailscale serve --bg --http=8899 http://127.0.0.1:8899 2>$null | Out-Null
}

Write-Host "`nStarting F.R.I.D.A.Y. on 127.0.0.1:8899 (Tailscale: $tailscaleUrl)" -ForegroundColor Green
Write-Host "Keep this window open (Ctrl+C to stop).`n" -ForegroundColor Yellow

& $python "$scriptDir\server.py"
