# COD-Agent 助教手册

本手册面向课程助教，说明如何构建 COD-Agent 安装包并发布到网络学堂的课程文件、维护排障知识卡片，以及目前已知的限制。学生使用说明见 [student-guide.md](student-guide.md)；安装脚本模板的细节见 [install/README.md](../../install/README.md)。

## 1. 发布物是什么

COD-Agent 的代码在仓库的 `cod_agent/` 包中，和 Agent libOS 核心 `agent_libos/` 打在同一个 wheel 里（`agent_libos-<Agent libOS 版本>-py3-none-any.whl`）。学生用 uv 把它安装成一个 uv 工具（工具名 `agent-libos`），得到 `cod-agent` 命令（另有 `agent-libos`、`agent-libos-gui-server`、`agent-libos-migrate-tool-groups` 三个核心命令）。

每个版本发布一个压缩包 `COD-Agent-<版本>.zip`，放在网络学堂的课程文件中。压缩包里只有一个文件夹 `COD-Agent-<版本>/`：

| 文件 | 说明 |
| --- | --- |
| `agent_libos-<版本>-py3-none-any.whl` | wheel |
| `constraints.txt` | 由 `uv.lock` 导出的依赖版本约束（不含 dev 依赖和任何 extra） |
| `install.cmd` | Windows 入口，学生双击运行：用系统自带的 Windows PowerShell 5.1 以 `-ExecutionPolicy Bypass -File` 运行同一文件夹里的 `install.ps1`，结束后暂停，方便学生看清结果（纯 ASCII、CRLF 换行） |
| `install.ps1` | Windows 安装脚本（纯 ASCII），内嵌文件名、版本和 wheel、约束文件的 SHA-256 |
| `install.sh` | macOS / Linux 安装脚本（`sh install.sh`），内容同上 |
| `README.txt` | 中文安装说明（UTF-8 带 BOM、CRLF 换行，Windows 记事本可以直接打开） |
| `student-guide.md` | 学生手册 |
| `course-docs/search_index.json` | 课程实验文档网站的 MkDocs 搜索索引，构建时下载 |
| `course-docs/source.json` | 索引的来源地址、下载时间、ETag、SHA-256、页数和“仅供课程内部使用”的声明 |
| `release.json` | 发布清单（`schema` 为 `cod-agent-release/2`）：COD-Agent 和 Agent libOS 版本、构建时间、git 提交、wheel 和约束文件的 SHA-256、课程文档索引的来源和下载时间、安装参数、构建环境、每个文件的大小和 SHA-256 |
| `SHA256SUMS` | 文件夹里其他文件的 SHA-256（相对路径，在文件夹里运行 `sha256sum -c SHA256SUMS` 可校验） |

安装程序只信任脚本里写死的 SHA-256：wheel 或约束文件损坏、不完整（压缩包没下载完、没有完整解压）时，安装在第 2 步（校验安装包里的文件）失败退出，此时还没有安装 uv、Python 或 COD-Agent，也没有改动 PATH 和 shell 配置文件。课程文档索引在最后一步用 `cod-agent docs import` 导入学生的缓存目录；导入失败只给出提示，不影响安装。

课程文档索引的版权归课程所有，只随课程文件里的安装包分发，仅供课程内部使用（`README.txt` 和 `source.json` 中附有声明）。**不要把它提交到公开的代码仓库，也不要放进 CI 产物**：仓库和 CI 只使用 `tests/fixtures/cod_agent/docs/` 里的虚构索引。

## 2. 构建一个版本

准备：

- 一个干净的仓库检出，位于要发布的提交（构建脚本会拒绝有未提交或未跟踪文件的工作区）；
- uv 0.8 或更新版本（2026-12 用 uv 0.13.10 验证过），并已运行 `uv sync --frozen`（发布检查要用开发环境里的 `packaging`）；
- 构建时需要访问软件包索引（下载 hatchling；`--check-platforms` 还要查询所有平台的依赖）和课程网站（下载课程文档索引）。pypi.org 慢时可以设置 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；需要代理时设置 `HTTPS_PROXY`。

