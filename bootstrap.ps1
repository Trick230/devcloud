# One command on a new Windows PC: git, PowerShell 7, Claude Code, devcloud, then `dc setup`.
#   irm https://raw.githubusercontent.com/Trick230/devcloud/main/bootstrap.ps1 | iex
#   & ./bootstrap.ps1 -Dir D:\Projects
# Optional env (iex takes no params): DC_DIR = folder for devcloud and the projects (default
# $HOME), DC_REPO = OWNER/REPO of devcloud (default Trick230/devcloud).
param([string]$Dir, [string]$Repo)
$oldEap = $ErrorActionPreference
$ErrorActionPreference = 'Stop'
if (-not $Dir) { $Dir = if ($env:DC_DIR) { $env:DC_DIR } else { $HOME } }
if (-not $Repo) { $Repo = if ($env:DC_REPO) { $env:DC_REPO } else { 'Trick230/devcloud' } }
$Dir = (New-Item -ItemType Directory -Force -Path $Dir).FullName

function Update-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Winget-Install($id) {
    winget install --id $id -e --source winget --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw "winget install $id failed ($LASTEXITCODE)" }
    Update-Path
}

try {
    if (Get-Command git -ErrorAction SilentlyContinue) { Write-Host 'git: present' }
    else { Write-Host 'git: installing'; Winget-Install 'Git.Git' }
    if (Get-Command pwsh -ErrorAction SilentlyContinue) { Write-Host 'PowerShell 7: present' }
    else { Write-Host 'PowerShell 7: installing'; Winget-Install 'Microsoft.PowerShell' }

    if (Get-Command claude -ErrorAction SilentlyContinue) { Write-Host 'claude: present' }
    else {
        Write-Host 'claude: installing'
        & ([scriptblock]::Create((irm https://claude.ai/install.ps1)))
        $bin = Join-Path $HOME '.local\bin'
        if (($env:Path -split ';') -notcontains $bin) { $env:Path += ";$bin" }
    }

    $dc = Join-Path $Dir 'devcloud'
    if (Test-Path (Join-Path $dc '.git')) {
        Write-Host "devcloud: updating $dc"
        git -C $dc pull --ff-only
    } else {
        Write-Host "devcloud: cloning into $dc"
        git clone "https://github.com/$Repo" $dc
    }
    if ($LASTEXITCODE -ne 0) { throw 'git failed' }

    if ([IO.Path]::GetFullPath($Dir).TrimEnd('\') -ne [IO.Path]::GetFullPath($HOME).TrimEnd('\')) {
        Write-Host "CLAUDE_PROJECTS_DIR=$Dir"
        [Environment]::SetEnvironmentVariable('CLAUDE_PROJECTS_DIR', $Dir, 'User')
        $env:CLAUDE_PROJECTS_DIR = $Dir
    }

    Write-Host 'dc setup'
    & (Join-Path $dc 'dc.cmd') setup
    if ($LASTEXITCODE -ne 0) { throw "dc setup failed ($LASTEXITCODE)" }

    $launchers = Join-Path $HOME '.claude\tools\launchers.ps1'
    if (Test-Path $launchers) {
        $prof = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'PowerShell\Microsoft.PowerShell_profile.ps1'
        if (-not ((Test-Path $prof) -and (Select-String -Path $prof -Pattern 'launchers.ps1' -Quiet))) {
            Write-Host "launchers: adding to $prof"
            New-Item -ItemType Directory -Force -Path (Split-Path $prof) | Out-Null
            Add-Content -Path $prof -Value "`n# Claude Code launchers (devcloud)`n. `"`$HOME\.claude\tools\launchers.ps1`""
        } else { Write-Host 'launchers: already in the profile' }
    }

    Write-Host 'Done. Open a new terminal and run claude (sign in once).'
} finally {
    $ErrorActionPreference = $oldEap
}
