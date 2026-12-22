# 准备本地依赖与基础设施，启动前端、API 和后台进程并保存开发进程记录。
param([switch]$SkipInstall, [switch]$SkipAppInstall, [string]$PythonExe = 'python')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$workspaceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$artifactPath = Join-Path $workspaceRoot 'artifacts'
$backendPath = Join-Path $workspaceRoot 'backend'
$venvPath = Join-Path $backendPath 'venv'
$venvPython = Join-Path $venvPath 'Scripts\python.exe'
New-Item -ItemType Directory -Path $artifactPath -Force | Out-Null
$started = @()
$previousFeishuMode = $env:HAIGONG_FEISHU_MODE
Push-Location $workspaceRoot
try {
    & $PythonExe run.py storage-check
    if ($LASTEXITCODE -ne 0) { throw 'Docker 数据位置核对失败，未初始化服务。' }
    & $PythonExe scripts/init_env.py
    if ($LASTEXITCODE -ne 0) { throw '环境配置生成失败' }
    if (-not ($SkipInstall -or $SkipAppInstall)) {
        if (-not (Test-Path -LiteralPath $venvPython)) {
            & $PythonExe -m venv $venvPath
            if ($LASTEXITCODE -ne 0) { throw 'venv 虚拟环境创建失败' }
        }
        & $venvPython -m pip install -r (Join-Path $backendPath 'requirements-dev.txt')
        if ($LASTEXITCODE -ne 0) { throw '后端依赖安装失败' }
        Push-Location (Join-Path $workspaceRoot 'frontend')
        try { npm ci --no-audit --no-fund; if ($LASTEXITCODE -ne 0) { throw '前端依赖安装失败' } } finally { Pop-Location }
    }
    if (-not (Test-Path -LiteralPath $venvPython)) { throw '请先不带 -SkipInstall 运行启动脚本，以创建 venv 并安装依赖。' }
    # 仅准备运行环境。飞书授权仍由成员在系统内发起。
    if (-not ($previousFeishuMode -or $env:HAIGONG_FEISHU_CLIENT_ID -or $env:HAIGONG_FEISHU_CLIENT_SECRET -or $env:HAIGONG_FEISHU_REDIRECT_URI)) {
        $env:HAIGONG_FEISHU_MODE = 'cli'
    }
    if ($env:HAIGONG_FEISHU_MODE -eq 'cli') {
        $cliOptions = @()
        if ($SkipInstall) { $cliOptions += '--check' }
        & $venvPython (Join-Path $PSScriptRoot 'install_lark_cli.py') @cliOptions
        if ($LASTEXITCODE -ne 0) { throw '飞书 CLI 安装或完整性校验失败。若尚未安装，请运行 python scripts/install_lark_cli.py。' }
        $desktopHost = 'npipe:////./pipe/dockerDesktopLinuxEngine'
        $cliImage = 'python:3.11.11-slim'
        $imageId = docker --host $desktopHost image ls --quiet $cliImage
        if ($LASTEXITCODE -ne 0) { throw '请检查 Docker Desktop 的 Linux 引擎。' }
        if (-not $imageId) {
            if ($SkipInstall) { throw '飞书 CLI 缺少本地 Python 镜像。请运行 python run.py start --install。' }
            docker --host $desktopHost pull --platform linux/amd64 $cliImage
            if ($LASTEXITCODE -ne 0) { throw '飞书 CLI 的 Python 镜像准备失败。' }
        }
    }
    docker compose up -d --wait --wait-timeout 180
    if ($LASTEXITCODE -ne 0) { throw '基础设施启动失败，请检查 Docker Desktop' }
    Push-Location $backendPath
    try {
        & $venvPython -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) { throw '数据库迁移失败' }
        & $venvPython -m app.bootstrap
        if ($LASTEXITCODE -ne 0) { throw '初始化失败' }
    } finally { Pop-Location }
    foreach ($servicePort in @(18000, 15173)) {
        if (Get-NetTCPConnection -LocalPort $servicePort -State Listen -ErrorAction SilentlyContinue) {
            throw "端口 $servicePort 已被占用；请先确认现有进程，脚本不会停止其他服务。"
        }
    }
    $previousDesktopSetting = $env:LOCAL_DESKTOP_ENABLED
    try {
        $env:LOCAL_DESKTOP_ENABLED = 'true'
        $api = Start-Process -FilePath $venvPython -ArgumentList @('-m','uvicorn','app.main:app','--host','127.0.0.1','--port','18000','--no-proxy-headers') -WorkingDirectory $backendPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'api.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'api.stderr.log') -PassThru
    } finally {
        $env:LOCAL_DESKTOP_ENABLED = $previousDesktopSetting
    }
    $started += @{name='api';pid=$api.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $vitePath = Join-Path $workspaceRoot 'frontend\node_modules\vite\bin\vite.js'
    $viteArgument = '"' + $vitePath + '"'
    $web = Start-Process -FilePath (Get-Command node).Source -ArgumentList @($viteArgument,'--host','127.0.0.1','--port','15173','--strictPort') -WorkingDirectory (Join-Path $workspaceRoot 'frontend') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'web.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'web.stderr.log') -PassThru
    $started += @{name='web';pid=$web.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $worker = Start-Process -FilePath $venvPython -ArgumentList @('-m','app.workers.memory_worker') -WorkingDirectory $backendPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'memory-worker.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'memory-worker.stderr.log') -PassThru
    $started += @{name='memory-worker';pid=$worker.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $agentWorker = Start-Process -FilePath $venvPython -ArgumentList @('-m','app.workers.agent_worker') -WorkingDirectory $backendPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'agent-worker.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'agent-worker.stderr.log') -PassThru
    $started += @{name='agent-worker';pid=$agentWorker.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $ragWorker = Start-Process -FilePath $venvPython -ArgumentList @('-m','app.workers.rag_worker') -WorkingDirectory $backendPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'rag-worker.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'rag-worker.stderr.log') -PassThru
    $started += @{name='rag-worker';pid=$ragWorker.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $evaluationWorker = Start-Process -FilePath $venvPython -ArgumentList @('-m','app.workers.evaluation_worker') -WorkingDirectory $backendPath -WindowStyle Hidden -RedirectStandardOutput (Join-Path $artifactPath 'evaluation-worker.stdout.log') -RedirectStandardError (Join-Path $artifactPath 'evaluation-worker.stderr.log') -PassThru
    $started += @{name='evaluation-worker';pid=$evaluationWorker.Id}
    ConvertTo-Json -InputObject @($started) | Set-Content -LiteralPath (Join-Path $artifactPath 'dev-processes.json') -Encoding UTF8
    $ready = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        try {
            $apiResponse = Invoke-WebRequest -Uri 'http://127.0.0.1:18000/health/ready' -UseBasicParsing -TimeoutSec 2
            $webResponse = Invoke-WebRequest -Uri 'http://127.0.0.1:15173' -UseBasicParsing -TimeoutSec 2
            if ($apiResponse.StatusCode -eq 200 -and $webResponse.StatusCode -eq 200) { $ready = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $ready) { throw '服务尚未就绪，请检查 artifacts 下的进程日志' }
    Write-Output '工作台: http://127.0.0.1:15173'
    Write-Output 'API 文档: http://127.0.0.1:18000/docs'
    Write-Output '管理员账号 admin；密码请在本机 .env 的 BOOTSTRAP_ADMIN_PASSWORD 中查看。'
} catch {
    if ($started.Count -gt 0) {
        try { & (Join-Path $PSScriptRoot 'stop-dev.ps1') } catch { Write-Warning '启动回滚未完成，请运行 python run.py stop 检查。' }
    }
    throw
} finally {
    $env:HAIGONG_FEISHU_MODE = $previousFeishuMode
    Pop-Location
}
