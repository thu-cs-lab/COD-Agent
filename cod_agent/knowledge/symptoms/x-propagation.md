---
id: x-propagation
title: 仿真中出现 X 并扩散（未复位、未初始化、冲突）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [X, 不定态, 红色, 未初始化, 复位, 多驱动, 使能, 总线, 传播, 波形, 第一次出现]
verified: false
---

## 症状
- 波形中出现红色的 X，并逐渐传播到状态寄存器、总线或输出。
- 状态机卡住或跳转异常，但单看代码似乎没有问题。

## 原因
- 寄存器没有复位值，或复位信号本身不对（极性、时机，见 reset-polarity、pll-lock-reset）。
- 同一信号被多处驱动（multi-driven），或三态总线上两方同时驱动。
- 模块的使能信号没有给合法的 0/1，导致总线处于不定态（课程问答提到过）。
- 读取了未初始化的存储器（SRAM 模型初值为 X，初始化文件没读到）。
- 位宽不匹配、未连接的输入端口（悬空输入在仿真中是 Z，参与运算后变 X）。
- 注意：条件为 X 时，`if` 会走 `else` 分支，`case` 通常落到 `default`（没有 default 就什么都不做），所以 X 有时被“吞掉”，仿真看起来正常，上板却不同。

## 如何确认
1. 找到 X **最早出现**的时刻和信号：用 vcd_inspect 查询该信号第一次变为 X 的时间。
2. 回溯它的驱动源：它的输入在那个时刻是否已是 X；一路向上游追，直到找到“无中生有”的源头。
3. 按检查单的思路判断：该信号是寄存器（看复位）还是组合逻辑（看多驱动与 latch）。

## 怎么改的方向（不给代码）
- 给所有需要的寄存器明确的复位值；保证复位来自 `locked` 派生的复位信号。
- 消除多驱动；不用的外设使能置为无效；端口全部连接并核对位宽。
- 不要依赖 X 的仿真语义，复位后关键信号都应是确定值。

## 相关
- 文档：[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)
- 卡片：reset-polarity、multi-driven、sram-tristate-xz、sim-vs-board、base-ram-init-file
