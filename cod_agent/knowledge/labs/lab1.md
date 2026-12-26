---
id: lab1
title: 实验 1：汇编语言与监控程序
labs: [lab1]
keywords: [汇编, assembly, 监控程序, supervisor, kernel, term.py, QEMU, make sim, Fibonacci, 斐波那契, WRITE_SERIAL, 0x80400000, jr ra, A 命令, G 命令, D 命令, pyserial]
verified: false
---

## 目标与交付物
- 在 QEMU 中运行监控程序 kernel，用 term 连接它，掌握 A、F、D、U、G、R 等命令。
- 用 RISC-V 汇编完成三个程序：前 10 个 Fibonacci 数（前两项为 1）存入 `0x80400000` 起的 10 个字；从终端输出 ASCII 可见字符 `0x21`~`0x7E`；第 60 个 Fibonacci 数存入 `0x80400000` 起的 8 个字节。结果用 D 命令检查。
- 实验报告（汇编代码、过程截图）、监控程序与 term 的代码分析报告、思考题。
- 实验 1 可使用基础版监控程序 19 条指令以外的 RV32I 指令，建议保留反汇编。实验 5 只要求指定程序的 8 条指令。参加大实验（实验 6）时，须实现实验 1 程序实际用到的额外指令，随程序一并验收。

## 关键文件与信号
- 监控程序仓库 supervisor-rv（评测使用 v1.19）：`kernel/`（汇编源码与 Makefile）、`term/term.py`（需要 Python 3 和 pyserial）、`README.md`（指令列表、地址空间、命令说明，必读）。
- 启动：Linux/macOS 在 `kernel` 目录执行 `make sim`，再运行 `python3 term.py -t 127.0.0.1:6666`；Windows 工具包用 `编译 Kernel 并启动模拟器.cmd` 和 `启动 Term 并连接模拟器.cmd`。
- 基础版地址空间：`0x80000000`-`0x800FFFFF` 监控程序代码，`0x80100000`-`0x803FFFFF` 用户程序代码，`0x80400000`-`0x807EFFFF` 用户数据，`0x807F0000` 起是监控程序数据（用户寄存器保存在这里）。
- 串口：数据寄存器 `0x10000000`，状态 `0x10000005`（bit 5 为 1 表示可以发送，bit 0 为 1 表示收到数据）。
- 用户程序以 `jr ra` 结束才能回到监控程序；正常返回后 term 打印 `elapsed time`。

## 常见症状 → 可能原因 → 如何取证
- `make` 找不到 `riscv64-unknown-elf-gcc`，或 term 打印 `Couldn't run ...` 后退出 → 工具链前缀或 PATH 不对 → 卡片 riscv-toolchain-prefix。
- `Address already in use`，或 term 打印 `Failed to establish TCP connection` → 旧 QEMU 没退出、端口被占用或 QEMU 没启动 → 卡片 term-port-in-use。
- term 连上后迟迟不出现 `>>` 提示 → 欢迎语已被上一次连接读走 → 重连时加 `-c`。
- term 提示 `You MUST use Python3 to run terminal.`，或 A 命令生成的地址异常 → 用了 Python 2（2020 问答第 17 条）→ 用 Python 3 运行；Python 3.11 及以上要在 venv 里安装 pyserial（见 README）。
- G 命令一直不返回 → 程序末尾没有 `jr ra`；或者调用 `WRITE_SERIAL` 等子程序时 `ra` 被覆盖而没有保存，`jr ra` 跳回了自己的代码 → 用 U 命令反汇编自己的程序，检查每次 `jal`/`call` 前后 `ra` 是否保存和恢复。基础版监控程序没有超时保护，只能重启 QEMU；带中断的版本会打印 `killed timeout program.`。
- `jal ra, 0x800003dc` 这类写法跳不到目标 → 汇编器只认标号，不认绝对地址（2020 问答第 13 条）→ 跳转用标号；串口函数复制到自己的程序里调用，不要跳进内核（第 18 条）。
- 输出的字符缺失或乱序 → 写数据寄存器前没有轮询状态位，或循环变量用了 `t0`/`t1`（实验 1 文档给出的 `WRITE_SERIAL` 会改写这两个寄存器）→ 检查调用前后这两个寄存器的用途。
- D 命令看到的结果不对 → 起始地址、存储宽度（`sw`/`sb`）或 64 位结果高低两个字的顺序不对 → 先手算前几项，再对照 D 命令输出；RISC-V 是小端序。
- 监控程序本身被写坏 → 基础版没有保护，A 命令写进了 `0x80000000`-`0x800FFFFF` → 用户程序放在 `0x80100000` 起。

## 本地复现建议
1. env_check：检查工具链前缀、QEMU、make 是否可用；Python 3 和 pyserial 要在运行 term.py 的终端或 venv 里自己确认。
2. explain_log：粘贴 make、QEMU 或 term 的完整报错。
3. rv32_decode：把 U 命令或 objdump 输出中的机器码交给它，核对跳转目标、立即数和寄存器。
4. 较长的程序可以先离线汇编成 ELF 再反汇编检查，命令可参考实验 5 的“程序和二进制文件”一节。

## 助手不代写的部分
三个汇编程序、代码分析报告和思考题都由你完成。助手可以解释指令语义、调用约定（`ra` 和临时寄存器）、轮询串口的流程和 term 命令的用法，帮你译码机器码、读懂报错，但不会给出可以直接提交的程序。

## 相关文档
- [实验 1](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/lab1/)、[监控程序和终端程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)
- [大实验指令范围](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab6/lab6/)
- [硬件平台模拟环境](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/emulator/)、[RISC-V 汇编语言程序的调试](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/riscv-assembly/)、[RISC-V 指令概况](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/riscv-inst/)
- [程序和二进制文件](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/program/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2023 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2023/)
- 卡片：riscv-toolchain-prefix、term-port-in-use、gcc-zicsr-misa-spec、supervisor-version-mismatch
