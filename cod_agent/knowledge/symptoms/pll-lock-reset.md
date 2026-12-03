---
id: pll-lock-reset
title: PLL 锁定前的激励被复位吞掉（前约 2 µs）
labs: [ex0, lab2, lab3, lab4, lab5, lab6]
keywords: [PLL, locked, pll_example, clock_gen, reset_of_clk10M, clk_10M, 复位, 第一次赋值, 2000ns, 按键丢失]
verified: true
---

## 症状
- 仿真中第一次按键、第一条 POKE 或第一次赋值“没反应”，后面的操作正常。
- 计数比按键次数少，或开头一段寄存器是 X。

## 原因
各实验顶层都用 `pll_example clock_gen` 从 `clk_50M` 生成 `clk_10M`。`locked` 变高之前，`reset_of_clk10M` 保持为 1（异步置位、同步释放，见各顶层 `:101-104`）；`reset_btn` 同时接到 PLL 的 `reset`，每按一次复位都要重新等待锁定。厂商 PLL 仿真模型大约 2000 ns 才锁定，而模板 testbench 的激励更早：
- `lab0_tb.sv`、`lab4_tb.sv`、`tb.sv`：复位按钮在 100–200 ns，从 300 ns 起每 200 ns 按一次 `push_btn`，共 20 次；
- `lab2_tb.sv`：第一条 POKE 在 1300 ns 按下；
- `lab3_tb.sv`：1200 ns 把 `push_btn` 置 1 并一直按住。

落在复位期间的按键不会被你的逻辑看到。（lab0 约前一半按键受影响，是按 tb 时间推算的，未实测。）

## 如何确认
1. 波形中加入 `locked`、`reset_of_clk10M`（或你的 `sys_rst`）、`push_btn` 和你的状态寄存器，记下复位释放时刻 T。
2. 只统计 T 之后的按键/指令，再和你的预期比较。
3. 用 vcd_inspect 查询 `reset_of_clk10M` 的下降沿时间。hdl_simulate 使用的行为级 PLL 替身锁定延迟是 2000 ns，只是近似，关键结论请在 XSim 中复核。

## 怎么改的方向（不给代码）
- 在你自己的 testbench 里，把第一次有效激励推迟到复位释放之后（检查单建议前 2000 ns 不做有效操作），或先等复位信号变 0 再开始。
- 设计里所有时序逻辑都使用由 `locked` 派生的复位，并在复位分支里给出确定初值。

## 相关
- 文档：[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[2023 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2023/)、[顶层项目与锁相环](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)
- 卡片：reset-polarity、x-propagation、lab3-tb-false-pass
