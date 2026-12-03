---
id: combinational-loop-iteration-limit
title: 组合逻辑环路：仿真报 Iteration limit，综合报 timing loop
labs: [lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [组合环, 组合逻辑回路, Iteration limit, timing loop, Synth 8-295, LUTLP-1, Combinatorial Loop, UNOPTFLAT, 仿真卡住, 握手]
verified: false
---

## 症状
- 仿真跑到一半停住，控制台提示 `Iteration limit xxx is reached.`。
- 综合出现 `CRITICAL WARNING: [Synth 8-295] found timing loop.`，或生成比特流时报 `[DRC LUTLP-1] Combinatorial Loop Alert`。
- Verilator lint 报 UNOPTFLAT（组合逻辑循环依赖，也可能是误报）。

## 原因
某个组合信号经过一串组合逻辑后又回到了自己的输入，形成没有寄存器隔断的环路，仿真器在同一时刻反复求值无法收敛。常见来源：
- Master 的 STB 组合地依赖 ACK，而从设备的 ACK 又组合地依赖 STB；
- 状态机的次态与输出在组合逻辑中互相引用，或输出又被拿去计算自身；
- 前递、暂停控制信号之间组合地互相依赖（例如暂停取决于前递结果，前递又取决于暂停）。

## 如何确认
1. 运行综合，打开 `xxx.runs/synth_1/runme.log`，找到 timing loop 警告，附近会列出构成环路的信号。
2. 按列出的信号逐个查找它们的组合赋值，画出依赖关系，找到闭合的那一圈。
3. 用 explain_log 解释日志；用 hdl_lint 在本地检查。

## 怎么改的方向（不给代码）
- 在环路上插入寄存器把它断开，或修改逻辑让某个信号不再依赖环路上的其他信号。
- 握手信号中至少让一侧由寄存器产生。
- 修改后重新仿真，并再次检查综合日志确认警告消失。

## 相关
- 文档：[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[顶层项目](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)
- 卡片：latch-inferred、wishbone-stuck-no-ack
