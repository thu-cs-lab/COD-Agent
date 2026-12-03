---
id: uart-status-byte-lane
title: 读串口状态寄存器 0x10000005 用错字节通道，轮询永不结束
labs: [lab4, lab5, lab6]
keywords: [0x10000005, 0x10000000, 串口状态, uart_controller, SEL, wb_sel, 4'b0010, DAT_I, 字节通道, byte lane, 非对齐, 轮询, lb]
verified: true
---

## 症状
- 轮询串口状态的循环一直不退出（等不到“收到数据”或“可以发送”）。
- 读到的串口数据是旧值、0，或与发送的字节不符。

## 原因
课程的 `uart_controller` 按 `wb_adr_i[7:0]` 选寄存器：`0x00` 为数据寄存器，`0x05` 为状态寄存器（状态字节 bit 5 = 发送空闲，bit 0 = 收到数据）。读出时只把寄存器值放进 `wb_sel_i` 选中的字节通道，未选中的通道保持旧值；地址低 8 位不是这两个值时，读数据保持旧值不变。因此：
- 地址被对齐成 `0x10000004`：控制器访问的不是状态寄存器，读到的是旧值。
- 地址正确、`SEL` 为 `4'b0010`，却去看 `DAT_I[7:0]`：状态字节在 `DAT_I[15:8]`，即原始 `DAT_I` 的 bit 8（收到数据）和 bit 13（发送空闲）。
- 把 ACK 当成“串口就绪”：控制器对每次访问都会很快应答，就绪与否只看状态位。
- 写数据寄存器时，控制器只取 `DAT_O[7:0]`，并要求 `SEL[0]` 为 1。
- 处理器中，`lb` 读 `0x10000005` 时，取数单元要按地址低 2 位选出正确字节再做符号扩展。

## 如何确认
1. 在每次状态寄存器读取时记录 `ADR`、`SEL`、`DAT_I`，看 `DAT_I[15:8]` 的 bit 0/bit 5 是否按预期变化。
2. 检查你判断就绪时实际使用的是哪几位。
3. 处理器实验中，用参考轨迹对比 `lb t1, 5(t0)` 写回的值。

## 怎么改的方向（不给代码）
- 严格按文档“非对齐访问”一节处理：保持原始地址，SEL 与数据按地址低 2 位移位，读回时再移回。
- 文档在实验 4 页面特别提醒：访问 `0x10000005` 时 SEL 应为 `4'b0010`。

## 相关
- 文档：[Wishbone Master（非对齐访问）](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/wishbone_master/)、[UART 控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/uart_controller/)、[实验 4](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/lab4/)
- 卡片：wishbone-stuck-no-ack、tb-uart-baud-mismatch、lab4-tb-unmapped-addr
