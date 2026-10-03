# Start the BETA labelling stack (backend :8001, frontend :3001) in its own windows.
#
#   pwsh -File E:\ghostnet-beta-learning\Start-Beta.ps1
#
# Uses the live checkout's backend venv and node_modules (the worktree has
# neither), and the worktree's gitignored .env files, which point at the
# ghostnet_beta database -- never the live one. Skips a server whose port is
# already listening, so running it twice is harmless.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$python = "E:\ghostnet-docker-demo\app\backend\.venv\Scripts\python.exe"

function Test-Port([int]$port) {
    [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

if (Test-Port 8001) {
    Write-Host "backend  :8001 already running"
} else {
    Start-Process pwsh -WorkingDirectory "$root\app\backend" -ArgumentList @(
        "-NoExit", "-Command",
        "`$env:GHOSTNET_SKIP_WARMUP='1'; & '$python' -m uvicorn app.main:app --host 127.0.0.1 --port 8001"
    )
    Write-Host "backend  :8001 starting (new window)"
}

if (Test-Port 3001) {
    Write-Host "frontend :3001 already running"
} else {
    Start-Process pwsh -WorkingDirectory "$root\app\frontend" -ArgumentList @("-NoExit", "-Command", "npx next dev -p 3001")
    Write-Host "frontend :3001 starting (new window)"
}

Write-Host "open http://127.0.0.1:3001/app/labelling  (operator / operator123)"
