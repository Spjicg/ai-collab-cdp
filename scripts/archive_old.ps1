param(
    [string]$RootDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "workspace"),
    [int]$Days = 30,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $RootDir)) {
    Write-Output "Workspace directory not found: $RootDir"
    exit 0
}

$ArchiveRoot = Join-Path $RootDir "_Archive"
$LogDir = Join-Path $RootDir "_scripts"
$LogFile = Join-Path $LogDir "archive.log"
$CutoffDate = (Get-Date).Date.AddDays(-$Days)

if (-not $DryRun) {
    if (-not (Test-Path $ArchiveRoot)) { New-Item -ItemType Directory -Path $ArchiveRoot -Force | Out-Null }
    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
}

$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
$MovedCount = 0

function Write-Log {
    param([string]$Message)
    $Line = "[$Timestamp] $Message"
    Write-Output $Line
    if (-not $DryRun) {
        Add-Content -Path $LogFile -Value $Line -Encoding UTF8
    }
}

$ProjectDirs = Get-ChildItem -Path $RootDir -Directory | Where-Object { -not $_.Name.StartsWith("_") }

foreach ($Project in $ProjectDirs) {
    $DateDirs = Get-ChildItem -Path $Project.FullName -Directory | Where-Object { $_.Name -match '^\d{4}-\d{2}-\d{2}$' }

    foreach ($DateDir in $DateDirs) {
        $ParsedDate = [datetime]::MinValue
        $Valid = [datetime]::TryParseExact(
            $DateDir.Name,
            "yyyy-MM-dd",
            [System.Globalization.CultureInfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None,
            [ref]$ParsedDate
        )

        if ($Valid -and $ParsedDate -lt $CutoffDate) {
            $DestProjectDir = Join-Path $ArchiveRoot $Project.Name
            $DestDateDir = Join-Path $DestProjectDir $DateDir.Name

            if ($DryRun) {
                Write-Log "[DRY-RUN] Would move '$($DateDir.FullName)' -> '$DestDateDir'"
            }
            else {
                if (-not (Test-Path $DestProjectDir)) {
                    New-Item -ItemType Directory -Path $DestProjectDir -Force | Out-Null
                }
                if (Test-Path $DestDateDir) {
                    Get-ChildItem -Path $DateDir.FullName -Force | Move-Item -Destination $DestDateDir -Force
                    Remove-Item -Path $DateDir.FullName -Force -Recurse
                }
                else {
                    Move-Item -Path $DateDir.FullName -Destination $DestDateDir -Force
                }
                Write-Log "Moved '$($DateDir.FullName)' -> '$DestDateDir'"
            }
            $MovedCount++
        }
    }
}

if ($MovedCount -eq 0) {
    Write-Log "Checked '$RootDir': no date folders older than $Days days (cutoff: $($CutoffDate.ToString('yyyy-MM-dd')))."
}
else {
    Write-Log "Completed: processed $MovedCount folder(s) older than $Days days."
}
