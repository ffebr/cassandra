param(
    [ValidateSet('all', 'setup', 'check', 'erasure', 'stop')]
    [string]$Action = 'all'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force -Path results | Out-Null

    function Invoke-Compose {
        param([string[]]$DockerArgs, [string]$LogName)
        if ($LogName) {
            & docker compose @DockerArgs 2>&1 | Tee-Object -FilePath (Join-Path results $LogName)
        } else {
            & docker compose @DockerArgs
        }
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose $($DockerArgs -join ' ') failed: $LASTEXITCODE"
        }
    }

    if ($Action -eq 'stop') {
        Invoke-Compose -DockerArgs @('down')
        return
    }

    if ($Action -in @('all', 'setup')) {
        # worker/helper имеют один image tag. Собираем его один раз, без гонки BuildKit.
        Invoke-Compose -DockerArgs @('build', 'worker', 'api') -LogName 'build.txt'
        Invoke-Compose -DockerArgs @('up', '-d', 'minio', 'worker', 'cold', 'api')
        Invoke-Compose -DockerArgs @('run', '--rm', 'helper', 'reset') -LogName 'reset.txt'
        Invoke-Compose -DockerArgs @('run', '--rm', '--entrypoint', 'python3', 'helper', '/app/setup_storage.py') -LogName 'setup.txt'
    }

    if ($Action -in @('all', 'erasure')) {
        Invoke-Compose -DockerArgs @('run', '--rm', '--entrypoint', 'python3', 'helper', '/app/erasure_verified.py') -LogName 'erasure-verified.txt'
    }

    if ($Action -in @('all', 'check')) {
        Invoke-Compose -DockerArgs @('run', '--rm', '--entrypoint', 'python3', 'helper', '/app/check_homework.py') -LogName 'check.txt'
        Invoke-Compose -DockerArgs @('run', '--rm', '--entrypoint', 'python3', 'helper', '/app/check_extra.py') -LogName 'extra.txt'
        $testVolume = "$($PSScriptRoot.Replace('\', '/'))/tests:/tests:ro"
        Invoke-Compose -DockerArgs @('run', '--rm', '--no-deps', '-v', $testVolume, '--entrypoint', 'python', 'api', '-m', 'unittest', 'discover', '-s', '/tests', '-v') -LogName 'pagination.txt'
        Invoke-Compose -DockerArgs @('exec', 'worker', 'mc', 'admin', 'info', 'local') -LogName 'minio-info.txt'
        Invoke-Compose -DockerArgs @('exec', 'worker', 'mc', 'event', 'list', 'local/docvault') -LogName 'events.txt'
        Invoke-Compose -DockerArgs @('exec', 'worker', 'mc', 'ilm', 'export', 'local/docvault') -LogName 'lifecycle.txt'
        Invoke-Compose -DockerArgs @('exec', 'worker', 'mc', 'ilm', 'tier', 'ls', 'local') -LogName 'tiers.txt'
        Write-Host 'Criteria 1-9 checked. Criterion 10 (S3 Select + demonstration) excluded.'
    }
} finally {
    Pop-Location
}
