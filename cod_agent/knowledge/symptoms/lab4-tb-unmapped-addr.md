---
id: lab4-tb-unmapped-addr
title: lab4 模板 tb 的起始地址不在地址映射内，正确的 Master 也会卡住
labs: [lab4]
keywords: [lab4_tb, dip_sw, 32'h2, 地址映射, wb_mux_3, select_error, wbm_err_o, ERR, 无 ACK, 仿真卡住, 只发两个字节]
verified: true
---

## 症状
- lab4 仿真中，Master 读完串口后第一次写 SRAM 就停住：`wbm_cyc_o`、`wbm_stb_o` 一直为 1，`wbm_ack_i` 一直为 0。
- 收到两个字节之后就没有下文，仿真按 tb 的时间结束。

## 原因
- `lab4_tb.sv:46` 把 `dip_sw` 设为 `32'h2`。实验要求 Master 复位后把拨码开关当作 Wishbone 起始地址，而 `lab4_top.sv` 中 `wb_mux_3` 的三个从设备只映射了 `0x8000_0000`/`0xFFC0_0000`（BaseRAM，`:198-199`）、`0x8040_0000`/`0xFFC0_0000`（ExtRAM，`:214-215`）和 `0x1000_0000`/`0xFFFF_0000`（UART，`:230-231`）。地址 `0x2` 不属于任何一个。
- 对未映射地址，`wb_mux_3.v:127` 的 `select_error` 会拉高 `wbm_err_o`（`:139-142`），但 `lab4_top.sv:192` 把 `.wbm_err_o()` 悬空，Master 既收不到 ACK 也收不到 ERR，于是一直等待。
- `lab4_tb.sv` 只发送 '2'、'3' 两个字节（`:65`、`:67`），评测会发 10 个，所以正确的 Master 在仿真结束时停在等第 3 个字节，这是正常现象。

## 如何确认
1. 找到第一个 `wbm_cyc_o & wbm_stb_o` 为 1、之后 ACK 迟迟不来的请求，记下时刻和 `wbm_adr_o`。
2. 把这个地址分别与三个从设备的“地址/掩码”比对：`(adr & 掩码) == 基址` 时才会被选中。
3. 同时看 `wb_mux_3` 内部的 `select_error`（或其 `wbm_err_o` 输出）是否为 1。

## 怎么改的方向（不给代码）
- 在你自己的 tb 里把 `dip_sw` 改为落在 SRAM 映射内、4 字节对齐的地址（例如 BaseRAM 区域），再观察写操作。
- 如需更接近评测，在 tb 里发送 10 个字节，并给每个字节留足间隔。
- 不要为了“让仿真跑通”去修改 `wb_mux_3` 的映射；先确认你的 Master 发出的地址是否符合实验要求。

## 相关
- 文档：[实验 4](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/lab4/)、[Wishbone Master](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/wishbone_master/)
- 卡片：wishbone-stuck-no-ack、uart-status-byte-lane、sram-byte-word-address