步骤：

1. 修改 `cod_agent/__init__.py` 中的 `__version__`（见第 6 节），提交。
2. 运行 COD-Agent 相关测试：

   ```sh
   uv run pytest -q tests/unit/test_cod_agent_*.py tests/providers/test_cod_agent_*.py tests/unit/test_release_contract.py
   ```

3. 构建：

   ```sh
   uv run python scripts/build_cod_agent_release.py --out /tmp/cod-agent-2026.12.1 --check-platforms
   ```

   构建脚本不会修改仓库：wheel 在临时目录中构建，输出只写到 `--out`（必须是仓库外的新目录或空目录），包括 `COD-Agent-<版本>/` 文件夹和同名的 `.zip`。它会依次检查：
   - 知识卡片和生成的 `index.json`（`python -m cod_agent.knowledge --check`）；
   - 课程文档索引是有效的 MkDocs 搜索索引（默认从 `https://lab.cs.tsinghua.edu.cn/cod-lab-docs/search/search_index.json` 下载；网络不通时可以先用浏览器下载这个文件，再用 `--docs-index <文件>` 指定，此时以文件的修改时间作为下载时间；`--no-docs` 构建不带文档索引的安装包，学生安装后需要自己运行 `cod-agent docs update`）；
   - `uv.lock` 与 `pyproject.toml` 一致（`uv lock --check --offline`，不会改写锁文件）；
   - wheel 满足 `scripts/check_release_artifacts.py` 的发布约定，且包含 `cod_agent` 包和 `cod-agent = cod_agent.cli:main` 入口，`cod_agent.__version__` 与源码一致；
   - 约束文件只有精确的版本号；
   - `--check-platforms`：Windows x64（Python 3.11）、Windows ARM64（3.12）、macOS x64/ARM64、Linux x64/ARM64（3.11）都能只用二进制 wheel 解析，且解析结果与约束一致（推荐每次发布都加）；
   - 安装脚本渲染后没有残留占位符、填入的值不含引号等危险字符、`install.ps1` 和 `install.cmd` 为纯 ASCII（`install.cmd` 的提示文字里不能有 `%`、`!`）、`install.sh` 通过 `sh -n`（有 dash、bash 时也检查）；压缩包里的文件名都是 ASCII，`install.sh` 保留可执行权限。

   最后一行输出压缩包的 SHA-256。`--allow-dirty` 只用于本地试验（`release.json` 会记录 `git_dirty: true`），不要发布这样的构建；`--skip-wheel-contract` 同理。
4. 本地试装：把压缩包解压到临时目录，按 [install/README.md](../../install/README.md) 的“Testing a bundle locally”一节用临时 HOME 运行 `sh install.sh`，确认 `cod-agent --version` 输出新版本、`cod-agent docs status` 显示已导入的课程文档索引。条件允许时，在一台真实的 Windows 电脑上解压后双击 `install.cmd` 再试一次。修改安装脚本后，仓库的 Windows CI（`.github/workflows/cod-agent-windows-install.yml`）会在 x64 和 ARM64 的 Windows 上自动试装。
5. 按第 3 节上传。构建脚本和本手册都不负责上传。

## 3. 发布到网络学堂课程文件

- 上传构建输出里的 `COD-Agent-<版本>.zip`。不要上传解压后的文件夹，也不要自己重新打包：重新打包可能丢掉 `install.sh` 的可执行权限，或把文件夹名、文件名打成 Windows 上会乱码的编码；
- 文件说明里写明版本号、发布日期、压缩包的 SHA-256（构建脚本最后一行输出），以及“仅供本课程内部学习使用，请勿转发”；
- 每个版本的文件名都带版本号。新版本上传后，可以删除旧版本，或在说明里标明“旧版本”；
- 通知学生更新：下载新的压缩包，解压后再运行一次其中的安装程序（Windows 双击 `install.cmd`，macOS/Linux 运行 `sh install.sh`）；
- 回退：重新上传旧版本的压缩包，学生用它重新安装即可装回旧版本；
- 已经发出的版本号不要用于内容不同的压缩包，改动一律发新版本号。

