---
id: latch-inferred
title: 组合逻辑推断出锁存器（latch）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [latch, 锁存器, inferring latch, Synth 8-327, always_comb, did not result in combinatorial logic, Warning-LATCH, 不完整赋值, case default]
verified: false
---

## 症状
- 综合日志出现 `inferring latch for variable ...`（Vivado 常见编号 Synth 8-327），或 `always_comb did not result in combinatorial logic`。
- Verilator lint（hdl_lint）给出 LATCH 警告。
- 仿真结果正确，上板却行为异常或时好时坏。

## 原因
组合逻辑块中，某个信号在部分条件分支里没有被赋值，综合器只能认为这些情况下要“保持原值”，于是生成电平敏感的锁存器。常见来源：`if` 没有 `else`、`case` 没有 `default` 或漏了某些取值、不同分支各自只给一部分信号赋值、状态机次态逻辑中某些状态忘记给输出。锁存器的行为依赖电平时序，仿真里不一定暴露问题，课程建议完全不要使用。

## 如何确认
1. 在 `*.runs/synth_1/runme.log` 中搜索 `latch`，记下被点名的变量名和文件行号。
2. 对照该行所在的组合逻辑块，逐个分支检查该变量是否在每条路径上都被赋值。
3. 用 explain_log 解释综合日志；用 hdl_lint 在本地复现警告。

## 怎么改的方向（不给代码）
- 保证组合逻辑块中每个被赋值的信号在所有路径上都有确定的值：可以在块的开头先给默认值，或补全 `else` 与 `default`。
- 需要“记住”的值应放进时钟驱动的寄存器，而不是靠组合逻辑保持。
- 改完重新综合，确认警告消失后再上板。

## 相关
- 文档：[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)
- 卡片：sim-vs-board、multi-driven、combinational-loop-iteration-limit
