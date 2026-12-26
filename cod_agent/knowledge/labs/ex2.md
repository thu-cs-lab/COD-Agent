---
id: ex2
title: 大实验进阶（ex2）：中断异常、页表、uCore 与 NPU
labs: [ex2]
keywords: [中断, 异常, interrupt, exception, CSR, mtvec, mepc, mcause, mstatus, MPP, MIE, MPIE, mtval, mtime, mtimecmp, CLINT, 页表, Sv32, satp, EN_INT, EN_PAGING, uCore, NPU, rdcycle]
verified: false
---

## 目标与交付物
- 在流水线 CPU 上实现进阶功能，自编汇编程序展示。监控程序能启动仅验证部分功能，2026 要求见课程平台的中断异常、页表测试说明及下方“中断异常实现提示”（本卡未实测）。
- 中断异常要求 M/U 态、CSRRW、CSRRS、CSRRC、CSRRWI、CSRRSI、CSRRCI、EBREAK、ECALL、MRET、SLTU。检查 `mtvec`、`mscratch`、`mepc`、`mcause`、`mtval` 的读写权限，陷入时核对后三者的值。`mstatus` 中的 MIE、MPIE、MPP 和 `mie.MTIE` 可读写，`mip.MTIP` 只读。
- CLINT 的 `mtime`（`0x200BFF8`）与 `mtimecmp`（`0x2004000`）按 64 位无符号数比较。`mtime` 按 10 MHz 递增，与 CPU 主频无关。
- 页表另需 Sv32、`satp`、`SFENCE.VMA` 和页异常。
- NPU 选一个方向深入优化即可。报告至少给出 5 组不同规模的性能数据，图表可选。答辩重点讲解汇总后最佳的一组。
- 每种规模连续运行 5 次，前 2 次预热，用后 3 次总运算量除以总耗时。耗时为计数差除以计时频率，`mtime` 用 10 MHz，`rdcycle` 用 CPU 时钟频率。峰值算力用阵列时钟频率。

## 关键文件与信号
- 2026 直连串口用 supervisor-rv v1.19，在 `kernel` 下先 `make clean`。中断版用 `make EN_UART16550=n EN_INT=y`，页表版再加 `EN_PAGING=y`。两版通常用 G 从 U 态启动用户程序，复现 M 态启动时分别再加 `EN_MTEST=y`。切换配置前重新清理。
- 无法处理的异常：监控程序向 term 发送 `0x80` 和 `mepc`、`mcause`、`mtval`，term 打印 `supervisor reported an exception during execution`。
- 启动时监控程序会写 `pmpcfg0`、`pmpaddr0`：可以忽略这些操作，但访问它们不能卡死或产生异常。
- `kern/init.S` 将用户代码 VA `0x0`–`0x2FFFFF` 映射到 PA `0x80100000` 起，数据 VA `0x7FC10000` 起映射到 PA `0x80400000` 起。RSW、G 不改变翻译，评测不要求更新 A、D。常规页表版写入 PA `0x80100000` 后从 VA `0x0` 启动。

## 常见症状 → 可能原因 → 如何取证
- 编译带中断的 kernel 时报 CSR 指令或 `zicsr` 相关错误 → 工具链版本差异 → 卡片 gcc-zicsr-misa-spec。
- 用旧工具包的监控程序，分页版在 QEMU 中一运行 G 就报异常 → 版本不一致 → 卡片 supervisor-version-mismatch。
- 页表版 `kernel.bin` 只有几 KB → 旧 Makefile 漏掉 `.data` 段（2020 问答第 45 条）→ 用 v1.19 重建。
- `ecall` 后跳过一条指令 → `kern/trap.S` 已将保存的 `mepc` 加 4 → 检查陷入时 CPU 写入的 `mepc` 是否为 `ecall` 本身的地址。
- 时钟中断未触发 → `mtime >= mtimecmp` 时检查 MTIP、MTIE。U 态忽略 MIE，M 态还需 `mstatus.MIE=1`。2022 问答仅针对旧监控程序。2026 须实现 MIE，检查陷入和 MRET 时 MIE、MPIE 的保存与恢复。
- 进入中断仍未终止超时程序 → 监控程序在 `mstatus.MPP` 非 0 时直接返回 → 检查 MPP 是否记录原特权级。
- term 打印异常，`mcause` 为非法指令 → CPU 不认识某条指令（CSR 指令、`mret`、`sfence.vma` 等）→ 用 rv32_decode 译码 `mepc` 处的机器码。
- 开启页表后取指或访存出错 → 页表遍历、权限检查或地址拼接有误 → 在 term 中用 T 命令查看页表（v1.19 打印 `Page table at 80002000`），对照波形中的页表访问。
- NPU 驱动编译报 `undefined reference to memset` → 编译器自动生成了 memset 调用 → 按 NPU 常见问题自己实现一个 memset。
- `mtime` 低 32 位在 `0x200BFF8`，高 32 位在 `0x200BFFC`（uCore 常见问题）。

## 本地复现建议
1. QEMU 参考运行按模拟器串口选择配置，保持中断、页表和启动特权级一致。`-d in_asm` 输出翻译块，`-d int` 记录异常中断，`-D 文件名` 保存日志。
2. hdl_simulate 运行中断或页表版。G 命令设置 `mtimecmp = mtime + 10000000`（`kern/shell.S`），可在仿真副本中减小间隔，或用自己的程序设置 `mtimecmp`。
3. vcd_inspect 查看特权级、`mepc`、`mcause`、`mtvec`、`satp` 的变化和页表访问的地址。
4. rv32_decode 译码 CSR 指令（会显示 CSR 名称）和出错指令；explain_log 解释工具链与综合报错。

## 助手不代写的部分
CSR、异常与中断、页表遍历、展示用汇编程序、uCore 与 NPU 移植由你们完成。助手可讲解规则和处理流程，对照波形和日志定位问题。

## 相关文档
- [进阶实验概述](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/overview/)、[进阶功能提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/hint/)、[中断异常实现提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/exception/)、[页表实现提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/page-table/)
- [uCore 挑战实验](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/ucore-overview/)、[uCore 调试技巧](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/ucore-tricks/)、[NPU 挑战实验](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-overview/)、[NPU 常见问题](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-faq/)
- [NPU 计时](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-performance/)、[NPU 验收](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-final/)
- [监控程序和终端程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)
- 卡片：gcc-zicsr-misa-spec、supervisor-version-mismatch、term-port-in-use、base-ram-init-file、load-use-hazard、branch-flush、timing-not-met
