---
id: nstd-1-io-standard
title: 生成比特流报 NSTD-1/UCIO-1（顶层端口与约束对不上）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [NSTD-1, UCIO-1, Unspecified I/O Standard, Unconstrained Logical Port, Common 17-55, set_property, xdc, 约束, 顶层端口, Set as Top, 语法错误]
verified: false
---

## 症状
- 生成比特流失败：`[DRC NSTD-1] Unspecified I/O Standard` 和/或 `[DRC UCIO-1] Unconstrained Logical Port`，提示若干逻辑端口没有指定 I/O 标准或管脚位置。
- 综合阶段可能已有 `CRITICAL WARNING: [Common 17-55] 'set_property' expects at least one object.`。

## 原因
约束文件（xdc）按端口名给顶层的端口分配管脚和电平标准。顶层端口名与约束对不上时，约束无法生效：
- 顶层文件有语法错误或不存在，Vivado 自动选了另一个模块作为顶层；
- 修改、增加或删除了顶层端口。

模板中各实验顶层（`thinpad_top`、`lab0_top`、`lab2_top`、`lab3_top`、`lab4_top`）的端口列表完全相同，都与同一个约束文件匹配；所以问题通常出在“顶层选错”或“端口被改”。

## 如何确认
1. 看 Sources 窗口中加粗的顶层模块是谁，以及工程中是否有 `Syntax Error Files`。
2. 在综合日志中找 `Common 17-55` 警告，看它指向的约束行和端口名。
3. 比较当前顶层的端口列表与模板顶层是否一致。

## 怎么改的方向（不给代码）
- 先解决所有语法错误，再在 Hierarchy 窗口中右键正确的顶层模块，选择 Set as Top。
- 保持模板顶层的端口不变，新增功能放在内部模块里。
- 课程问答的最后手段：在 Design Runs 中对 PLL 的运行执行 Reset Runs，再 Regenerate Output Products。

## 相关
- 文档：[顶层项目](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：dcp-missing、ci-vs-local
