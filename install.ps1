# AIPlus CLI - script cai dat 1 lenh (Windows PowerShell)
# Cach dung sau khi repo da nam tren GitHub cua ban:
#   irm https://raw.githubusercontent.com/lamgameproz-sketch/aiplus-cli/main/install.ps1 | iex
# Hoac tai file nay ve va chay:
#   .\install.ps1
#   .\install.ps1 -RepoUrl https://github.com/USERNAME/aiplus-cli.git
param(
    [string]$RepoUrl = "https://github.com/lamgameproz-sketch/aiplus-cli.git",
    [string]$InstallDir = "$HOME\aiplus-cli"
)

$ErrorActionPreference = "Stop"

function Assert-Command($Name, $Hint) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        Write-Host "[LOI] Khong tim thay '$Name'. $Hint" -ForegroundColor Red
        exit 1
    }
}

Assert-Command "git" "Cai Git tai https://git-scm.com"
Assert-Command "python" "Cai Python >= 3.10 tai https://www.python.org"

if (Test-Path "$InstallDir\.git") {
    Write-Host "[AIPlus] Repo da co tai $InstallDir - dang cap nhat..."
    git -C $InstallDir pull --ff-only
} else {
    Write-Host "[AIPlus] Dang tai AIPlus CLI tu GitHub: $RepoUrl"
    git clone $RepoUrl $InstallDir
}

Write-Host "[AIPlus] Dang cai dat (pip install -e .)..."
python -m pip install --upgrade pip | Out-Null
python -m pip install -e $InstallDir

Write-Host ""
Write-Host "[OK] Da cai xong AIPlus CLI!" -ForegroundColor Green
python -c "import aiplus; print('Phien ban:', aiplus.__version__)"
Write-Host "Buoc tiep theo:"
Write-Host "  1. Dat token HF (Space private):  aiplus auth hf_xxxxxxxxxxxx"
Write-Host "  2. Kiem tra ket noi:               aiplus auth --check"
Write-Host "  3. Mo AIPlus CLI:                  aiplus"
