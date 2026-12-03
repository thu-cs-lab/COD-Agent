---
id: riscv-toolchain-prefix
title: 找不到 RISC-V 工具链（前缀不同、PATH 或架构不对）
labs: [lab1, lab5, lab6, ex2]
keywords: [GCCPREFIX, riscv64-unknown-elf, riscv64-elf, 工具链, toolchain, not found, Couldn't run, PATH, term.py, ELF not found, libpixman, 架构不匹配]
verified: true
---

## 症状
- `make` 报 `riscv64-unknown-elf-gcc: not found`（或类似的“找不到命令”）。
- term 连上之后打印 `Couldn't run riscv64-unknown-elf-as` 和 `Please check your PATH env ...`，然后直接退出（它启动时会检查 as、objdump、objcopy 三个工具）。
- Linux 下运行工具链报 `ELF: not found`、`Syntax error: ")" unexpected`；运行 QEMU 报缺少 `libpixman-1.so.0`。

## 原因
- kernel 的 Makefile 和 term.py 默认都使用前缀 `riscv64-unknown-elf-`。不同来源的工具链前缀不同：例如 Homebrew 安装的是 `riscv64-elf-`；Linux 发行版的 `gcc-riscv64-unknown-elf` 包则是默认前缀。
- 工具链所在目录没有加入 PATH。
- 下载的工具链与系统架构不符（例如在 ARM 的 Linux 上运行 x86_64 的工具链），系统把它当成脚本执行而报语法错误；QEMU 缺少系统库时需要安装相应的包。

## 如何确认
```shell
riscv64-unknown-elf-gcc --version
riscv64-elf-gcc --version
```
看哪个前缀可用；Windows 用 `where riscv64-unknown-elf-gcc`，Linux/macOS 用 `which`。也可以用 env_check 检查。

## 怎么改的方向（不给代码）
- make：在命令行指定前缀，例如 `make GCCPREFIX=riscv64-elf-`（命令行变量会覆盖 Makefile 中的默认值）。
- term.py：它读取**环境变量** `GCCPREFIX`。Linux/macOS 用 `export GCCPREFIX=riscv64-elf-`；Windows 命令提示符用 `set GCCPREFIX=...`，PowerShell 用 `$env:GCCPREFIX="..."`。
- 把工具链的 bin 目录加入 PATH；架构不符时换用与系统匹配的版本或发行版的软件包。
- 新版工具链编译带中断/页表的 kernel 还会遇到 zicsr 问题（见 gcc-zicsr-misa-spec）。

## 相关
- 文档：[实验环境与模拟器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/emulator/)、[监控程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)、[2023 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2023/)
- 卡片：gcc-zicsr-misa-spec、term-port-in-use
