param(
    [switch]$Remove,
    [string]$TaskName = "JobAgentDailySweep",
    [string]$ProjectDir = "C:\Users\monkr\job-agent",
    [int]$MaxYoe = 2,
    [int]$MaxPrep = 3
)

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task '$TaskName'."
    exit 0
}

$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$ScriptPath = Join-Path $ProjectDir "daily_sweep.py"

if (-not (Test-Path $PythonExe)) {
    throw "Python venv not found at $PythonExe"
}
if (-not (Test-Path $ScriptPath)) {
    throw "daily_sweep.py not found at $ScriptPath"
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "$ScriptPath --max-yoe $MaxYoe --max-prep $MaxPrep" `
    -WorkingDirectory $ProjectDir

# 4x/day during India job-posting windows (catches fresh postings quickly without spamming APIs)
$Triggers = @(
    New-ScheduledTaskTrigger -Daily -At "08:30AM"
    New-ScheduledTaskTrigger -Daily -At "12:30PM"
    New-ScheduledTaskTrigger -Daily -At "04:30PM"
    New-ScheduledTaskTrigger -Daily -At "08:30PM"
)

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Triggers `
    -Settings $Settings `
    -Description "Runs job-agent email sync, mid-size India discovery sweep, Gmail Drafts, and todo_queue.csv 4x daily." `
    -Force | Out-Null

Write-Host "Registered scheduled task '$TaskName' (4x/day: 08:30, 12:30, 16:30, 20:30 IST)."
Write-Host "Test now: Start-ScheduledTask -TaskName $TaskName"
Write-Host "Remove:   .\scripts\setup_daily_sweep.ps1 -Remove"
