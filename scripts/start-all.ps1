param(
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

# Windows 环境变量名不区分大小写，但部分启动器会同时注入 Path 与 PATH。
# Windows PowerShell 5.1 的 Start-Process 会把它们当成重复字典键并直接报错，
# 这正是批处理偶发“第一次启动失败”的根因。启动任何子进程前先合并为一个 Path。
$pathEntries = @(
    [Environment]::GetEnvironmentVariables().GetEnumerator() |
        Where-Object { [string]$_.Key -ieq "PATH" }
)
if ($pathEntries.Count -gt 1) {
    $canonicalPath = [string]$pathEntries[0].Value
    [Environment]::SetEnvironmentVariable("PATH", $null, "Process")
    [Environment]::SetEnvironmentVariable("Path", $canonicalPath, "Process")
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot "backend\.venv\Scripts\python.exe"
$nextCli = Join-Path $projectRoot "frontend\node_modules\next\dist\bin\next"
$dockerDesktop = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
$backendLogDirectory = Join-Path $projectRoot "var\logs\backend"
$frontendLogDirectory = Join-Path $projectRoot "var\logs\frontend"
$dockerLogDirectory = Join-Path $projectRoot "var\logs\docker"
$searchLogDirectory = Join-Path $projectRoot "var\logs\search-mcp"

function Test-TcpPort {
    param([int]$Port, [int]$TimeoutMilliseconds = 700)

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync("127.0.0.1", $Port)
        return $task.Wait($TimeoutMilliseconds) -and $client.Connected
    }
    catch {
        return $false
    }
    finally {
        $client.Dispose()
    }
}

function Get-ListeningProcessId {
    param([int]$Port)

    # Get-NetTCPConnection 在部分非管理员 PowerShell 中会直接“拒绝访问”。netstat
    # 不需要提升权限，且这里只读取精确监听端口的 PID，不用于任何文件操作。
    $pattern = "^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0|\[::1\]|\[::\]):$Port\s+.*LISTENING\s+(\d+)\s*$"
    foreach ($line in (& "$env:SystemRoot\System32\netstat.exe" -ano)) {
        if ($line -match $pattern) {
            return [int]$Matches[1]
        }
    }
    return $null
}

function Test-HttpEndpoint {
    param([string]$Uri)

    try {
        $response = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 3
        return $response.StatusCode -ge 200 -and $response.StatusCode -lt 400
    }
    catch {
        return $false
    }
}

function Test-Backend {
    try {
        $health = Invoke-RestMethod `
            -Uri "http://127.0.0.1:8000/api/v1/health/live" `
            -TimeoutSec 3
        $openapi = Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 5
        $requestSchema = $openapi.components.schemas.ScriptTitleSuggestionRequest
        $responseSchema = $openapi.components.schemas.ScriptTitleSuggestionResponse
        $paths = @($openapi.paths.PSObject.Properties.Name)
        return (
            $health.status -eq "ok" -and
            $null -ne $requestSchema.properties.project_id -and
            $null -ne $responseSchema.properties.references -and
            $paths -contains "/api/v1/script-projects/{project_id}/outline/revise"
        )
    }
    catch {
        return $false
    }
}

function Test-Frontend {
    try {
        $response = Invoke-WebRequest -Uri "http://127.0.0.1:3000" -UseBasicParsing -TimeoutSec 5
        if ($response.StatusCode -lt 200 -or $response.StatusCode -ge 400) {
            return $false
        }
        $assetPaths = @(
            [regex]::Matches($response.Content, '(?:href|src)="(/_next/static/[^"]+)"') |
                ForEach-Object { $_.Groups[1].Value } |
                Select-Object -Unique
        )
        if ($assetPaths.Count -eq 0) {
            return $false
        }
        foreach ($assetPath in $assetPaths) {
            $asset = Invoke-WebRequest `
                -Uri ("http://127.0.0.1:3000" + $assetPath) `
                -UseBasicParsing `
                -TimeoutSec 5
            if ($asset.StatusCode -lt 200 -or $asset.StatusCode -ge 400) {
                return $false
            }
        }
        return $true
    }
    catch {
        return $false
    }
}

function Wait-HttpEndpoint {
    param([string]$Name, [string]$Uri, [int]$TimeoutSeconds)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if (Test-HttpEndpoint -Uri $Uri) {
            Write-Host "[READY] $Name -> $Uri" -ForegroundColor Green
            return
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)
    throw "$Name was not ready within $TimeoutSeconds seconds."
}

function Wait-Backend {
    param([int]$TimeoutSeconds)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if (Test-Backend) {
            Write-Host "[READY] Backend API contract -> http://127.0.0.1:8000" -ForegroundColor Green
            return
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)
    throw "Backend API is reachable, but its v1.1 contract is stale or incomplete."
}

function Wait-Frontend {
    param([int]$TimeoutSeconds)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if (Test-Frontend) {
            Write-Host "[READY] Frontend HTML and static assets -> http://127.0.0.1:3000" -ForegroundColor Green
            return
        }
        Start-Sleep -Seconds 1
    } while ((Get-Date) -lt $deadline)
    throw "Frontend HTML or required CSS/JS assets were not ready within $TimeoutSeconds seconds."
}

function Stop-StaleProjectFrontend {
    try {
        $listener = Get-NetTCPConnection `
            -State Listen `
            -LocalPort 3000 `
            -ErrorAction Stop |
            Select-Object -First 1
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
        $commandLine = [string]$owner.CommandLine
        $belongsToProject =
            $commandLine.IndexOf($projectRoot, [StringComparison]::OrdinalIgnoreCase) -ge 0
        $isNextProcess = $commandLine -match '(?i)next(?:\.cmd|\.js)?[" ]'
        if (-not $belongsToProject -or -not $isNextProcess) {
            return $false
        }

        Write-Host "[REPAIR] Stopping stale project frontend pid=$($owner.ProcessId)." -ForegroundColor Yellow
        Stop-Process -Id $owner.ProcessId -Force
        $deadline = (Get-Date).AddSeconds(10)
        do {
            if (-not (Test-TcpPort -Port 3000)) {
                return $true
            }
            Start-Sleep -Milliseconds 250
        } while ((Get-Date) -lt $deadline)
        return $false
    }
    catch {
        return $false
    }
}

function Stop-StaleProjectBackend {
    try {
        $health = Invoke-RestMethod `
            -Uri "http://127.0.0.1:8000/api/v1/health/live" `
            -TimeoutSec 3
        $openapi = Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 5
        $paths = @($openapi.paths.PSObject.Properties.Name)
        $recognizedApi = (
            $health.status -eq "ok" -and
            $paths -contains "/api/v1/videos" -and
            $paths -contains "/api/v1/script-projects"
        )
        if (-not $recognizedApi) {
            return $false
        }

        $ownerPid = Get-ListeningProcessId -Port 8000
        if ($null -eq $ownerPid) {
            return $false
        }
        Write-Host "[REPAIR] Stopping stale project backend pid=$ownerPid." -ForegroundColor Yellow
        Stop-Process -Id $ownerPid -Force
        $deadline = (Get-Date).AddSeconds(10)
        do {
            if (-not (Test-TcpPort -Port 8000)) {
                return $true
            }
            Start-Sleep -Milliseconds 250
        } while ((Get-Date) -lt $deadline)
        return $false
    }
    catch {
        return $false
    }
}

function Invoke-WithRetry {
    param(
        [string]$Name,
        [scriptblock]$Action,
        [int]$Attempts = 3,
        [int]$DelaySeconds = 3
    )

    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        $succeeded = [bool](& $Action)
        if ($succeeded) {
            return
        }
        if ($attempt -lt $Attempts) {
            Write-Host "[RETRY] $Name attempt $attempt/$Attempts failed; retrying in $DelaySeconds seconds." -ForegroundColor Yellow
            Start-Sleep -Seconds $DelaySeconds
        }
    }
    throw "$Name failed after $Attempts attempts."
}

function Test-SearchMcp {
    New-Item -ItemType Directory -Path $searchLogDirectory -Force | Out-Null
    $probeOut = Join-Path $searchLogDirectory "probe.out.log"
    $probeErr = Join-Path $searchLogDirectory "probe.err.log"
    try {
        $probe = Start-Process `
            -FilePath $python `
            -ArgumentList @((Join-Path $projectRoot "scripts\check-search-mcp.py")) `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $probeOut `
            -RedirectStandardError $probeErr `
            -PassThru
        if (-not $probe.WaitForExit(10000)) {
            $probe.Kill()
            return $false
        }
        $result = Get-Content -LiteralPath $probeOut -Raw -ErrorAction SilentlyContinue
        return $result.Trim() -eq "ready"
    }
    catch {
        return $false
    }
}

function Repair-SearchStack {
    New-Item -ItemType Directory -Path $searchLogDirectory -Force | Out-Null
    $repairOut = Join-Path $searchLogDirectory "startup.out.log"
    $repairErr = Join-Path $searchLogDirectory "startup.err.log"
    try {
        # 启动期 Python 统一通过隐藏窗口的 Start-Process 执行，避免 python.exe
        # 被 Windows 当作独立控制台切到前台。
        $repair = Start-Process `
            -FilePath $python `
            -ArgumentList @((Join-Path $projectRoot "scripts\ensure-search-stack.py"), "--skip-real-search") `
            -WorkingDirectory $projectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $repairOut `
            -RedirectStandardError $repairErr `
            -PassThru
        if (-not $repair.WaitForExit(95000)) {
            $repair.Kill()
            Write-Warning "Search stack startup timed out. See $repairErr"
            return $false
        }
        $payload = Get-Content -LiteralPath $repairOut -Raw -ErrorAction SilentlyContinue
        if ($payload) {
            Write-Host $payload.Trim()
        }
        try {
            $diagnostic = $payload | ConvertFrom-Json
            if ($diagnostic.status -eq "ready") {
                return $true
            }
        }
        catch {
            Write-Warning "Search startup returned invalid diagnostic JSON."
        }
        $errorText = Get-Content -LiteralPath $repairErr -Raw -ErrorAction SilentlyContinue
        if ($errorText) {
            Write-Warning $errorText.Trim()
        }
        return $false
    }
    catch {
        Write-Warning "Search stack startup failed: $($_.Exception.Message)"
        return $false
    }
}

function Test-DockerEngine {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        return $false
    }

    New-Item -ItemType Directory -Path $dockerLogDirectory -Force | Out-Null
    $probeOut = Join-Path $dockerLogDirectory "probe.out.log"
    $probeErr = Join-Path $dockerLogDirectory "probe.err.log"
    try {
        $probe = Start-Process `
            -FilePath $docker.Source `
            -ArgumentList @("info", "--format", "{{.ServerVersion}}") `
            -WindowStyle Hidden `
            -RedirectStandardOutput $probeOut `
            -RedirectStandardError $probeErr `
            -PassThru
        if (-not $probe.WaitForExit(6000)) {
            $probe.Kill()
            return $false
        }
        $probe.Refresh()
        # Windows PowerShell 5.1 的 Start-Process 在重定向输出时偶尔拿不到 ExitCode，
        # 即使 docker 已成功输出服务端版本也会得到 $null。版本字符串本身就是更可靠的
        # Engine 就绪信号，避免因此错误等待 90 秒。
        $serverVersion = Get-Content -LiteralPath $probeOut -Raw -ErrorAction SilentlyContinue
        return $probe.HasExited -and -not [string]::IsNullOrWhiteSpace($serverVersion)
    }
    catch {
        return $false
    }
}

