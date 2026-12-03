# COD-Agent 助教手册

本手册面向课程助教，说明如何构建和发布 COD-Agent、配置课程模型网关、维护排障知识卡片，以及目前已知的限制。学生使用说明见 [student-guide.md](student-guide.md)；安装脚本模板的细节见 [install/README.md](../../install/README.md)。

## 1. 发布物是什么

COD-Agent 的代码在仓库的 `cod_agent/` 包中，和 Agent libOS 核心 `agent_libos/` 打在同一个 wheel 里（`agent_libos-<Agent libOS 版本>-py3-none-any.whl`）。学生用 uv 把它安装成一个 uv 工具（工具名 `agent-libos`），得到 `cod-agent` 命令（另有 `agent-libos`、`agent-libos-gui-server`、`agent-libos-migrate-tool-groups` 三个核心命令）。

每个版本的发布目录包含 6 个文件：

| 文件 | 说明 |
| --- | --- |
| `agent_libos-<版本>-py3-none-any.whl` | wheel |
| `constraints.txt` | 由 `uv.lock` 导出的依赖版本约束（不含 dev 依赖和任何 extra） |
| `install.sh` | macOS / Linux 安装脚本，内嵌本目录 URL、文件名、版本和两个 SHA-256 |
| `install.ps1` | Windows 安装脚本（纯 ASCII，内容同上） |
| `release.json` | 发布清单：COD-Agent 和 Agent libOS 版本、构建时间、git 提交、wheel 和约束文件的 SHA-256、安装参数、构建环境 |
| `SHA256SUMS` | 以上 5 个文件的 SHA-256（`sha256sum -c SHA256SUMS` 可校验） |

安装脚本只信任脚本里写死的 SHA-256：wheel 或约束文件被替换、损坏时，安装会在第 2 步（下载并校验）失败退出，此时还没有安装 uv、Python 或 COD-Agent，也没有改动 PATH 和 shell 配置文件；下载缓存目录里只可能留下空文件夹或已通过校验的文件。

## 2. 构建一个版本

准备：

- 一个干净的仓库检出，位于要发布的提交（构建脚本会拒绝有未提交或未跟踪文件的工作区）；
- uv 0.8 或更新版本（2026-12 用 uv 0.13.10 验证过），并已运行 `uv sync --frozen`（发布检查要用开发环境里的 `packaging`）；
- 构建时需要访问软件包索引（下载 hatchling；`--check-platforms` 还要查询所有平台的依赖）。pypi.org 慢时可以设置 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`。

步骤：

1. 修改 `cod_agent/__init__.py` 中的 `__version__`（见第 6 节），提交。
2. 运行 COD-Agent 相关测试：

   ```sh
   uv run pytest -q tests/unit/test_cod_agent_*.py tests/providers/test_cod_agent_*.py tests/unit/test_release_contract.py
   ```

3. 构建（`--base-url` 是这个版本的文件将来所在目录的 **https** 地址，必须包含版本号）：

   ```sh
   uv run python scripts/build_cod_agent_release.py \
       --base-url https://lab.cs.tsinghua.edu.cn/cod-agent/releases/2026.12.0 \
       --out /tmp/cod-agent-2026.12.0 \
       --check-platforms
   ```

   构建脚本不会修改仓库：wheel 在临时目录中构建，输出只写到 `--out`（必须是仓库外的新目录或空目录）。它会依次检查：
   - `uv.lock` 与 `pyproject.toml` 一致（`uv lock --check --offline`，不会改写锁文件）；
   - wheel 满足 `scripts/check_release_artifacts.py` 的发布约定，且包含 `cod_agent` 包和 `cod-agent = cod_agent.cli:main` 入口，`cod_agent.__version__` 与源码一致；
   - 约束文件只有精确的版本号；
   - `--check-platforms`：Windows x64（Python 3.11）、Windows ARM64（3.12）、macOS x64/ARM64、Linux x64/ARM64（3.11）都能只用二进制 wheel 解析，且解析结果与约束一致（推荐每次发布都加）；
   - 安装脚本渲染后没有残留占位符、填入的值不含引号等危险字符、`install.ps1` 为纯 ASCII、`install.sh` 通过 `sh -n`（有 dash、bash 时也检查）。

   `--allow-dirty` 只用于本地试验（`release.json` 会记录 `git_dirty: true`），不要发布这样的构建；`--skip-wheel-contract` 同理。
4. 本地试装：按 [install/README.md](../../install/README.md) 的“Testing a release locally”一节，用 `127.0.0.1` 的临时 HTTP 服务和临时目录试装，确认 `cod-agent --version` 输出新版本。条件允许时，在一台真实的 Windows 电脑上用 `install.ps1` 再试一次。
5. 把输出目录交给负责课程网站的助教按第 3 节上传。构建脚本和本手册都不负责上传。

## 3. 课程网站上的目录结构

建议的布局（以 `https://lab.cs.tsinghua.edu.cn/cod-agent/` 为例，实际地址以课程网站为准）：

