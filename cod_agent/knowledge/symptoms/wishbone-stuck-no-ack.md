---
id: wishbone-stuck-no-ack
title: Wishbone 请求一直等不到 ACK（CYC/STB 卡在 1）
labs: [lab3, lab4, lab5, lab6, ex2]
keywords: [Wishbone, ACK, wb_ack, CYC, STB, 总线卡住, 无应答, wb_mux, select_error, ERR, 地址映射, 握手]
verified: true
---

## 症状
- 仿真中 Master 的 `cyc`、`stb` 保持为 1，`ack` 始终为 0，状态机停在“等待应答”的状态，之后什么都不发生。
- 实测例子：lab3 控制器未实现时，到 11.2 µs 仍是 `wbm_cyc=1 wbm_stb=1 wbm_ack=0 wbm_adr=80260003`。

## 原因
1. 从设备从不应答：SRAM 控制器状态机没有离开空闲态（没看到 `stb`、复位未释放）、卡在某个状态，或者 ACK 条件写错。
2. 地址没有被任何从设备选中：`wb_mux` 按“地址/掩码”选从设备，未命中时内部 `select_error` 会拉高 `wbm_err_o`，但模板顶层把它悬空（`lab3_top.sv:214`、`lab4_top.sv:192`），Master 只会一直等。
3. 握手不规范：收到 ACK 后没有撤下 STB，接着又被当成新请求；或在 ACK 到来前就改变了地址、数据。课程提供的 `uart_controller` 在 STB 后一个周期给出 ACK，若 STB 一直保持为 1，ACK 会每隔一个周期出现一次。

## 如何确认
1. 用 vcd_inspect 找到第一个 `cyc & stb` 为 1 且很久没有 ACK 的请求，记下时刻、地址、SEL、WE。
2. 把地址和映射表比对：BaseRAM `0x8000_0000`/`0xFFC0_0000`，ExtRAM `0x8040_0000`/`0xFFC0_0000`，UART `0x1000_0000`/`0xFFFF_0000`（实验 3 只有前两个）。
3. 地址合法时，跟进对应从设备：它的复位是否已释放、状态寄存器在请求期间如何变化、ACK 的条件是否满足。
4. 对照文档时序：Master 在收到 ACK 后应把 CYC、STB 拉低至少一个周期。

## 怎么改的方向（不给代码）
- 先确定是“地址不对”还是“从设备不应答”，再修改对应一侧；不要为了跑通去改 mux 的映射。
- 按 Wishbone 文档的握手规则检查两端：请求保持到 ACK，ACK 之后撤销请求。
- lab4 先排除模板 tb 的地址问题（见 lab4-tb-unmapped-addr）。

## 相关
- 文档：[Wishbone 总线](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/wishbone/)、[SRAM 控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram_controller/)、[Wishbone Master](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/wishbone_master/)
- 卡片：lab4-tb-unmapped-addr、lab3-tb-false-pass、uart-status-byte-lane
