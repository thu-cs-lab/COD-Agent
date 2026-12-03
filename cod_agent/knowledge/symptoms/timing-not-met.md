---
id: timing-not-met
title: 实现后时序违例（Timing Failed / WNS 为负）
labs: [lab5, lab6, ex2]
keywords: [时序违例, Timing Failed, Timing 38-282, WNS, TNS, 关键路径, 时钟频率, PLL, 主频, 上板不稳定, report_timing_summary]
verified: false
---

## 症状
- 实现完成后 Vivado 右上角显示 `Timing Failed`，时序报告中 WNS（最差负裕量）为负。
- 检查 `impl_1/runme.log` 是否有 `[Timing 38-282] The design failed to meet the timing requirements.` 一类的严重警告。
- 比特流能生成，但上板结果不稳定、偶发错误，而仿真正确。

## 原因
- 某条寄存器到寄存器的组合路径太长，在当前时钟周期内到不了：例如一个周期内串联了译码、前递选择、ALU、分支比较和 PC 选择，或者在同一周期内完成多次比较/拼接。
- 为了提高性能调高了 PLL 输出频率。课程问答提醒：提高主频后不能出现时序违例，并可能需要增加 SRAM 访问周期以满足 SRAM 读写时序；也不要尝试用多个时钟驱动设计。
- 多个时钟域之间没有正确同步时，时序分析的结论也不可靠。

## 如何确认
1. 打开 Implemented Design 的时序摘要（Report Timing Summary），记下 WNS/TNS 和最差路径的起点、终点及所在时钟。
2. 看最差路径经过了哪些模块和逻辑层级。
3. 下载 CI 的 artifacts 时，在 `runs/impl_1/runme.log` 中搜索 `Timing`；用 explain_log 解释。

## 怎么改的方向（不给代码）
- 最直接的办法：降低时钟频率（检查单的建议之一）。
- 缩短关键路径：在长组合路径中间插入寄存器、调整流水线划分，或把非必要的逻辑移出关键路径。
- 只使用一个时钟域；改频率后同步复查 SRAM 访问的周期数。

## 相关
- 文档：[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[顶层项目与锁相环](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)
- 卡片：sim-vs-board、combinational-loop-iteration-limit
