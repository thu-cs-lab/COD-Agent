# COD-Agent 学生使用手册

COD-Agent 是 2026 年秋季《计算机组成原理》实验课的**排障助手**：一个在终端里运行的对话程序，帮你定位和解释实验中遇到的问题（仿真结果不对、综合报错、上板现象和仿真不一致、工具链装不上……）。

本手册中的下载地址以课程网站公布的为准。

## 1. 它能做什么，不能做什么

COD-Agent 会：

- 和你一起复现问题、缩小范围，找到第一处与预期不符的地方，并解释原因；结论会附上文件行号、日志行、波形时刻或课程文档出处；
- 解释原理、时序和工具报错；
- 在实验目录的 `.cod-agent/work/` 下写诊断用的仿真脚手架、运行 iverilog/verilator 等检查，输出也只放在这个目录里。

COD-Agent 不会：

- 写实验交付代码（模块实现、状态机、汇编程序、改好的代码行），也不写要你自己完成的测试平台、测试序列和测试程序（例如实验 2 的测试序列）。它最多给出思路和框架层面的提示，改动由你自己完成；
- 修改你的实验文件、提交或推送代码、评测、烧板、标记最终版本。它对实验仓库只有读权限。

课程对使用大模型的规定（以课程大纲为准）：

- 写实验代码时，大模型最多给出代码框架，你自己完善后再提交；
- 每次使用 AI，都要在实验报告中写明所用模型、你的提问和得到的结果；
- 采用 AI 生成的代码时，单独做一次提交，在提交说明里写明模型名称和提示词。

COD-Agent 会自动记录每一轮对话，方便你写报告（见第 6 节）。在程序里输入 `/policy` 可以随时查看这些规则。

## 2. 安装

安装不需要管理员权限，也不会改动系统里已有的 Python。安装程序会：下载 COD-Agent 并校验 SHA-256 → 准备 uv（Python 工具管理器）→ 下载一份独立的 Python 3.11（二三十 MB）→ 安装 `cod-agent` 命令并把它加入 PATH。整个过程通常需要 1～3 分钟。

### Windows

在“开始”菜单右键选择“终端”或“Windows PowerShell”，粘贴下面这一行并回车（在“命令提示符”里也可以运行）：

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://lab.cs.tsinghua.edu.cn/cod-agent/install.ps1 | iex"
```

- `-ExecutionPolicy ByPass` 只对这一次安装生效，不会修改系统的脚本执行策略；
- Windows on ARM 的电脑会自动改用 Python 3.12；
- 如果用户名含中文或空格，安装程序会提示你：COD-Agent 本身可以正常使用，但实验仓库请放在纯英文路径下（例如 `D:\cod\lab3`），因为 Vivado 等工具在这类路径下容易出错。

### macOS 和 Linux

在“终端”中运行（**不要**加 `sudo`）：

```sh
curl -fsSL https://lab.cs.tsinghua.edu.cn/cod-agent/install.sh | sh
```

- `cod-agent` 命令安装在 `~/.local/bin`。安装程序通过 `uv tool update-shell` 把它加入 PATH：zsh（macOS 默认）写入 `~/.zshenv`，bash 写入 `~/.bashrc` 和 `~/.bash_profile`；如果电脑上原来没有 uv，uv 的官方安装程序还会在 shell 配置文件里加一行，把 `~/.local/bin` 加入 PATH；使用 fish 等其他 shell 时请自己把 `~/.local/bin` 加入 PATH；
- 在 Windows 的 WSL 里使用时，按 Linux 的方法安装，并把实验仓库放在 WSL 自己的目录（如 `~/cod`），不要放在 `/mnt/c` 下。

### 检查安装是否成功

安装完成后**关闭当前终端，打开一个新的终端窗口**，运行：

```sh
cod-agent --version
```

应输出类似 `COD-Agent 2026.12.0 (agent-libos 1.6.0)` 的版本信息。如果提示找不到命令，见第 8 节“安装问题排查”。

## 3. 第一次使用：配置模型服务

COD-Agent 需要调用一个大模型服务。第一次运行 `cod-agent` 时会自动进入设置向导，也可以先手动运行：

```sh
cod-agent setup
```

向导会依次让你：

1. 选择模型服务。如果课程提供了模型网关，它会排在第一位（显示为课程设置的名称）；否则可以选择 DeepSeek、通义千问（阿里云百炼）、智谱 GLM、硅基流动、火山方舟（豆包），或任意 OpenAI 兼容的服务（自定义地址，必须是 `https://`）；
2. 确认或修改模型名称（服务商经常更新模型名，向导给出的只是建议值）；
3. 粘贴 API Key（输入时不显示）。每个服务的密钥在哪里创建，向导会给出提示；
4. 向导会发送一次测试请求。连接失败时会显示原因，并询问是否仍然保存（默认不保存），一般应先按提示修正再重试。