function Wait-DockerEngine {
    param([int]$TimeoutSeconds)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if (Test-DockerEngine) {
            Write-Host "[READY] Docker Engine" -ForegroundColor Green
            return
        }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "Docker Engine was not ready within $TimeoutSeconds seconds."
}

function Start-LoggedProcess {
    param(
        [string]$Name,
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$WorkingDirectory,
        [string]$OutputLog,
        [string]$ErrorLog
    )

    $process = Start-Process `
        -FilePath $FilePath `
        -ArgumentList $Arguments `
        -WorkingDirectory $WorkingDirectory `
        -WindowStyle Hidden `
        -RedirectStandardOutput $OutputLog `
        -RedirectStandardError $ErrorLog `
        -PassThru
    Write-Host "[START] $Name pid=$($process.Id)" -ForegroundColor Cyan
}

if (-not (Test-Path -LiteralPath $python)) {
    throw "Backend Python environment does not exist: $python"
}

$dockerReady = Test-DockerEngine
$searxngReady = Test-HttpEndpoint -Uri "http://127.0.0.1:8888/healthz"
$mcpReady = Test-SearchMcp
$backendReady = Test-Backend
$frontendReady = Test-Frontend

if ($CheckOnly) {
    Write-Host "LetsGoVideoAgent service status" -ForegroundColor Cyan
    Write-Host "  Docker Engine : $dockerReady"
    Write-Host "  SearXNG       : $searxngReady"
    Write-Host "  Search MCP    : $mcpReady"
    Write-Host "  Backend API   : $backendReady"
    Write-Host "  Frontend      : $frontendReady"
    # Docker Desktop 可能已退出，但现有 SearXNG/MCP 仍然可用；状态检查以实际服务为准。
    if ($searxngReady -and $mcpReady -and $backendReady -and $frontendReady) {
        exit 0
    }
    exit 1
}

Write-Host "Starting LetsGoVideoAgent (manual one-shot startup; no autostart/watchdog)." -ForegroundColor Cyan

if ($searxngReady -and $mcpReady) {
    # 搜索服务都已经可用时，不再仅因 Docker 探测失败而唤起 Docker Desktop。
    # 这可以避免重复点击批处理后 Docker 窗口被反复拉起。
    Write-Host "[SKIP] SearXNG and Search MCP are already available."
}
else {
    if (-not $searxngReady -and -not $dockerReady) {
        if (-not (Test-Path -LiteralPath $dockerDesktop)) {
            throw "Docker Desktop was not found: $dockerDesktop"
        }
        if (Get-Process -Name "Docker Desktop" -ErrorAction SilentlyContinue) {
            Write-Host "[WAIT] Docker Desktop is starting; no duplicate process will be created."
        }
        else {
            Write-Host "[START] Docker Desktop (minimized)" -ForegroundColor Cyan
            Start-Process -FilePath $dockerDesktop -ArgumentList "--minimized" -WindowStyle Hidden | Out-Null
        }
        Wait-DockerEngine -TimeoutSeconds 90
    }
    else {
        if ($dockerReady) {
            Write-Host "[SKIP] Docker Engine is already running."
        }
        else {
            Write-Host "[SKIP] SearXNG is healthy; Docker is not required for this repair."
        }
    }

    # 只有搜索链路确实不完整时才修复容器和本地 MCP，并自动重试。
    Invoke-WithRetry -Name "Search stack startup" -Attempts 3 -DelaySeconds 4 -Action {
        Repair-SearchStack
    }

    $searxngReady = Test-HttpEndpoint -Uri "http://127.0.0.1:8888/healthz"
    $mcpReady = Test-SearchMcp
    if (-not $searxngReady -or -not $mcpReady) {
        throw "Search stack repair returned, but HTTP/MCP protocol health checks still fail. See $searchLogDirectory."
    }
}

New-Item -ItemType Directory -Path $backendLogDirectory -Force | Out-Null
if (Test-TcpPort -Port 8000) {
    if (Test-Backend) {
        Write-Host "[SKIP] Backend API and v1.1 contract are already running."
    }
    elseif (-not (Stop-StaleProjectBackend)) {
        throw "Port 8000 is occupied by an incompatible API and cannot be safely repaired."
    }
}
if (-not (Test-TcpPort -Port 8000)) {
    # Windows 后台服务不启用 uvicorn --reload：reloader 会再派生一个 Python，
    # 重启时容易留下幽灵监听，让 8000 看似健康却仍运行旧代码。
    Start-LoggedProcess `
        -Name "Backend API" `
        -FilePath $python `
        -Arguments @("-m", "uvicorn", "lets_go_video_agent.main:app", "--host", "127.0.0.1", "--port", "8000") `
        -WorkingDirectory $projectRoot `
        -OutputLog (Join-Path $backendLogDirectory "api.out.log") `
        -ErrorLog (Join-Path $backendLogDirectory "api.err.log")
}
Wait-Backend -TimeoutSeconds 45

$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) {
    throw "Node.js was not found. Install Node.js 22 or add it to PATH."
}
if (-not (Test-Path -LiteralPath $nextCli)) {
    throw "Frontend dependencies are missing. Run: corepack pnpm --dir frontend install"
}

New-Item -ItemType Directory -Path $frontendLogDirectory -Force | Out-Null
if (Test-TcpPort -Port 3000) {
    if (Test-Frontend) {
        Write-Host "[SKIP] Frontend HTML and static assets are already available."
    }
    elseif (-not (Stop-StaleProjectFrontend)) {
        throw "Port 3000 is occupied, but the frontend CSS/JS assets are unhealthy and the owner is not a recognized project Next.js process."
    }
}
if (-not (Test-TcpPort -Port 3000)) {
    $env:NEXT_PUBLIC_API_BASE_URL = "http://127.0.0.1:8000/api/v1"
    Start-LoggedProcess `
        -Name "Next.js frontend" `
        -FilePath $node.Source `
        -Arguments @($nextCli, "dev", "--hostname", "127.0.0.1", "--port", "3000") `
        -WorkingDirectory (Join-Path $projectRoot "frontend") `
        -OutputLog (Join-Path $frontendLogDirectory "dev.out.log") `
        -ErrorLog (Join-Path $frontendLogDirectory "dev.err.log")
}
Wait-Frontend -TimeoutSeconds 60

Write-Host ""
Write-Host "LetsGoVideoAgent is ready." -ForegroundColor Green
Write-Host "  Web UI : http://127.0.0.1:3000"
Write-Host "  API    : http://127.0.0.1:8000/docs"
Write-Host "  SearXNG: http://127.0.0.1:8888"
Write-Host "  MCP    : http://127.0.0.1:8090/mcp"
Write-Host "  Logs   : $projectRoot\var\logs"