```text
cod-agent/
├── install.sh            ← 当前版本 releases/<版本>/install.sh 的副本（学生使用的固定地址）
├── install.ps1           ← 当前版本 releases/<版本>/install.ps1 的副本
└── releases/
    ├── 2026.12.0/        ← 一个版本一个目录，上传后不再修改
    │   ├── agent_libos-1.6.0-py3-none-any.whl
    │   ├── constraints.txt
    │   ├── install.sh
    │   ├── install.ps1
    │   ├── release.json
    │   └── SHA256SUMS
    └── 2026.12.1/
        └── …
```

学生命令中使用固定地址：

```text
curl -fsSL https://lab.cs.tsinghua.edu.cn/cod-agent/install.sh | sh
powershell -ExecutionPolicy ByPass -c "irm https://lab.cs.tsinghua.edu.cn/cod-agent/install.ps1 | iex"
```

固定地址上的两个脚本里写的是版本目录的地址，所以学生下载到的 wheel 总是那个版本目录里不可变的文件。

发布顺序：

1. 先上传整个版本目录 `releases/<版本>/`，在服务器上运行 `sha256sum -c SHA256SUMS`；
2. 用浏览器或 `curl` 确认版本目录里的文件都能通过 https 下载；
3. 最后再用该版本的 `install.sh`、`install.ps1` 覆盖固定地址上的两个副本。

其他注意事项：

- 已发布的版本目录不要覆盖或删除（可能有学生正在安装；代理和浏览器也可能缓存了旧文件）。改动一律发新版本号；
- 回退：用旧版本目录里的两个安装脚本覆盖固定地址上的副本即可，学生重新运行安装命令就会装回旧版本；
- 固定地址上的两个脚本建议设置 `Cache-Control: no-cache`（或很短的缓存时间），版本目录可以长期缓存；
- `.sh`、`.ps1` 按 `text/plain` 提供即可；`install.ps1` 是纯 ASCII，不受字符集设置影响。服务器没有为 `.ps1` 配置类型、按 `application/octet-stream` 发送也可以：Windows PowerShell 5.1 和 PowerShell 7 的 `irm` 都会返回文本（已在 Windows 上实测）；
- 只提供 https。安装脚本也只接受 https 的发布地址（`http://` 只允许 `127.0.0.1`/`localhost`，用于本地测试）；
- 核对线上脚本：`curl -fsSL https://lab.cs.tsinghua.edu.cn/cod-agent/install.sh | grep -E "VERSION=|WHEEL_SHA256="`，与 `release.json` 中的版本和 `wheel_sha256` 对照。

## 4. 课程模型网关（`cod_agent/course.toml`）

如果课程提供统一的模型网关，可以在 `cod_agent/course.toml` 中配置 `[gateway]`，`cod-agent setup` 会把它作为第一个选项。仓库中的默认文件把这一节注释掉了，此时学生自己选择服务商。

```toml
[gateway]
name = "课程模型网关"
base_url = "https://gateway.example.edu.cn/v1"
model = "course-default"
api_mode = "chat"
context_window = 131072
key_hint = "使用课程发放的个人密钥"
homepage = "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/"
notes = ["每人每天有调用额度，超出后请改用自己的服务商。"]
```

| 字段 | 说明 |
| --- | --- |
| `name` | 向导中显示的名称 |
| `base_url` | OpenAI 兼容接口地址，必须是 `https://`，不能带用户名、密码或查询参数 |
| `model` | 默认模型名，学生可以在向导中修改 |
| `api_mode` | 只支持 `"chat"`（Chat Completions）；其他值会让这一节被忽略 |
| `context_window` | 模型的上下文窗口（token 数），请按网关实际值填写。至少 32768（助手的说明和工具描述就占约 2 万 token），建议 65536 以上；更小的值不会自动调大，学生运行 `cod-agent setup` 时会看到明确的错误 |
| `key_hint` | 告诉学生密钥从哪里获得 |
| `homepage` | 可选，说明页面地址，向导在密钥提示之后显示 |
| `notes` | 可选，字符串列表，向导中逐条显示 |

注意：

