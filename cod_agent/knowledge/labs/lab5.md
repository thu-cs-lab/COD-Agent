---
id: lab5
title: 实验 5：运行给定程序的处理器
labs: [lab5]
keywords: [处理器, CPU, 多周期, 流水线, thinpad_top, 目标程序, done!, 5050, 0x13BA, 0x80000100, BaseRAM, BASE_RAM_INIT_FILE, tb.sv, wb_mux_3, lb, sb, beq, 气泡]
verified: false
---

## 目标与交付物
- 多周期或流水线 CPU 只需实现目标程序的 8 条指令 `lui`、`beq`、`lb`、`sb`、`sw`、`addi`、`andi`、`add`。实验 1 用到的额外指令在大实验（实验 6）验收。
- 计算 1+2+…+100，将结果写到 `0x8000_0100`，轮询串口状态发送 `done!`，最后在 `end` 处循环。
- 程序二进制装入 BaseRAM，CPU 复位后从 `0x8000_0000` 取指。预期：串口输出 `done!`，BaseRAM 偏移 `0x100` 处为 `0x13ba`（5050），按字节依次是 `ba 13 00 00`。
- 流水线只需用插入气泡处理冲突，不要求数据旁路。
- CPU 结构图、信号表（多周期另需状态转移表）、内存与串口截图、关键波形；通过自动评测并标记最终版本；思考题。

## 关键文件与信号
- 顶层 `thinpad_top.srcs/sources_1/new/thinpad_top.sv` 只是示例代码，需要大幅修改：直连串口的 9600 波特率收发演示（`:168-170`、`:198-200`）要去掉；SRAM 使能被固定为 1（`:115-121`），要换成 SRAM 控制器的输出；`uart_rdn`/`uart_wrn` 保持为 1（`:123-124`）。
- 复用实验 3 的 `sram_controller`、实验 4 的 `uart_controller` 和 `wb_mux_3`。地址映射：BaseRAM `0x80000000`-`0x803FFFFF`，ExtRAM `0x80400000`-`0x807FFFFF`，串口 `0x10000000`（掩码 `0xFFFF0000`）。`uart_controller` 的 `CLK_FREQ` 默认是 50 MHz，必须改成你实际使用的时钟频率。
- `sim_1/new/tb.sv` 的 `BASE_RAM_INIT_FILE` 填 `.bin` 绝对路径，Windows 反斜杠写成 `\\`。旧版 `817ccb0` 的串口模型默认 115200，无 `$finish`。修订版演示 tb 按 9600 检查回显。CPU 仿真要匹配设计波特率并使用自己的结束条件。
- 二进制：`.text` 链接在 `0x0`、装入 `0x8000_0000`；`beq` 使用相对偏移，所以平移后仍然正确。

## 常见症状 → 可能原因 → 如何取证
- 仿真打印 `Failed to open BaseRAM init file`，取到的指令全是 X → 初始化文件路径不对 → 卡片 base-ram-init-file。
- 综合报多驱动 → 演示用的 `async_transmitter` 等没删干净 → 卡片 multi-driven。
- tb 收到乱码或 `0xfe` 之类的字节 → 演示串口仍在驱动 `txd`，或 `CLK_FREQ` 与实际时钟不一致 → 卡片 tb-uart-baud-mismatch。
- 一直在 `.TESTW1` 循环 → `lb` 读 `0x10000005` 时地址、`SEL` 或取数位置不对 → 卡片 uart-status-byte-lane。
- 读出数据最低字节是 X 或 Z → CPLD 串口没禁用或三态门有问题 → 卡片 sram-tristate-xz。
- 总线停住、PC 不再变化 → 某个请求没有得到 ACK → 卡片 wishbone-stuck-no-ack。
- 5050 没有出现在 `0x100` 处 → 检查 `lui` 的结果是否为 `0x80000000`、`sw` 的地址和 `SEL`，以及字节地址到字地址的转换 → 卡片 sram-byte-word-address。
- `done!` 中有重复或缺失的字符 → 流水线暂停期间重复发起了已经完成的 `sb` 请求（“气泡和冲刷流水线”一节明确要求不要重复发起）；或写回、写内存在暂停时反复生效 → 数一数每条 `sb` 产生几次串口写。
- 某个寄存器被莫名改写 → `sw`、`sb`、`beq` 没有 rd，它们 `[11:7]` 位是立即数的一部分 → 检查写回使能是否只对有 rd 的指令有效。
- 循环次数不对、跳到奇怪的地址 → B 型立即数拼接或符号扩展错误，或分支后的指令没有作废 → 用 rv32_decode 解码 `beq`，手算目标；卡片 branch-flush。
- 流水线中用到旧值 → 数据冲突没有插入足够的气泡 → 卡片 load-use-hazard、forwarding-x0。
- 仿真正确、上板或评测无反应 → 复位后有寄存器为 X，或 CPU 改写了代码区（2022 问答，问答中的“实验 6”即今年的实验 5）→ 卡片 x-propagation、reset-polarity、sim-vs-board。

## 本地复现建议
1. rv32_decode：把 `.bin` 中的指令字逐条译码，确认与目标程序一致。
2. hdl_lint 检查 CPU 和顶层。
3. hdl_simulate（preset cpu）运行 `tb.sv`，设置足够的 stop_ns；`.bin` 由 tb.sv 的 `BASE_RAM_INIT_FILE` 指定（绝对路径，或相对 `.cod-agent/work/run` 的路径）；看 tb 是否依次打印 `d`、`o`、`n`、`e`、`!`。
4. vcd_inspect 查看 PC、当前指令、寄存器写回（使能、rd、数据）和 Wishbone 信号；对照手算的前几十条写回，找出第一处不同。
5. 综合、实现或时序问题用 explain_log 解释日志；卡片 timing-not-met。

## 助手不代写的部分
CPU 的数据通路、控制逻辑、冲突处理和顶层连线都由你完成；二进制文件也由你按文档自行生成。助手可以解释指令语义与编码、流水线暂停与冲刷的思路，帮你译码、读波形、定位第一处偏差，但不会给出 CPU 或其模块的代码。

## 相关文档
- [实验 5](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/lab5/)、[处理器实验概述](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/overview/)、[程序和二进制文件](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/program/)、[SoC 设计](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/soc/)
- [多周期 CPU](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/multi-cycle/)、[流水线 CPU](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline/)、[气泡和冲刷流水线](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-bubbles-flush/)
- [2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[2025 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2025/)
- 卡片：base-ram-init-file、tb-uart-baud-mismatch、uart-status-byte-lane、wishbone-stuck-no-ack、sram-byte-word-address、multi-driven、branch-flush、load-use-hazard、x-propagation、sim-vs-board