几点说明：

- 这些服务大多按调用量计费，建议在服务商控制台设置额度或余额提醒。使用课程网关时，请使用课程发放给你的个人密钥，不要和别人共用；
- 设置保存在你的用户目录中，**不会**写进实验仓库：

  | 系统 | 位置 |
  | --- | --- |
  | Windows | `%APPDATA%\COD-Agent\`（`settings.json` 和 `credentials.json`） |
  | macOS | `~/Library/Application Support/COD-Agent/` |
  | Linux | `~/.config/cod-agent/`（设置了 `XDG_CONFIG_HOME` 时在其下） |

  在 macOS 和 Linux 上这两个文件只有你自己能读；不要把它们发给别人或截图分享；
- 也可以用环境变量 `COD_AGENT_API_KEY` 提供密钥：只有在 `cod-agent setup` 选好服务之后、本机又没有保存密钥时才会使用；还没有配置模型服务时，COD-Agent 不会向任何服务发送请求；
- 想换服务或换密钥，随时重新运行 `cod-agent setup`，或在程序里输入 `/setup`；
- 在脚本里配置可以用非交互方式，例如 `cod-agent setup --provider deepseek --key-stdin`（运行 `cod-agent setup --help` 查看全部选项）。

## 4. 使用排障助手

### 启动

进入你的实验仓库目录再启动（不要在用户主目录里直接运行）：

```sh
cd D:\cod\lab3        # Windows 示例
cd ~/cod/lab3         # macOS / Linux 示例
cod-agent
```

也可以用 `cod-agent -C <目录>` 指定实验目录，用 `--language en` 切换为英文界面。

第一次在某个目录启动时，程序会说明助手在这个目录里能做什么（只读你的文件、只在 `.cod-agent/work/` 写诊断文件、提问内容会发给模型服务商等），确认后才开始。

### 怎么提问

1. 先输入 `/lab` 选择你正在做的实验（选做实验 0、实验 1～6、大实验进阶）。助手会据此查找对应的课程文档和常见问题；
2. 描述现象：你做了什么、预期是什么、实际看到了什么；
3. 直接粘贴报错信息或日志的关键部分；
4. 用 `@` 引用文件：输入 `@` 后可以搜索文件名，回车或 Tab 插入路径；在路径后加 `#行号范围` 只引用一部分，例如 `@thinpad_top.srcs/sources_1/new/lab3/sram_controller.sv#20-60`。

示例：

> lab3：把 `lab3_tb` 的仿真时间加长后，仿真结束时 `test_done` 为 1、`test_error` 为 0；但上板用同一个种子（拨码开关设为 0x2）测试，`leds[1]`（`test_error`）亮了。我的控制器在 @thinpad_top.srcs/sources_1/new/lab3/sram_controller.sv ，综合有一条 latch 警告：（粘贴警告）

助手可能会读取文件、运行仿真或检查，然后告诉你它发现了什么、建议你下一步检查什么。它可能会反问你一些情况，请如实回答。

如果一轮还没结束就退出了程序（包括运行 `/setup` 时程序会先退出再重新打开），下次启动时这一轮会显示“已停止：重启后没有保留这轮的提问”，助手正在等你回答的追问也会一起关闭；重新发送问题即可。

### 常用命令

| 输入 | 作用 |
| --- | --- |
| `/lab` | 选择当前实验 |
| `/doctor` | 检查实验工具链（iverilog、verilator、RISC-V 工具链等）和模型连接 |
| `/report` | 导出 AI 使用记录（写实验报告用，见第 6 节） |
| `/setup` | 配置模型服务和 API Key |
| `/docs` | 下载或更新课程文档索引 |
| `/policy` | 查看助手的使用规则 |
| `/new` | 新建一个会话（换一个问题时使用） |
| `/stop` | 停止正在运行的一轮 |
| `/help` | 查看全部快捷键 |
| `/quit` | 退出 |
| `!命令` | 在实验目录里自己运行一条命令，例如 `!make`，输出显示在对话中；不支持 `\|`、`;`、`&&` 等符号，运行前可能需要你确认 |

### 快捷键

| 按键 | 作用 |
| --- | --- |
| Enter | 发送；助手正在回答时发送的内容会作为补充 |
| Ctrl+J 或 Shift+Enter | 输入框里换行 |
| 连按两次 Esc | 中断正在运行的一轮 |
| ↑ ↓ | 在输入框首行或末行时浏览已发送的内容 |
| Ctrl+P | 命令面板 |
| F1 | 快捷键帮助 |
| Tab | 在审批卡片、步骤和命令之间移动 |
| Ctrl+C | 清空输入框 |
| Ctrl+Q，或连按两次 Ctrl+C | 退出 |