- **不要把任何密钥写进 `course.toml`**：它会随 wheel 公开分发。学生在 `cod-agent setup` 中输入自己的密钥；
- 读取顺序：环境变量 `COD_AGENT_COURSE_FILE` 指向的文件 → 学生配置目录中的 `course.toml`（Windows `%APPDATA%\COD-Agent\`，macOS `~/Library/Application Support/COD-Agent/`，Linux `~/.config/cod-agent/`）→ wheel 中的 `cod_agent/course.toml`。随版本发布时修改仓库里的文件并按第 6 节升级版本号；临时调整也可以单独把 `course.toml` 发给学生放进配置目录，无需重新发布；
- 验证：`cod-agent setup --provider course --key-env <存放测试密钥的环境变量>`，再运行 `cod-agent doctor`。

## 5. 维护排障知识卡片（`cod_agent/knowledge/`）

助手在回答时会检索两类资料：课程文档的公开搜索索引（学生运行 `cod-agent docs update` 或 `/docs` 时从课程网站下载，不随 wheel 分发），以及随 wheel 分发的知识卡片：

```text
cod_agent/knowledge/
├── policy.md             ← 使用规则（/policy 显示的内容）
├── labs/<实验>.md        ← 每个实验的目标、关键文件与信号、常见症状
└── symptoms/<id>.md      ← 按症状组织的排障卡片
```

每张卡片以 front matter 开头。下面是症状卡片 `symptoms/pll-lock-reset.md` 的开头（关键词有删减，正文只列出标题）：

```markdown
---
id: pll-lock-reset
title: PLL 锁定前的激励被复位吞掉（前约 2 µs）
labs: [ex0, lab2, lab3, lab4, lab5, lab6]
keywords: [PLL, locked, 复位, 按键丢失]
verified: true
---

## 症状
## 原因
## 如何确认
## 怎么改的方向（不给代码）
## 相关
```

发布构建会运行 `python -m cod_agent.knowledge --check`（规则在 `cod_agent/knowledge/__init__.py` 中），只要有一条不满足，构建就会停止：

- 卡片只能是 `policy.md`、`labs/<实验>.md` 和 `symptoms/<id>.md`；
- front matter 每项占一行，写成 `键: 值`，只能是 `id`、`title`、`labs`、`keywords`、`verified` 五项并按这个顺序；可以再加第六项 `kind`，但必须与所在目录一致。不支持 `related`、`summary` 等其他字段；
- `id` 必须与文件名（不含 `.md`）相同，只用小写字母、数字和连字符；`title` 用中文，不超过 64 个字符；`verified` 只能是 `true` 或 `false`；
- `labs` 从 `ex0`、`lab1`～`lab6`、`ex2` 中选，按这个顺序写。症状卡片至少写一个实验，适用于所有实验时把 8 个都写上；实验卡片只写它自己；
- `keywords` 写学生可能使用的说法（中英文都写），3～24 个，不能重复（不分大小写），每个不超过 48 个字符；
- 标题和关键词都不能以 `-`、`*`、`&`、`!`、`@`、引号等 YAML 符号开头，不能含“冒号加空格”或“空格加 `#`”；关键词里也不能有 `, [ ] { } : ? #`；
- 症状卡片的二级标题必须正好是上面五个，顺序相同；实验卡片是“目标与交付物”“关键文件与信号”“常见症状 → 可能原因 → 如何取证”“本地复现建议”“助手不代写的部分”“相关文档”；
- 文件大小上限（UTF-8 字节数）：症状卡片 3072，实验卡片 6144，`policy.md` 2048；
- 相关卡片写在正文的 `- 卡片：id、id` 一行，列出的卡片必须存在，实验卡片只能列症状卡片；课程文档链接只写到页面，以 `/` 结尾，不带 `#` 锚点，例如 `https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/`；
- 代码块必须标明语言，只能是 `text`、`shell`、`console`、`powershell` 或 `tcl`，内容不能是 HDL 代码；
- 症状卡片共 20～40 张（目前 30 张），`REQUIRED_SYMPTOM_IDS` 中列出的卡片不能删除；
- `index.json` 由卡片生成，不要手改。

其他要求：

- `verified: true` 只用于在真实工具或板子上复现确认过的内容；推测的内容写 `false`，并在正文中注明“未实测”；
- 卡片必须是原创内容：课程网站文本保留所有权利，不要复制原文，引用时写文档路径或文件行号；
- 卡片只写现象、原因、取证方法和修改方向，不写可以直接提交的实现代码；实验卡片和症状卡片都至少引用一篇课程文档；
- 修改后先运行 `uv run python -m cod_agent.knowledge --write`（重新生成 `index.json`，然后检查全部卡片），再运行 `uv run pytest -q tests/unit/test_cod_agent_knowledge.py tests/unit/test_cod_agent_docs_index.py tests/providers/test_cod_agent_docs_tools.py`，并在一个实验仓库里用 `cod-agent` 试问一次。知识卡片随 wheel 发布，改动需要发新版本（见第 6 节）。

## 6. 版本号

