# Install only from a reviewed, committed version. The scheduled interpreter runs the pinned archive.
[CmdletBinding()]
param([switch]$Update)

$ErrorActionPreference = 'Stop'
$taskName = 'Microfluidics_CCGP_Public_Sync'
Set-Location -LiteralPath $PSScriptRoot
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and (-not $Update -or $existing.State -eq 'Running')) {
    throw 'Task exists. Review the installed task and use -Update only while it is idle.'
}

$git = (Get-Command git.exe -CommandType Application | Select-Object -First 1).Source
if (-not (Test-Path -LiteralPath $git -PathType Leaf)) { throw 'No Git executable found.' }
& $git --version | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Could not start Git.' }
$python = & uv run --offline --no-project python -I -B -c 'import sys;print(sys.executable)'
if ($LASTEXITCODE -ne 0) { throw 'A local Python 3.11+ runtime is required.' }
$pythonw = Join-Path (Split-Path -Parent $python) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) { throw 'pythonw.exe not found.' }

$archive = @'
import pathlib, subprocess, sys, zipfile
def git(*args):
    return subprocess.check_output([sys.argv[1], *args])
files = ('ccgp_sync.py', 'alerts.py', 'fetcher.py', 'source_limits.py', 'project_sources.py')
head = git('rev-parse', 'HEAD').decode().strip()
git('diff', '--quiet', head, '--', *files, 'install_ccgp_task.ps1')
folder = pathlib.Path(git('rev-parse', '--git-dir').decode().strip()) / 'ccgp-task'
folder.mkdir(exist_ok=True)
archive = folder / (head + '.pyz')
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as package:
    for name in files:
        package.writestr('__main__.py' if name == 'ccgp_sync.py' else name, git('show', head + ':' + name))
print(archive)
'@ | & $python -I -B - $git
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $archive -PathType Leaf)) {
    throw 'Could not prepare the committed program.'
}

$archive = (Resolve-Path -LiteralPath $archive).Path
& $python -I -B $archive --help | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The pinned program failed its startup test.' }
$action = New-ScheduledTaskAction -Execute $pythonw -WorkingDirectory $PSScriptRoot -Argument (
    '-I -B "{0}" --publish --git "{1}"' -f $archive,$git)
if (-not $action.Arguments.Contains(('--git "{0}"' -f $git))) { throw 'Unexpected task command line.' }
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$triggers = @(
    New-ScheduledTaskTrigger -Daily -At '10:20'
    New-ScheduledTaskTrigger -Daily -At '16:20'
)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -RunOnlyIfNetworkAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 25) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Trigger $triggers -Settings $settings -Force:$Update -Description 'Sync public procurement notices to main using a pinned local program.' | Select-Object TaskName,State