建议在 Windows Terminal（Windows 11 自带的“终端”）、macOS 的“终端”或 iTerm2 里使用。VS Code 的内置终端会占用 Ctrl+P、F1 等快捷键，这时直接输入 `/` 开头的命令即可。

### 命令行子命令

不进入交互界面也可以使用：

| 命令 | 作用 |
| --- | --- |
| `cod-agent doctor` | 检查工具链、项目目录和模型连接；加 `--no-model` 不发送测试请求 |
| `cod-agent docs update` | 从课程网站下载课程文档的公开搜索索引（`cod-agent docs status` 查看状态） |
| `cod-agent report` | 导出 AI 使用记录；`--lab lab3` 只导出某个实验 |
| `cod-agent setup` | 配置模型服务和 API Key |

## 5. 文件放在哪里

COD-Agent 在实验仓库里只创建一个目录 `.cod-agent/`，其中自带内容为 `*` 的 `.gitignore`，所以不会被 Git 提交：

| 路径 | 内容 |
| --- | --- |
| `.cod-agent/work/` | 助手写的诊断文件：测试平台副本、仿真产物、笔记。这些是临时诊断产物，**不是你的设计，不要提交，也不要复制进实验代码** |
| `.cod-agent/home/` | iverilog、verilator 等课程工具运行时使用的 HOME 目录，由程序按需创建，可以删除 |
| `.cod-agent/ai-usage.jsonl` | 每一轮对话的记录（模型、提问、助手的追问和你的回答、助手的回答、助手写过的文件）。提问在发送时就记下，所以没有结束的一轮也有记录。由程序写入，助手无法修改 |
| `.cod-agent/reports/` | 用 `/report` 导出的 Markdown |
| `.cod-agent/state.json` | 当前选择的实验等状态 |

运行 `git status` 时不应看到 `.cod-agent/`。如果你用压缩包或其他方式提交整个目录，请排除 `.cod-agent/`。

用户目录中还有：

| 内容 | Windows | macOS | Linux |
| --- | --- | --- | --- |
| 模型设置和密钥 | `%APPDATA%\COD-Agent` | `~/Library/Application Support/COD-Agent` | `~/.config/cod-agent` |
| 缓存（课程文档索引、安装包） | `%LOCALAPPDATA%\COD-Agent\Cache` | `~/Library/Caches/COD-Agent` | `~/.cache/cod-agent` |
| 会话历史 | `%LOCALAPPDATA%\COD-Agent\State` | `~/Library/Application Support/COD-Agent/state` | `~/.local/state/cod-agent` |

## 6. 写实验报告：导出 AI 使用记录

在程序里输入 `/report`，或在实验目录运行：

```sh
cod-agent report --lab lab3
```

会在 `.cod-agent/reports/` 下生成一个 Markdown 文件，列出使用的模型、每一轮的提问、助手的追问和你的回答、助手的回答。删去与本实验无关的部分后，整理进实验报告的 AI 使用说明。如果你采纳了 AI 给出的代码片段，别忘了按课程规定单独提交，并在提交说明里写明模型名称和提示词。

- 没有收到回答的一轮（例如中途退出了程序）标为“未完成”，提问仍然列出；
- 指定实验导出时（`--lab lab3`，或在程序里输入 `/report lab3`），选择实验之前提的问题也会列出，标为“未标注实验”；属于其他实验的轮数只在文件开头说明，不列出内容。如果拿不准，就不指定实验，导出全部记录后再自己删减。

## 7. 隐私：哪些内容会发给模型服务商

会发送给你在第 3 节配置的模型服务商：

- 你输入的提问和粘贴的内容；
- 助手读取的实验目录中的文件内容或片段（代码、日志、波形摘录等）；
- 助手运行的仿真和检查命令的输出；
- 课程文档和排障知识卡片中的相关片段，以及助手的系统提示。

不会发送：

- 实验目录以外的文件（助手无法读取）；
- 你的 API Key 只用于向该服务商认证，不会写进实验仓库，也不会传给助手运行的命令；
- AI 使用记录只保存在本机，COD-Agent 不会把对话发给课程或其他任何地方。`cod-agent docs update` 只从课程网站下载公开的文档索引。

服务商如何保存和使用这些数据，以其用户协议为准。请不要在实验仓库里放个人隐私或其他密钥文件。

## 8. 安装问题排查

### 新终端里提示找不到 `cod-agent`