- `cod_agent/__init__.py` 中的 `__version__`（日历版本 `年.月.序号`，如 `2026.12.0`）是 COD-Agent 的版本：`cod-agent --version`、AI 使用记录中的 `tool` 字段、安装缓存目录名和发布目录名都用它；
- 助手镜像 ID 是 `cod-tutor:<__version__>`（`cod_agent/config.py` 中的 `TUTOR_IMAGE_ID`），因此**提示词（`cod_agent/prompts/`）、工具（`cod_agent/tools/`、`cod_agent/image.py`）、知识卡片或 `course.toml` 有任何改动，都要升级 `__version__`**，这样新旧行为不会共用同一个镜像 ID；学生下次启动时程序会自动登记新镜像；
- `pyproject.toml` 中的 `version` 是 Agent libOS 的版本，独立于 COD-Agent；wheel 文件名跟随它，所以不同 COD-Agent 版本的 wheel 可能同名。安装脚本按 COD-Agent 版本分目录缓存并强制重装，可以正确更新；
- 已发布的版本号不要重复使用（见第 3 节）；
- 学生升级后第一次启动时，旧版本中没有结束或等待下一条消息的对话会被关闭（显示“已停止：助手已更新”），之前的对话仍然可以查看；学生的下一条消息开始新对话，不带旧上下文。`.cod-agent/ai-usage.jsonl` 不受影响。

AI 使用记录（`.cod-agent/ai-usage.jsonl`）每行一个 JSON 对象，`v` 是格式版本（目前为 1），`tool` 是写入时的 COD-Agent 版本。一轮对话可能有多行，按 `turn` 字段归组：`kind` 为 `input` 的行在学生发送消息时写入（`question`；助手工作期间补充的消息也是 `input`），`clarification` 是学生对助手追问的回答或拒绝回答（`prompt`、`answer`、`declined`），`turn` 在这一轮结束时写入（`answer`、`status`、`files_written`、`usage`）。没有 `kind` 字段的行（早期版本写的）按 `turn` 处理。只有 `input` 没有 `turn` 的一轮是没有结束的（例如学生中途退出），导出时标为“未完成”。自己写脚本读取这个文件时，请按 `turn` 归组，不要把每一行当作一轮。

## 7. 已知限制

- Windows 安装脚本只在 GitHub Actions 的 Windows 虚拟机上实测过（`.github/workflows/cod-agent-windows-install.yml`）：x64 的 Windows Server 2025 和 ARM64 的 Windows 11，分别从“命令提示符”经 Windows PowerShell 5.1 运行和在 PowerShell 7 中运行，覆盖 uv 自举、ARM64 改用 Python 3.12、写入用户 PATH、含中文和空格的 `COD_AGENT_HOME`、重复安装和卸载。这些虚拟机是英文系统、管理员账户、境外网络，所以中文系统、普通用户账户、含中文的用户名、OneDrive 同步目录、杀毒软件、校园网和 TUNA/南京大学镜像都没有在 Windows 上测过；
- 在英文系统的 Windows 上，把 `cod-agent` 的输出重定向到文件或管道时，中文会显示为 `?`（直接在终端窗口里显示正常；中文系统的代码页可以表示这些文字）；
- 课程的 MCP 服务（云平台板卡、Vivado 等）没有接入 COD-Agent，助手不能操作板子、Vivado 或评测，这些仍由学生自己完成；
- 安装需要访问 `astral.sh`（仅在学生没有 uv 时）、清华 TUNA PyPI 镜像和南京大学 Python 镜像；南京大学镜像同步 python-build-standalone 新版本可能滞后，此时安装脚本自动改用 uv 的官方下载源（在校外可能较慢）；
- 构建时 `--check-platforms` 默认查询 pypi.org；若要确认 TUNA 镜像已同步全部依赖版本，构建时设置 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；
- 没有自动更新提醒，学生需要重新运行安装命令才能更新；
- API Key 以 JSON 文件保存在学生的配置目录中（macOS/Linux 上仅本人可读，Windows 上依赖用户目录的权限），没有使用系统钥匙串；
- 课程文档索引依赖课程网站 MkDocs 生成的 `search/search_index.json`，网站改版后需要检查 `cod_agent/docs_index.py`；
- 只验证过 glibc 的 Linux（x86_64、aarch64 的依赖解析）；其他发行版和架构未测试；
- 仿真器不在操作系统沙箱里运行。助手只能用固定的命令行和工作目录调用 iverilog、vvp 和 verilator，只能在 `.cod-agent/work/` 下写文件；它写的测试平台在运行前经过文本层面的筛查：不能调用系统命令（`$system`、DPI、Verilator 的 `$c`），不能定义宏，文件名必须写成字面路径，写入只能落在 `.cod-agent/work/`，传给模块参数的常量也拼不出路径（参数类型不超过 32 位，例化时覆盖的参数只能用常量和本文件声明的参数）。这种筛查不能代替沙箱；学生自己的代码只检查是否调用系统命令。课程工具运行时的 HOME 是 `.cod-agent/home/`，助手不能写这个目录。