## 4. 模型服务

COD-Agent 不预设服务商，也没有课程模型网关：学生在 `cod-agent setup` 中自己填写任何兼容 OpenAI Chat Completions 接口的服务地址（`https://`）、模型名称、上下文窗口和 API Key。

- 上下文窗口默认 `262144`，允许 `32768` 至 `2000000` 个 token。说明和工具描述约占 2 万 token。`k`、`M` 分别乘以 1000、1000000，例如 `256k` 表示 `256000`。请用整数填写模型的精确上限，避免因设得过大而超出服务商允许的上下文长度。学生可重新运行 `cod-agent setup` 调整。
- 密钥按服务地址的主机名（含端口）分别保存在学生的配置目录里，换服务时不会把已保存的密钥发给另一个服务；
- 每轮对话的调用上限在 `cod_agent/config.py` 中：模型调用 360 次、工具调用 720 次（软上限，超出后助手会被要求收尾，再超出约四分之一时停止），每个助手进程累计 12000 次模型调用、30000 次工具调用。改动后要升级版本号；
- 验证一个服务：`cod-agent setup --base-url <服务地址> --model <模型名称> --key-env <存放测试密钥的环境变量>`，再运行 `cod-agent doctor`。

## 5. 维护排障知识卡片

助手在回答时会检索两类资料：课程文档的搜索索引（随课程文件里的安装包分发，安装时导入；学生也可以运行 `cod-agent docs update` 或 `/docs` 从课程网站更新；不随 wheel 分发，也不在代码仓库里），以及随 wheel 分发的知识卡片：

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

- `cod_agent/__init__.py` 中的 `__version__`（日历版本 `年.月.序号`，如 `2026.12.0`）是 COD-Agent 的版本：`cod-agent --version`、AI 使用记录中的 `tool` 字段、安装包的文件夹名和压缩包文件名都用它；
- 助手镜像 ID 是 `cod-tutor:<__version__>`（`cod_agent/config.py` 中的 `TUTOR_IMAGE_ID`），因此**提示词（`cod_agent/prompts/`）、工具（`cod_agent/tools/`、`cod_agent/image.py`）、知识卡片或调用上限有任何改动，都要升级 `__version__`**，这样新旧行为不会共用同一个镜像 ID；学生下次启动时程序会自动登记新镜像；
- `pyproject.toml` 中的 `version` 是 Agent libOS 的版本，独立于 COD-Agent；wheel 文件名跟随它，所以不同 COD-Agent 版本的 wheel 可能同名。安装脚本总是强制重装（`uv tool install --force --reinstall-package`），可以正确更新；
- 已发布的版本号不要重复使用（见第 3 节）；
- 学生升级后第一次启动时，旧版本中没有结束或等待下一条消息的对话会被关闭（显示“已停止：助手已更新”），之前的对话仍然可以查看；学生的下一条消息开始新对话，不带旧上下文。`.cod-agent/ai-usage.jsonl` 不受影响。

AI 使用记录（`.cod-agent/ai-usage.jsonl`）每行一个 JSON 对象，`v` 是格式版本（目前为 1），`tool` 是写入时的 COD-Agent 版本。一轮对话可能有多行，按 `turn` 字段归组：`kind` 为 `input` 的行在学生发送消息时写入（`question`；助手工作期间补充的消息也是 `input`），`clarification` 是学生对助手追问的回答或拒绝回答（`prompt`、`answer`、`declined`），`turn` 在这一轮结束时写入（`answer`、`status`、`files_written`、`usage`）。没有 `kind` 字段的行（早期版本写的）按 `turn` 处理。只有 `input` 没有 `turn` 的一轮是没有结束的（例如学生中途退出），导出时标为“未完成”。自己写脚本读取这个文件时，请按 `turn` 归组，不要把每一行当作一轮。