- 确认已经关闭并重新打开了终端窗口；
- 运行 `uv tool dir --bin` 查看命令所在的目录（通常是 `~/.local/bin`，Windows 上是 `%USERPROFILE%\.local\bin`），确认它在 PATH 中；
- 运行 `uv tool update-shell` 后再开一个新终端；
- 仍然不行时，可以用安装程序最后打印的“程序位置”中的完整路径直接运行。

### 网络问题（下载失败、连接被重置、校验失败）

- 校园网和大多数家庭网络直连即可，**不需要代理**。如果开着 Clash 等代理软件，请先关闭 TUN/增强模式或 fake-ip 模式，或让 `tsinghua.edu.cn`、`nju.edu.cn`、`astral.sh` 走直连，然后重新运行安装命令；
- 终端里设置过代理环境变量时，先清除再重试：
  - macOS/Linux：`unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY`
  - Windows PowerShell：`Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY -ErrorAction SilentlyContinue`
- “文件校验失败”说明下载的文件和发布时的不一致：可能下载被中断，或被代理、缓存替换。稍后重新运行安装命令；一直失败请联系助教；
- 安装 uv 失败（需要访问 `astral.sh`）时，可以先用其他方式安装 uv，再重新运行安装命令：
  - Windows：`winget install --id=astral-sh.uv -e`
  - macOS：`brew install uv`
  - 已有 Python 时：`python -m pip install --user uv -i https://pypi.tuna.tsinghua.edu.cn/simple`（之后要确保 `uv` 在 PATH 中）
- 安装程序默认从清华 TUNA 镜像下载 Python 包、从南京大学镜像下载 Python；Python 镜像失败时会自动改用 uv 的官方下载源重试。需要换镜像时，可以在运行安装命令前设置环境变量，例如：
  - macOS/Linux：`export UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple/`
  - Windows PowerShell：`$env:UV_DEFAULT_INDEX = "https://mirrors.aliyun.com/pypi/simple/"`

  这些环境变量只影响当前终端；
- COD-Agent 连接模型服务不支持 SOCKS 代理：所有 `cod-agent` 命令都会忽略 SOCKS 代理设置，并在终端提示忽略了哪些变量。国内的模型服务一般不需要代理；确实需要时请使用 HTTP 代理，例如 `HTTPS_PROXY=http://127.0.0.1:7890`。

### Windows 上的其他问题

- **提示“禁止运行脚本”**：请完整复制第 2 节的命令，它已经包含 `-ExecutionPolicy ByPass`；
- **在 Git Bash 中运行了 `install.sh`**：Windows 上请改用 PowerShell 命令安装；
- **界面错乱或方框字符显示异常**：请使用 Windows Terminal（Windows 10 可以从 Microsoft Store 安装），不要用旧的“命令提示符”窗口；
- **VS Code 终端里快捷键无效**：VS Code 会占用部分快捷键，直接输入 `/` 开头的命令即可；
- **实验仓库在 OneDrive 同步的文件夹里**（“桌面”“文档”常被 OneDrive 同步）：请把仓库移到不同步的纯英文路径，如 `D:\cod\lab3`。同步会锁定文件、产生冲突副本，也会把 `.cod-agent/` 里的诊断文件反复上传；
- **路径含中文或空格**：COD-Agent 可以使用，但 Vivado 等工具容易出错，实验仓库请放在纯英文路径下；
- **第一次启动很慢**：杀毒软件可能在扫描新安装的文件，稍等即可。

### 还是解决不了

把安装程序的完整输出，以及 `cod-agent doctor` 的输出（其中的密钥已经打码）发给助教。

## 9. 更新和卸载

**更新**：重新运行第 2 节的安装命令即可，会自动替换为课程发布的最新版本。用 `cod-agent --version` 确认版本。更新后第一次启动时，旧版本留下的对话会关闭（显示“已停止：助手已更新”），之前的内容仍然可以查看，AI 使用记录也不受影响；下一条消息会开始新对话，助手不再记得之前的上下文。

**卸载**：

1. 删除程序：

   ```sh
   uv tool uninstall agent-libos
   ```

   （COD-Agent 以 `agent-libos` 的名字安装，这条命令会同时删除 `cod-agent` 等命令。）
2. 按第 5 节的表格删除用户目录中的设置（含 API Key）、缓存和会话历史目录；
3. 交完实验报告后，可以删除各实验仓库里的 `.cod-agent/` 目录；
4. 可选：`uv python uninstall 3.11` 删除 uv 下载的 Python（如果没有其他程序在用）；如果 uv 是安装程序装的、你也不再需要它，可以按 uv 官方文档的 “Uninstallation” 一节删除 uv。
