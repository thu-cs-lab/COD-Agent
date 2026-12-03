---
id: ex2
title: 大实验进阶（ex2）：中断异常、页表、uCore 与 NPU
labs: [ex2]
keywords: [中断, 异常, interrupt, exception, CSR, mtvec, mepc, mcause, mstatus, MPP, mtime, mtimecmp, CLINT, 页表, Sv32, satp, EN_INT, EN_PAGING, uCore, NPU]
verified: false
---

## 目标与交付物
- 在大实验（lab6）的流水线 CPU 上实现进阶功能，并自己编写用到这些功能的汇编程序进行展示；文档反复强调不要攀比功能数量和难度。
- 中断和异常：运行监控程序第 2 版（`make EN_INT=y`）。需要 CSRRC、CSRRS、CSRRW、EBREAK、ECALL、MRET、SLTU 指令，`mtvec`、`mscratch`、`mepc`、`mcause`、`mstatus.MPP`、`mie.MTIE`、`mip.MTIP`，以及 CLINT 的 `mtime`（`0x200BFF8`）和 `mtimecmp`（`0x2004000`）。
- 页表：运行第 3 版（`make EN_INT=y EN_PAGING=y`），实现 Sv32、`satp`、`SFENCE.VMA`（没有 TLB 时可当作空操作）和页表相关异常。
- 挑战实验：uCore、NPU，要求见各自的说明页。

## 关键文件与信号
- 监控程序 v1.19：`kern/init.S`（初始化与建立页表）、`kern/trap.S`（异常处理）、`kern/shell.S`；用户程序在 U 态运行（`mret` 时 MPP 为 0），通过 `ebreak` 回到 M 态。
- 无法处理的异常：监控程序向 term 发送 `0x80` 和 `mepc`、`mcause`、`mtval`，term 打印 `supervisor reported an exception during execution`。
- 启动时监控程序会写 `pmpcfg0`、`pmpaddr0`：可以忽略这些操作，但访问它们不能卡死或产生异常。
- 页表为线性映射：用户代码 va `0x0`-`0x2FFFFF` 对应 pa `0x80100000` 起，用户数据 va `0x7FC10000` 起对应 pa `0x80400000` 起；不需要实现 RSW、D、A、G 位；把用户程序写到物理地址 `0x80100000` 后，G 命令用地址 `0x0` 应能运行。

## 常见症状 → 可能原因 → 如何取证
- 编译带中断的 kernel 时报 CSR 指令或 `zicsr` 相关错误 → 工具链版本差异 → 卡片 gcc-zicsr-misa-spec。
- 用旧工具包的监控程序，分页版在 QEMU 中一运行 G 就报异常 → 版本不一致 → 卡片 supervisor-version-mismatch。
- 带页表的 `kernel.bin` 只有几 KB、页表区域没有数据 → 旧 Makefile 生成 bin 时没有包含 `.data` 段（2020 问答第 45 条）→ 检查 bin 的大小，用 v1.19 重新生成。
- `ecall` 之后跳过了一条指令 → 监控程序在处理 `ecall` 时自己把保存的 `mepc` 加 4（`kern/trap.S`），所以 CPU 写入的 `mepc` 应是 `ecall` 本身的地址 → 波形中检查异常时写入 `mepc` 的值。
- 死循环的用户程序没有被打断 → 检查 `mtime` 是否递增、`mtime >= mtimecmp` 时 `mip.MTIP` 是否置位、`mie.MTIE`，以及 U 态下的中断条件（2022 问答：监控程序中 `mstatus.MIE` 一直是 0，不需要实现）。
- 时钟中断进入了处理程序，但超时程序仍未被终止 → 监控程序根据 `mstatus.MPP` 判断中断来自哪个特权级，MPP 非 0 时直接返回 → 检查进入中断时 MPP 是否记录了之前的特权级。
- term 打印异常，`mcause` 为非法指令 → CPU 不认识某条指令（CSR 指令、`mret`、`sfence.vma` 等）→ 用 rv32_decode 译码 `mepc` 处的机器码。
- 开启页表后取指或访存出错 → 页表遍历、权限检查或地址拼接有误 → 在 term 中用 T 命令查看页表（v1.19 打印 `Page table at 80002000`），对照波形中的页表访问。
- NPU 驱动编译报 `undefined reference to memset` → 编译器自动生成了 memset 调用 → 按 NPU 常见问题自己实现一个 memset。
- uCore 的 `mtime` 等 64 位寄存器 → 低 32 位在 `0x200BFF8`，高 32 位在 `0x200BFFC`（uCore 常见问题）。

## 本地复现建议
1. 在 QEMU 中运行相同 EN_* 参数的 kernel 作参考；QEMU 的 `-d in_asm` 可输出执行过的指令（不是严格的执行序列，见 uCore 调试技巧），`-d int` 可记录异常和中断，用 `-D 文件名` 保存，注意日志会很大。
2. hdl_simulate 运行带中断或页表的 kernel。G 命令会把 `mtimecmp` 设为 `mtime + 10000000`（`kern/shell.S`），仿真要等很久才触发时钟中断；可以只在仿真用的 kernel 里临时改小这个数，或者用自己的小程序设置 `mtimecmp`。
3. vcd_inspect 查看特权级、`mepc`、`mcause`、`mtvec`、`satp` 的变化和页表访问的地址。
4. rv32_decode 译码 CSR 指令（会显示 CSR 名称）和出错指令；explain_log 解释工具链与综合报错。

## 助手不代写的部分
CSR、异常与中断、页表遍历、展示这些功能的汇编程序，以及 uCore 与 NPU 的移植都由你们完成。助手可以讲解特权级规范中的相关规则、监控程序的处理流程，帮你对照波形和日志定位问题，但不会给出硬件模块、驱动代码或展示程序。

## 相关文档
- [进阶实验概述](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/overview/)、[进阶功能提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/hint/)、[中断异常实现提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/exception/)、[页表实现提示](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/page-table/)
- [uCore 挑战实验](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/ucore-overview/)、[uCore 调试技巧](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/ucore-tricks/)、[NPU 挑战实验](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-overview/)、[NPU 常见问题](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-faq/)
- [监控程序和终端程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)
- 卡片：gcc-zicsr-misa-spec、supervisor-version-mismatch、term-port-in-use、base-ram-init-file、load-use-hazard、branch-flush、timing-not-met
