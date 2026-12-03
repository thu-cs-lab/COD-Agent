---
id: reset-polarity
title: 复位极性或复位来源用错（高有效/低有效混淆）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [复位, reset, 极性, 高有效, 低有效, reset_btn, reset_of_clk10M, rst_i, sys_rst, negedge, 按钮极性, ce_n, 一直处于复位]
verified: false
---

## 症状
- 设计一直不动（始终处于复位），或者从不复位、上电后状态随机。
- 只有按住复位按钮时电路才“工作”。
- 复位后 SRAM 被意外写入或使能常开。

## 原因
- 模板中的复位都是**高有效**：`reset_btn` 按下为 1（tb 和板上一致），`reset_of_clk10M` 为 1 表示处于复位，Wishbone 模块的 `rst_i` 也是 1 复位。把它们当成低有效（例如在负边沿或取反后判断）会导致逻辑颠倒。
- 直接用 `reset_btn` 做复位，绕开了 PLL 的 `locked`：时钟未稳定时电路就开始工作（见 pll-lock-reset）。
- 异步复位的敏感边沿与判断条件不一致（敏感列表写的是一个边沿，条件判断的却是另一个电平）。
- SRAM 的 `ce_n`、`oe_n`、`we_n`、`be_n` 是**低有效**：复位/空闲时应让片选、读写使能处于无效（1），否则可能在复位期间误读误写。

## 如何确认
1. 在波形中同时显示 `reset_btn`、`locked`、`reset_of_clk10M`（或 `sys_rst`）和你的状态寄存器，看复位期间与释放后的状态是否符合预期。
2. 逐个检查各模块的复位端口连到哪个信号、判断条件是 1 还是 0。
3. 检查复位期间 SRAM 控制信号的取值。

## 怎么改的方向（不给代码）
- 统一使用顶层由 `locked` 派生的高有效复位，各模块的判断条件与之保持一致。
- 敏感边沿与判断条件成对检查；SRAM 控制信号在复位和空闲时保持无效。
- 课程顶层文档给出了“异步复位、同步释放”的写法和在时序逻辑中使用复位的框架，可对照检查。

## 相关
- 文档：[顶层项目与锁相环](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)、[实验 3（按钮极性）](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/lab3/)、[SRAM](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/)、[2021 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2021/)
- 卡片：pll-lock-reset、x-propagation、sram-tristate-xz
