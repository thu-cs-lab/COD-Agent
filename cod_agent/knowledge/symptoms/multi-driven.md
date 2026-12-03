---
id: multi-driven
title: 同一信号被多处驱动（multi-driven net）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [multi-driven, Multiple Driven Net, 多驱动, VRFC 10-3818, VRFC 10-2921, Synth 8-3352, MDRV-1, async_transmitter, txd, 仿真 X]
verified: false
---

## 症状
- 仿真编译报错 `ERROR: [VRFC 10-3818] variable 'xxx' is driven by invalid combination of procedural drivers`，或警告 `[VRFC 10-2921] ... should not be driven by any other process`。
- 综合出现 multi-driven net 警告（Synth 8-3352），实现阶段报 DRC MDRV-1，或者比特流生成失败。
- 仿真中该信号变成 X。

## 原因
同一个信号在多个过程块或连续赋值中被赋值，硬件无法决定听谁的。常见情形：
- 两个 `always` 块（或 `always` 加 `assign`、`initial` 加时序块）给同一信号赋值；
- 寄存器堆、状态寄存器在两个块里分别写；
- 实验 5/6：没有删掉 `thinpad_top.sv` 里的串口演示模块 `async_transmitter`，它和你的串口控制器同时驱动 `txd`；模板还把 `base_ram_ce_n` 等 SRAM 信号常量赋为 1（`:115-121`），接入自己的控制器后要去掉这些赋值；
- SRAM 数据总线上，SRAM 控制器和 CPLD 串口同时驱动（见 sram-tristate-xz）。

## 如何确认
1. 按报错中的信号名，在所有源文件里搜索它被赋值的位置（包括子模块输出端口连接）。
2. 在 `synth_1/runme.log` 和实现日志中搜索 `multi-driven`、`MDRV`，记下网络名。
3. 用 explain_log 解释日志；用 hdl_lint 本地检查（Verilator 可能报 MULTIDRIVEN 等警告，但不能保证查出所有情形）。

## 怎么改的方向（不给代码）
- 每个信号只在一个过程块（或一处连续赋值）里被驱动；需要多个来源时，用一个选择逻辑统一决定最终值。
- 删除或断开不再使用的演示模块；不用的外设控制信号置为非使能。

## 相关
- 文档：[2021 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2021/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：sram-tristate-xz、x-propagation、latch-inferred
