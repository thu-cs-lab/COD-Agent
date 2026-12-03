# COD-Agent installer for Windows (Windows PowerShell 5.1 or PowerShell 7).
#
# Students run the copy published with each release, for example:
#
#     powershell -ExecutionPolicy ByPass -c "irm https://lab.cs.tsinghua.edu.cn/cod-agent/install.ps1 | iex"
#
# This repository file is a TEMPLATE.  scripts/build_cod_agent_release.py
# fills in the placeholder values (release URL, file names, SHA-256 digests,
# versions); an unrendered copy stops at the digest format check.
#
# The published file is pure ASCII on purpose: Windows PowerShell 5.1 decodes
# an `irm` download that carries no charset as ISO-8859-1, and reads a saved
# .ps1 without a byte order mark in the ANSI code page, so UTF-8 text would be
# garbled either way.  Chinese messages therefore live only between the
# MESSAGES markers; the release build rewrites them as \uXXXX escapes that
# [regex]::Unescape turns back into text at run time.  Message values must not
# contain backslashes; pass paths through -f placeholders instead.
#
# What it does (same steps as install.sh):
#   1. downloads the wheel and constraints.txt and checks both SHA-256 digests
#      before anything is installed, so a bad download changes nothing but the
#      cache;
#   2. installs uv with the official installer if uv is missing or too old;
#   3. installs a uv-managed CPython (3.12 on Windows on ARM, where PyYAML has
#      no Python 3.11 wheels); the default index and Python downloads use the
#      TUNA and NJU mirrors unless UV_DEFAULT_INDEX / UV_PYTHON_INSTALL_MIRROR
#      are already set;
#   4. runs `uv tool install --force` with the exported lock constraints, then
#      `uv tool update-shell` so new terminals find `cod-agent`.
# Re-running the script updates an existing installation.  Optional
# environment variables are documented in install/README.md.
#
# Everything runs inside one script block, so variables and preferences do not
# leak into the caller's session when the script is piped into iex, and a
# failure is reported without closing that window.