## 7. 已知限制

- Windows 安装程序只在 GitHub Actions 的 Windows 虚拟机上实测过（`.github/workflows/cod-agent-windows-install.yml`）：x64 的 Windows Server 2025 和 ARM64 的 Windows 11 上，把压缩包解压到路径含中文和空格的文件夹、给文件加上浏览器下载时的“网络标记”（Mark of the Web），分别经 `install.cmd`（Windows PowerShell 5.1）和在 PowerShell 7 中运行 `install.ps1`，覆盖 uv 自举、ARM64 改用 Python 3.12、写入用户 PATH、导入课程文档索引、含中文和空格的 `COD_AGENT_HOME`、重复安装、未解压就运行 `install.cmd` 的提示和卸载。这些虚拟机是英文系统、管理员账户、境外网络，并且从命令行启动安装程序，所以双击时的 SmartScreen 提示、中文系统、普通用户账户、含中文的用户名、OneDrive 同步目录、杀毒软件、校园网和 TUNA/南京大学镜像都没有在 Windows 上测过；
- 在英文系统的 Windows 上，把 `cod-agent` 的输出重定向到文件或管道时，中文会显示为 `?`（直接在终端窗口里显示正常；中文系统的代码页可以表示这些文字）；
- 课程的 MCP 服务（云平台板卡、Vivado 等）没有接入 COD-Agent，助手不能操作板子、Vivado 或评测，这些仍由学生自己完成；
- 安装包不含 uv、Python 和依赖包，安装时需要联网：`astral.sh` 和 `github.com`（仅在学生没有 uv 时，uv 的官方安装程序从 GitHub 下载 uv）、清华 TUNA PyPI 镜像和南京大学 Python 镜像；南京大学镜像同步 python-build-standalone 新版本可能滞后，此时安装脚本自动改用 uv 的官方下载源（在校外可能较慢）；
- 构建时 `--check-platforms` 默认查询 pypi.org；若要确认 TUNA 镜像已同步全部依赖版本，构建时设置 `UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；
- 没有自动更新提醒，学生需要从课程文件下载新的安装包重新安装才能更新；
- 安装包没有代码签名：Windows 上双击 `install.cmd` 时可能出现 SmartScreen 提示（“更多信息”→“仍要运行”，`README.txt` 中有说明）；macOS 上用 `sh install.sh` 运行，不经过 Gatekeeper；
- API Key 以 JSON 文件保存在学生的配置目录中（macOS/Linux 上仅本人可读，Windows 上依赖用户目录的权限），没有使用系统钥匙串；
- 课程文档索引依赖课程网站 MkDocs 生成的 `search/search_index.json`，网站改版后需要检查 `cod_agent/docs_index.py`；
- 只验证过 glibc 的 Linux（x86_64、aarch64 的依赖解析）；其他发行版和架构未测试；
- 仿真器不在操作系统沙箱里运行。助手只能用固定的命令行和工作目录调用 iverilog、vvp 和 verilator，只能在 `.cod-agent/work/` 下写文件；它写的测试平台在运行前经过文本层面的筛查：不能调用系统命令（`$system`、DPI、Verilator 的 `$c`），不能定义宏，文件名必须写成字面路径，写入只能落在 `.cod-agent/work/`，传给模块参数的常量也拼不出路径（参数类型不超过 32 位，例化时覆盖的参数只能用常量和本文件声明的参数）。这种筛查不能代替沙箱；学生自己的代码只检查是否调用系统命令。课程工具运行时的 HOME 是 `.cod-agent/home/`，助手不能写这个目录。
