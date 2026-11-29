# 读取开发进程记录，核对命令行归属后停止本项目的前后端及后台进程。
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding
$workspaceRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$recordPath = Join-Path $workspaceRoot 'artifacts\dev-processes.json'
$venvPython = Join-Path $workspaceRoot 'backend\venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $recordPath)) { Write-Output '没有本脚本保存的开发进程。'; exit 0 }
$records = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
# 递归停止调用者已确认归属的进程树；targetProcessId 必须来自下方的命令行归属检查，不能仅凭记录中的 PID 调用。
function Stop-OwnedTree([int]$targetProcessId) {
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $targetProcessId" -ErrorAction SilentlyContinue
    foreach ($child in $children) { Stop-OwnedTree $child.ProcessId }
    Stop-Process -Id $targetProcessId -ErrorAction SilentlyContinue
}
foreach ($record in $records) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $($record.pid)" -ErrorAction SilentlyContinue
    if (-not $process) { continue }
    # 防止 PID 复用导致停止其他程序，只匹配本项目开发命令。
    $isOurs = ($record.name -eq 'api' -and $process.CommandLine -like ('*' + $venvPython + '*-m uvicorn*18001*')) -or ($record.name -eq 'web' -and $process.CommandLine -like ('*' + $workspaceRoot + '*vite.js*15174*')) -or ($record.name -eq 'memory-worker' -and $process.CommandLine -like ('*' + $venvPython + '*-m app.workers.memory_worker*')) -or ($record.name -eq 'agent-worker' -and $process.CommandLine -like ('*' + $venvPython + '*-m app.workers.agent_worker*'))
    $isOurs = $isOurs -or ($record.name -eq 'rag-worker' -and $process.CommandLine -like ('*' + $venvPython + '*-m app.workers.rag_worker*'))
    $isOurs = $isOurs -or ($record.name -eq 'evaluation-worker' -and $process.CommandLine -like ('*' + $venvPython + '*-m app.workers.evaluation_worker*'))
    if (-not $isOurs) { Write-Output "跳过无法确认归属的进程 $($record.pid)"; continue }
    Stop-OwnedTree $record.pid
}
Remove-Item -LiteralPath $recordPath
Write-Output '开发进程已停止；基础设施与持久化数据保留。'
