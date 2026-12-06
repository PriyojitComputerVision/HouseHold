<#
.SYNOPSIS
  Copy the values from your local .env into GitHub Actions secrets (without printing them).

.DESCRIPTION
  Needs the GitHub CLI, signed in once:  gh auth login
  Run from the project folder:            .\scripts\set-github-secrets.ps1
  Only keys that have a value are sent. Comment lines and empty values are skipped.
  Use -Only to send selected keys, e.g.  -Only DATABASE_URL,SECRET_KEY
#>
param(
  [string]$EnvFile = ".env",
  [string]$Repo = "PriyojitComputerVision/HouseHold",
  [string[]]$Only = @()
)
$ErrorActionPreference = "Stop"
if (-not (Get-Command gh -ErrorAction SilentlyContinue)) { throw "GitHub CLI 'gh' is not installed: https://cli.github.com" }
gh auth status *> $null
if ($LASTEXITCODE -ne 0) { throw "Run 'gh auth login' first." }
if (-not (Test-Path $EnvFile)) { throw "$EnvFile not found" }

$count = 0
foreach ($line in Get-Content $EnvFile) {
  if ($line -match '^\s*#' -or $line -notmatch '^\s*([A-Z0-9_]+)\s*=\s*(.*)$') { continue }
  $name = $Matches[1]
  $value = $Matches[2].Trim().Trim('"').Trim("'")
  if (-not $value) { continue }
  if ($Only.Count -and $Only -notcontains $name) { continue }
  $value | gh secret set $name --repo $Repo --body - | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "Failed to set $name" }
  Write-Host "set $name"
  $count++
}
Write-Host "$count secret(s) stored in $Repo (values were not printed)."
