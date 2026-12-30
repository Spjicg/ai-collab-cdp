param(
    [string]$WorkspaceDir = (Join-Path $PSScriptRoot "workspace"),
    [switch]$InstallAntigravity
)

$ErrorActionPreference = "Stop"

Write-Host "=== AI-Collab CDP Setup ===" -ForegroundColor Cyan

# 1. Create workspace folders
foreach ($sub in @($WorkspaceDir, (Join-Path $WorkspaceDir "_Archive"), (Join-Path $WorkspaceDir "_scripts"), (Join-Path $WorkspaceDir "_templates"))) {
    if (-not (Test-Path $sub)) {
        New-Item -ItemType Directory -Path $sub -Force | Out-Null
    }
}
Copy-Item (Join-Path $PSScriptRoot "templates\decisions-template.md") (Join-Path $WorkspaceDir "_templates\decisions-template.md") -Force

# 2. Setup Python virtual environment
$VenvDir = Join-Path $PSScriptRoot ".venv"
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$ReqFile = Join-Path $PSScriptRoot "requirements.txt"

if (Get-Command uv -ErrorAction SilentlyContinue) {
    if (-not (Test-Path $PythonExe)) {
        uv venv $VenvDir
    }
    uv pip install --python $PythonExe -r $ReqFile
}
elseif (Get-Command python -ErrorAction SilentlyContinue) {
    if (-not (Test-Path $PythonExe)) {
        python -m venv $VenvDir
    }
    & $PythonExe -m pip install -r $ReqFile
}
else {
    throw "Neither 'uv' nor 'python' was found in PATH. Please install Python 3.10+ first."
}

# 3. Optional Antigravity Rule & Skill installation
if ($InstallAntigravity) {
    $AgyConfig = Join-Path $env:USERPROFILE ".gemini\config"
    $RulesDest = Join-Path $AgyConfig "rules"
    $SkillDest = Join-Path $AgyConfig "skills\ai-collab"
    $ScriptsDir = Join-Path $PSScriptRoot "scripts"

    New-Item -ItemType Directory -Path $RulesDest, (Join-Path $SkillDest "references") -Force | Out-Null

    $ruleSrc = Get-Content (Join-Path $PSScriptRoot "integrations\antigravity\rules\ai-collab-handoff.md") -Raw -Encoding UTF8
    $ruleOut = $ruleSrc.Replace("<AI_COLLAB_DIR>", $WorkspaceDir)
    Set-Content -Path (Join-Path $RulesDest "ai-collab-handoff.md") -Value $ruleOut -Encoding UTF8

    $skillSrc = Get-Content (Join-Path $PSScriptRoot "integrations\antigravity\skills\ai-collab\SKILL.md") -Raw -Encoding UTF8
    $skillOut = $skillSrc.Replace("<AI_COLLAB_DIR>", $WorkspaceDir).Replace("<PYTHON_EXE>", $PythonExe).Replace("<SCRIPTS_DIR>", $ScriptsDir)
    Set-Content -Path (Join-Path $SkillDest "SKILL.md") -Value $skillOut -Encoding UTF8

    Copy-Item (Join-Path $PSScriptRoot "integrations\antigravity\skills\ai-collab\references\templates.md") (Join-Path $SkillDest "references\templates.md") -Force
    Write-Host "Installed Antigravity Rule & Skill into $AgyConfig" -ForegroundColor Green
}

Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "Workspace: $WorkspaceDir"
Write-Host "Python:    $PythonExe"
Write-Host "Next: run scripts\start_chrome.bat and sign in to Gemini / NotebookLM once."
