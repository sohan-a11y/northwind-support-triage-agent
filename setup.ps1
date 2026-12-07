# One-time setup for Windows PowerShell. Safe to re-run.
#   .\setup.ps1
# If scripts are blocked: Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
# Creates .venv, installs dependencies, creates .env from .env.example and asks for
# the API key (input hidden). The key is written only to .env, which git ignores.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Test-Py([string[]]$cmd) {
    try {
        $exe = $cmd[0]; $rest = @(); if ($cmd.Length -gt 1) { $rest = $cmd[1..($cmd.Length - 1)] }
        & $exe @rest -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch { return $false }
}

$py = $null
foreach ($c in @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("python"), @("python3"))) {
    if (Test-Py $c) { $py = $c; break }
}
if (-not $py) { throw "Python 3.11 or newer is required (https://www.python.org/downloads/)." }

if (-not (Test-Path ".venv")) {
    $exe = $py[0]; $rest = @(); if ($py.Length -gt 1) { $rest = $py[1..($py.Length - 1)] }
    & $exe @rest -m venv .venv
}
$vpy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
& $vpy -m pip install --quiet --upgrade pip
& $vpy -m pip install -r requirements-dev.txt

if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }

# A Windows variable overrides .env: warn about it (and offer the fix).
foreach ($scope in @("Process", "User", "Machine")) {
    $v = [Environment]::GetEnvironmentVariable("LLM_API_KEY", $scope)
    if ($v) {
        Write-Warning "LLM_API_KEY is set as a $scope environment variable and overrides .env."
        if ($scope -eq "User") { Write-Warning "Remove it with: [Environment]::SetEnvironmentVariable('LLM_API_KEY',`$null,'User') and open a new window." }
        if ($scope -eq "Process") { Write-Warning "Remove it for this window with: Remove-Item Env:LLM_API_KEY" }
    }
}

$envText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot ".env"))
$m = [regex]::Match($envText, "(?m)^LLM_API_KEY=(.*)$")
if (-not $m.Success -or -not $m.Groups[1].Value.Trim()) {
    $sec = Read-Host "Paste your LLM API key (input hidden, press Enter to skip)" -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
    try { $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
    $key = $key.Trim()
    if ($key) {
        $lines = [IO.File]::ReadAllLines((Join-Path $PSScriptRoot ".env")) | ForEach-Object {
            if ($_ -match "^LLM_API_KEY=") { "LLM_API_KEY=" + $key } else { $_ }
        }
        [IO.File]::WriteAllLines((Join-Path $PSScriptRoot ".env"), [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
        Write-Host "Saved to .env"
    }
}

& $vpy -c "import hashlib; from triage.config import Settings; s=Settings(); fp=hashlib.sha256(s.api_key.encode()).hexdigest()[:8] if s.api_key else '-'; print(f'key length: {len(s.api_key)}  fingerprint: {fp}  model: {s.primary_model}  base url: {s.base_url}')"

Write-Host ""
Write-Host "Next:"
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  pytest -q"
Write-Host "  python run.py --input data\tickets.json --samples 1 --no-cache"