& {
    Set-StrictMode -Version 2.0
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'

    $CodAgentVersion = '@@VERSION@@'
    $AgentLibosVersion = '@@AGENT_LIBOS_VERSION@@'
    $ToolName = '@@TOOL_NAME@@'
    $ReleaseBaseUrl = '@@BASE_URL@@'
    $WheelName = '@@WHEEL_NAME@@'
    $WheelSha256 = '@@WHEEL_SHA256@@'
    $ConstraintsName = 'constraints.txt'
    $ConstraintsSha256 = '@@CONSTRAINTS_SHA256@@'
    $DefaultPython = '@@PYTHON@@'
    $WindowsArm64Python = '@@PYTHON_WINDOWS_ARM64@@'
    $DefaultIndex = '@@DEFAULT_INDEX@@'
    $DefaultPythonMirror = '@@PYTHON_MIRROR@@'
    $UvMinVersion = '@@UV_MIN_VERSION@@'
    $UvOfficialInstaller = 'https://astral.sh/uv/install.ps1'
    $ExampleLabPath = 'D:\cod\lab3'

    # BEGIN COD-AGENT MESSAGES
    $M = @{
        Banner = 'COD-Agent 计组实验排障助手 {0} 安装程序（Windows）'
        Step1 = '检查系统环境'
        Step2 = '下载 COD-Agent {0} 并校验 SHA-256'
        Step3 = '准备 uv（Python 包和工具管理器）'
        Step4 = '准备 Python {0}（由 uv 管理，不改动系统里已有的 Python）'
        Step5 = '安装 COD-Agent（uv tool install）'
        Template = '这是仓库里的安装脚本模板，不能直接运行。请使用课程网站发布的 install.ps1。'
        OldPowerShell = '需要 Windows PowerShell 5.1 或更新版本，当前版本是 {0}。'
        SystemInfo = '系统：{0}；下载目录：{1}'
        NonAsciiHome = '提示：用户目录 {0} 含有中文、空格或其他特殊字符。COD-Agent 可以正常安装，但 Vivado 等工具在这类路径下容易出错；实验仓库请放在纯英文路径下，例如 {1}。'
        UvFound = '使用已安装的 uv {0}：{1}'
        UvTooOld = '已安装的 uv {0} 太旧（需要 >= {1}），将安装新版 uv。'
        UvMissing = '没有找到 uv，将用官方安装程序安装。'
        InstallingUv = '下载并运行 uv 安装程序：{0}'
        UvInstallFailed = 'uv 安装失败（见上方输出）。也可以先手动安装 uv，例如 winget install --id=astral-sh.uv -e，或在已有 Python 时运行 pip install uv -i https://pypi.tuna.tsinghua.edu.cn/simple，然后重新运行安装命令。'
        UvNotFound = 'uv 安装程序已运行，但找不到 uv 可执行文件。'
        UvInstalled = '已安装 uv {0}：{1}'
        UseShellInstaller = '这台电脑不是 Windows：请改用 install.sh 安装。'
        BadInstallerUrl = 'COD_AGENT_UV_INSTALLER_URL 含有不允许的字符：{0}'
        PythonMirrorRetry = '从镜像下载 Python 失败，改用 uv 的官方下载源重试。'
        PythonFailed = '下载 Python {0} 失败（见上方 uv 的输出）。'
        AlreadyVerified = '已有校验通过的 {0}，跳过下载。'
        Downloading = '下载 {0}'
        DownloadFailed = '下载失败：{0}（{1}）'
        ChecksumMismatch = '文件校验失败：{0}。期望的 SHA-256 是 {1}，实际是 {2}。下载可能被中断，或被代理、缓存替换。请稍后重新运行安装命令；如果一直失败，请联系助教。'
        InstallFailed = 'uv tool install 失败（见上方 uv 的输出）。'
        NoBinDir = '无法确定 uv 的可执行文件目录（uv tool dir --bin 失败）。'
        NoExecutable = '安装已完成，但没有找到 {0}。'
        SmokeOk = '自检通过：{0}'
        SmokeFailed = '安装后自检失败：cod-agent --version 出错（退出码 {0}）。请把上方输出发给助教。'
        PathSkipped = '按 COD_AGENT_NO_MODIFY_PATH=1 的设置，没有修改 PATH；请自行把 {0} 加入 PATH。'
        UpdatingPath = '把 {0} 加入用户 PATH（uv tool update-shell）：'
        UpdateShellFailed = 'uv tool update-shell 没有完成（如果以前已经配置过，可以忽略）。如果新窗口里找不到 cod-agent，请在“编辑账户的环境变量”里把 {0} 加入 Path。'
        Done = 'COD-Agent {0} 安装完成（Agent libOS {1}，Python {2}）。'
        Location = '程序位置：{0}'
        NextSteps = '下一步：'
        Next1 = '  1. 关闭这个窗口，打开一个新的 Windows Terminal 或 PowerShell 窗口（让 PATH 生效）。'
        Next2 = '  2. 进入你的实验仓库目录，例如：cd {0}（不要在用户目录里直接运行；仓库请放在纯英文路径下，不要放在 OneDrive 同步的文件夹里）。'
        Next3 = '  3. 第一次使用先配置模型服务和密钥：cod-agent setup'
        Next4 = '  4. 启动排障助手：cod-agent'
        TerminalTip = '建议在 Windows Terminal（Windows 11 自带的“终端”）里使用；VS Code 内置终端会占用一部分快捷键。'
        Policy1 = 'COD-Agent 只帮你定位和解释问题，不会替你写实验代码；使用记录保存在实验仓库的'
        Policy2 = '.cod-agent/ai-usage.jsonl，写实验报告时可用 /report 导出。'
        Update = '更新：以后重新运行同一条安装命令即可。'
        Uninstall1 = '卸载：uv tool uninstall {0}'
        Uninstall2 = '      模型配置和密钥保存在 {0}，需要时手动删除；'
        Uninstall3 = '      实验仓库里的 .cod-agent/ 目录可以在交完实验报告后删除。'
        Failed = '安装失败：{0}'
        FailedSummary = 'COD-Agent 安装失败，原因见上方说明。'
        NetworkHint = '如果是网络问题，可以检查：
  - 校园网和大多数家庭网络直连即可，不需要代理。如果开着 Clash 等代理软件，请先关闭
    TUN/增强模式或 fake-ip 模式，或让 tsinghua.edu.cn、nju.edu.cn、astral.sh 走直连，
    然后重新运行安装命令。
  - 如果设置过 HTTP_PROXY/HTTPS_PROXY/ALL_PROXY 环境变量，可以先在 PowerShell 里执行
    Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY -ErrorAction SilentlyContinue
    再重试。
  - 更多排查方法见《COD-Agent 学生使用手册》的“安装问题排查”一节。'
    }
    # END COD-AGENT MESSAGES
    foreach ($key in @($M.Keys)) { $M[$key] = [regex]::Unescape([string]$M[$key]) }

    $OnWindows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
    $ExeSuffix = ''
    if ($OnWindows) { $ExeSuffix = '.exe' }

    function Get-EnvValue([string]$Name) {
        $value = [Environment]::GetEnvironmentVariable($Name)
        if ([string]::IsNullOrEmpty($value)) { return $null }
        return $value
    }

    function Exit-Install([string]$Message, [switch]$Network) {
        $failure = New-Object System.Exception -ArgumentList $Message
        $failure.Data['CodAgentNetwork'] = [bool]$Network
        throw $failure
    }

    function Write-Step([int]$Number, [string]$Text) {
        Write-Host ''
        Write-Host ('[{0}/5] {1}' -f $Number, $Text) -ForegroundColor Cyan
    }

    function Test-Sha256Text([string]$Value) {
        return $Value -cmatch '^[0-9a-f]{64}$'
    }

    function Get-Sha256([string]$Path) {
        return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant()
    }

    function Test-Arm64Windows {
        if (-not $OnWindows) { return $false }
        foreach ($name in @('PROCESSOR_ARCHITECTURE', 'PROCESSOR_ARCHITEW6432')) {
            if ((Get-EnvValue $name) -eq 'ARM64') { return $true }
        }
        try {
            # x64 PowerShell under emulation reports AMD64; the registry has the native value.
            $key = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment'
            $native = (Get-ItemProperty -Path $key -Name 'PROCESSOR_ARCHITECTURE').PROCESSOR_ARCHITECTURE
            return $native -eq 'ARM64'
        } catch {
            return $false
        }
    }

    function Invoke-Tool([string]$Exe, [string[]]$Arguments) {
        # Runs a native program with its output on the console and returns the exit code.
        # ErrorActionPreference is relaxed so that progress text on stderr is never turned
        # into a terminating NativeCommandError by Windows PowerShell 5.1.
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $Exe @Arguments | Out-Host
            return $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $saved
        }
    }

    function Get-ToolOutput([string]$Exe, [string[]]$Arguments) {
        # Returns the stdout lines of a native program; $LASTEXITCODE holds its exit code.
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            return @(& $Exe @Arguments)
        } finally {
            $ErrorActionPreference = $saved
        }
    }

    function Get-UvVersion([string]$Uv) {
        try {
            $lines = @(Get-ToolOutput $Uv @('--version'))
        } catch {
            return $null
        }
        if ($LASTEXITCODE -ne 0 -or $lines.Count -eq 0) { return $null }
        if ([string]$lines[0] -match '^uv (\d+\.\d+\.\d+)') { return $Matches[1] }
        return $null
    }

    function Get-UvInstallDirectory([string]$UserHome) {
        # The official installer writes to the first of these directories.
        $dirs = @()
        foreach ($name in @('UV_UNMANAGED_INSTALL', 'UV_INSTALL_DIR', 'XDG_BIN_HOME')) {
            $value = Get-EnvValue $name
            if ($value) { $dirs += $value }
        }
        $xdgData = Get-EnvValue 'XDG_DATA_HOME'
        if ($xdgData) { $dirs += (Join-Path (Split-Path -Parent $xdgData) 'bin') }
        $dirs += (Join-Path (Join-Path $UserHome '.local') 'bin')
        $dirs += (Join-Path (Join-Path $UserHome '.cargo') 'bin')
        return $dirs
    }

    function Find-InstalledUv([string]$UserHome) {
        foreach ($dir in (Get-UvInstallDirectory -UserHome $UserHome)) {
            $candidate = Join-Path $dir ('uv' + $ExeSuffix)
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
        }
        return $null
    }

    function Find-Uv([string]$UserHome) {
        $command = Get-Command -Name 'uv' -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($null -ne $command) { return $command.Path }
        return (Find-InstalledUv $UserHome)
    }

    function Install-Uv([string]$UserHome, [bool]$NoModifyPath) {
        if (-not $OnWindows) { Exit-Install $M.UseShellInstaller }
        $url = Get-EnvValue 'COD_AGENT_UV_INSTALLER_URL'
        if (-not $url) { $url = $UvOfficialInstaller }
        if ($url -notmatch '^https?://[A-Za-z0-9._~:/?#@!$&()*+,;=%-]+$' -or $url.Contains("'")) {
            Exit-Install ($M.BadInstallerUrl -f $url)
        }
        Write-Host ($M.InstallingUv -f $url)
        # Run uv's documented one-liner in a child Windows PowerShell, so the installer's
        # functions, its `exit` and its execution-policy check cannot affect this session
        # (the current host may be pwsh, an editor host or the ISE).
        $command = "[Net.ServicePointManager]::SecurityProtocol = " +
            "[Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12; " +
            "Invoke-RestMethod -UseBasicParsing -Uri '$url' | Invoke-Expression"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
        $windowsPowerShell = 'powershell.exe'
        $systemRoot = Get-EnvValue 'SystemRoot'
        if ($systemRoot) {
            $candidate = Join-Path $systemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { $windowsPowerShell = $candidate }
        }
        $savedNoModify = [Environment]::GetEnvironmentVariable('UV_NO_MODIFY_PATH')
        try {
            if ($NoModifyPath) { [Environment]::SetEnvironmentVariable('UV_NO_MODIFY_PATH', '1') }
            $code = Invoke-Tool $windowsPowerShell @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded
            )
        } finally {
            [Environment]::SetEnvironmentVariable('UV_NO_MODIFY_PATH', $savedNoModify)
        }
        if ($code -ne 0) { Exit-Install $M.UvInstallFailed -Network }
        $uv = Find-InstalledUv $UserHome
        if (-not $uv) { Exit-Install $M.UvNotFound }
        return $uv
    }

    function Install-ManagedPython([string]$Uv, [string]$Version, [bool]$MirrorIsOurs) {
        $helpText = (@(Get-ToolOutput $Uv @('python', 'install', '--help')) -join "`n")
        $arguments = @('python', 'install')
        # uv >= 0.8 links pythonX.Y into ~/.local/bin and registers it in the Windows
        # registry by default; COD-Agent needs neither.
        if ($helpText -match '--no-bin') { $arguments += '--no-bin' }
        if ($OnWindows -and $helpText -match '--no-registry') { $arguments += '--no-registry' }
        $arguments += $Version
        if ((Invoke-Tool $Uv $arguments) -eq 0) { return }
        if (-not $MirrorIsOurs) { Exit-Install ($M.PythonFailed -f $Version) -Network }
        Write-Host $M.PythonMirrorRetry -ForegroundColor Yellow
        $savedMirror = [Environment]::GetEnvironmentVariable('UV_PYTHON_INSTALL_MIRROR')
        try {
            [Environment]::SetEnvironmentVariable('UV_PYTHON_INSTALL_MIRROR', $null)
            $code = Invoke-Tool $Uv $arguments
        } finally {
            [Environment]::SetEnvironmentVariable('UV_PYTHON_INSTALL_MIRROR', $savedMirror)
        }
        if ($code -ne 0) { Exit-Install ($M.PythonFailed -f $Version) -Network }
    }

    function Invoke-Download([string]$Url, [string]$Destination) {
        $lastError = ''
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $Destination -TimeoutSec 300
                return
            } catch {
                $lastError = $_.Exception.Message
                if ($attempt -lt 3) { Start-Sleep -Seconds (2 * $attempt) }
            }
        }
        Exit-Install ($M.DownloadFailed -f $Url, $lastError) -Network
    }

    function Get-VerifiedFile([string]$Url, [string]$Destination, [string]$Expected) {
        $leaf = Split-Path -Leaf $Destination
        if ((Test-Path -LiteralPath $Destination -PathType Leaf) -and ((Get-Sha256 $Destination) -eq $Expected)) {
            Write-Host ($M.AlreadyVerified -f $leaf)
            return
        }
        # One partial file per run: an installer started twice at once must not
        # delete or move the other run's half-finished download.
        $partial = $Destination + '.part.' + $PID
        if (Test-Path -LiteralPath $partial) { Remove-Item -LiteralPath $partial -Force }
        Write-Host ($M.Downloading -f $Url)
        try {
            Invoke-Download $Url $partial
        } catch {
            Remove-Item -LiteralPath $partial -Force -ErrorAction SilentlyContinue
            throw
        }
        $actual = Get-Sha256 $partial
        if ($actual -ne $Expected) {
            Remove-Item -LiteralPath $partial -Force
            Exit-Install ($M.ChecksumMismatch -f $leaf, $Expected, $actual) -Network
        }
        if (Test-Path -LiteralPath $Destination) { Remove-Item -LiteralPath $Destination -Force }
        Move-Item -LiteralPath $partial -Destination $Destination -Force
    }

    function Install-CodAgent {
        Write-Host ($M.Banner -f $CodAgentVersion)

        # ---- 1. environment ----------------------------------------------
        Write-Step 1 $M.Step1
        if (-not (Test-Sha256Text $WheelSha256) -or -not (Test-Sha256Text $ConstraintsSha256)) {
            Exit-Install $M.Template
        }
        if ($PSVersionTable.PSVersion.Major -lt 5) {
            Exit-Install ($M.OldPowerShell -f $PSVersionTable.PSVersion.ToString())
        }
        try {
            [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor
                [Net.SecurityProtocolType]::Tls12
        } catch {
            Write-Verbose 'TLS 1.2 is already the default here.'
        }
        $userHome = Get-EnvValue 'USERPROFILE'
        if (-not $OnWindows -or -not $userHome) { $userHome = Get-EnvValue 'HOME' }
        if (-not $userHome) { $userHome = [Environment]::GetFolderPath('UserProfile') }
        $noModifyPath = @('1', 'true', 'yes') -contains [string](Get-EnvValue 'COD_AGENT_NO_MODIFY_PATH')
        $baseUrl = Get-EnvValue 'COD_AGENT_BASE_URL'
        if (-not $baseUrl) { $baseUrl = $ReleaseBaseUrl }
        $baseUrl = $baseUrl.TrimEnd('/')
        $pythonVersion = Get-EnvValue 'COD_AGENT_PYTHON'
        if (-not $pythonVersion) {
            $pythonVersion = $DefaultPython
            # PyYAML publishes no Python 3.11 wheels for Windows on ARM.
            if (Test-Arm64Windows) { $pythonVersion = $WindowsArm64Python }
        }
        $codAgentHome = Get-EnvValue 'COD_AGENT_HOME'
        if ($codAgentHome) {
            # .NET calls below resolve relative paths against the process directory, not $PWD.
            $codAgentHome = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($codAgentHome)
            $cacheRoot = Join-Path $codAgentHome 'cache'
            $configDir = Join-Path $codAgentHome 'config'
        } elseif ($OnWindows) {
            $localAppData = Get-EnvValue 'LOCALAPPDATA'
            if (-not $localAppData) { $localAppData = Join-Path (Join-Path $userHome 'AppData') 'Local' }
            $roamingAppData = Get-EnvValue 'APPDATA'
            if (-not $roamingAppData) { $roamingAppData = Join-Path (Join-Path $userHome 'AppData') 'Roaming' }
            $cacheRoot = Join-Path (Join-Path $localAppData 'COD-Agent') 'Cache'
            $configDir = Join-Path $roamingAppData 'COD-Agent'
        } else {
            $xdgCache = Get-EnvValue 'XDG_CACHE_HOME'
            if (-not $xdgCache) { $xdgCache = Join-Path $userHome '.cache' }
            $xdgConfig = Get-EnvValue 'XDG_CONFIG_HOME'
            if (-not $xdgConfig) { $xdgConfig = Join-Path $userHome '.config' }
            $cacheRoot = Join-Path $xdgCache 'cod-agent'
            $configDir = Join-Path $xdgConfig 'cod-agent'
        }
        $installRoot = Join-Path $cacheRoot 'install'
        $releaseDir = Join-Path $installRoot $CodAgentVersion
        $osText = '{0} {1}' -f [Environment]::OSVersion.VersionString, $(if (Test-Arm64Windows) { 'ARM64' } else { '' })
        Write-Host ($M.SystemInfo -f $osText.Trim(), $releaseDir)
        if ($userHome -match '[^\x21-\x7E]') {
            Write-Host ($M.NonAsciiHome -f $userHome, $ExampleLabPath) -ForegroundColor Yellow
        }

        # ---- 2. download ---------------------------------------------------
        # Verify first: a replaced or damaged download must stop the installer
        # before it installs uv or Python or changes PATH.
        Write-Step 2 ($M.Step2 -f $CodAgentVersion)
        [void][IO.Directory]::CreateDirectory($releaseDir)
        $wheelPath = Join-Path $releaseDir $WheelName
        $constraintsPath = Join-Path $releaseDir $ConstraintsName
        Get-VerifiedFile -Url ($baseUrl + '/' + $WheelName) -Destination $wheelPath -Expected $WheelSha256
        Get-VerifiedFile -Url ($baseUrl + '/' + $ConstraintsName) -Destination $constraintsPath -Expected $ConstraintsSha256

        # ---- 3. uv ---------------------------------------------------------
        Write-Step 3 $M.Step3
        $uv = Find-Uv $userHome
        $uvVersion = $null
        if ($uv) { $uvVersion = Get-UvVersion $uv }
        if ($uv -and $uvVersion -and ([version]$uvVersion -ge [version]$UvMinVersion)) {
            Write-Host ($M.UvFound -f $uvVersion, $uv)
        } else {
            if ($uv) {
                $shownVersion = '?'
                if ($uvVersion) { $shownVersion = $uvVersion }
                Write-Host ($M.UvTooOld -f $shownVersion, $UvMinVersion)
            } else {
                Write-Host $M.UvMissing
            }
            $uv = Install-Uv $userHome $noModifyPath
            $uvVersion = Get-UvVersion $uv
            Write-Host ($M.UvInstalled -f $uvVersion, $uv)
        }

        # Mainland-China friendly defaults; values the student already set win.
        if (-not (Get-EnvValue 'UV_DEFAULT_INDEX') -and -not (Get-EnvValue 'UV_INDEX_URL')) {
            [Environment]::SetEnvironmentVariable('UV_DEFAULT_INDEX', $DefaultIndex)
        }
        $mirrorIsOurs = $false
        if (-not (Get-EnvValue 'UV_PYTHON_INSTALL_MIRROR')) {
            [Environment]::SetEnvironmentVariable('UV_PYTHON_INSTALL_MIRROR', $DefaultPythonMirror)
            $mirrorIsOurs = $true
        }

        # ---- 4. Python -----------------------------------------------------
        Write-Step 4 ($M.Step4 -f $pythonVersion)
        Install-ManagedPython -Uv $uv -Version $pythonVersion -MirrorIsOurs $mirrorIsOurs

        # ---- 5. install ----------------------------------------------------
        Write-Step 5 $M.Step5
        $installArgs = @(
            'tool', 'install', '--force', '--reinstall-package', $ToolName,
            '--managed-python', '--python', $pythonVersion,
            '--compile-bytecode', '--link-mode', 'copy',
            '--constraints', $constraintsPath, $wheelPath
        )
        if ((Invoke-Tool $uv $installArgs) -ne 0) { Exit-Install $M.InstallFailed -Network }

        $binLines = @(Get-ToolOutput $uv @('tool', 'dir', '--bin'))
        if ($LASTEXITCODE -ne 0 -or $binLines.Count -eq 0) { Exit-Install $M.NoBinDir }
        $binDir = ([string]$binLines[0]).Trim()
        $codAgentExe = Join-Path $binDir ('cod-agent' + $ExeSuffix)
        if (-not (Test-Path -LiteralPath $codAgentExe -PathType Leaf)) {
            Exit-Install ($M.NoExecutable -f $codAgentExe)
        }
        $savedIoEncoding = [Environment]::GetEnvironmentVariable('PYTHONIOENCODING')
        try {
            [Environment]::SetEnvironmentVariable('PYTHONIOENCODING', 'utf-8')
            $smoke = @(Get-ToolOutput $codAgentExe @('--version'))
            $smokeCode = $LASTEXITCODE
        } finally {
            [Environment]::SetEnvironmentVariable('PYTHONIOENCODING', $savedIoEncoding)
        }
        if ($smokeCode -ne 0) {
            $smoke | Out-Host
            Exit-Install ($M.SmokeFailed -f $smokeCode)
        }
        Write-Host ($M.SmokeOk -f (($smoke -join ' ').Trim()))

        if ($noModifyPath) {
            Write-Host ($M.PathSkipped -f $binDir)
        } else {
            Write-Host ($M.UpdatingPath -f $binDir)
            if ((Invoke-Tool $uv @('tool', 'update-shell')) -ne 0) {
                Write-Host ($M.UpdateShellFailed -f $binDir) -ForegroundColor Yellow
            }
            # Let `cod-agent` work in this window too when the script was piped into iex.
            $sessionPath = [Environment]::GetEnvironmentVariable('PATH')
            $separator = [IO.Path]::PathSeparator
            if (-not (@($sessionPath -split [regex]::Escape([string]$separator)) -contains $binDir)) {
                [Environment]::SetEnvironmentVariable('PATH', $binDir + $separator + $sessionPath)
            }
        }

        # Keep only this release's download; older releases are no longer referenced.
        # Only files this script downloads are deleted, and a folder that still holds
        # something else is kept.  Cleanup problems never fail an installation.
        try {
            foreach ($old in @(Get-ChildItem -LiteralPath $installRoot -Directory -ErrorAction SilentlyContinue)) {
                if ($old.Name -eq $CodAgentVersion) { continue }
                if (Test-Path -LiteralPath (Join-Path $old.FullName $ConstraintsName)) {
                    Get-ChildItem -LiteralPath $old.FullName -File -ErrorAction SilentlyContinue |
                        Where-Object { $_.Name -like '*.whl' -or $_.Name -like '*.part' -or $_.Name -like '*.part.*' -or $_.Name -eq $ConstraintsName } |
                        Remove-Item -Force -ErrorAction SilentlyContinue
                }
                if (@(Get-ChildItem -LiteralPath $old.FullName -Force -ErrorAction SilentlyContinue).Count -eq 0) {
                    Remove-Item -LiteralPath $old.FullName -Force -ErrorAction SilentlyContinue
                }
            }
        } catch {
            Write-Verbose ('old downloads were not removed: {0}' -f $_.Exception.Message)
        }

        Write-Host ''
        Write-Host ($M.Done -f $CodAgentVersion, $AgentLibosVersion, $pythonVersion) -ForegroundColor Green
        Write-Host ($M.Location -f $codAgentExe)
        Write-Host ''
        Write-Host $M.NextSteps
        Write-Host $M.Next1
        Write-Host ($M.Next2 -f $ExampleLabPath)
        Write-Host $M.Next3
        Write-Host $M.Next4
        Write-Host ''
        Write-Host $M.TerminalTip
        Write-Host $M.Policy1
        Write-Host $M.Policy2
        Write-Host ''
        Write-Host $M.Update
        Write-Host ($M.Uninstall1 -f $ToolName)
        Write-Host ($M.Uninstall2 -f $configDir)
        Write-Host $M.Uninstall3
    }

    $savedEnvironment = @{}
    foreach ($name in @('UV_DEFAULT_INDEX', 'UV_PYTHON_INSTALL_MIRROR')) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $savedOutputEncoding = $null
    try {
        # Decode native programs' UTF-8 output (for example paths under a Chinese user name).
        $savedOutputEncoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding -ArgumentList $false
    } catch {
        $savedOutputEncoding = $null
    }
    $failed = $false
    try {
        Install-CodAgent
    } catch {
        $failed = $true
        $isNetwork = $false
        if ($_.Exception.Data.Contains('CodAgentNetwork')) { $isNetwork = [bool]$_.Exception.Data['CodAgentNetwork'] }
        Write-Host ''
        Write-Host ($M.Failed -f $_.Exception.Message) -ForegroundColor Red
        if ($isNetwork) { Write-Host $M.NetworkHint }
    } finally {
        foreach ($name in @($savedEnvironment.Keys)) {
            [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name])
        }
        if ($null -ne $savedOutputEncoding) {
            try { [Console]::OutputEncoding = $savedOutputEncoding } catch { Write-Verbose 'console encoding unchanged' }
        }
    }
    if ($failed) {
        # A terminating error gives `powershell -c "irm ... | iex"` exit code 1, and only
        # returns to the prompt when the script was piped into iex in an open window.
        throw $M.FailedSummary
    }
}
