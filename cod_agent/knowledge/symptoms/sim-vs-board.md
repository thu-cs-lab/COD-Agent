---
id: sim-vs-board
title: 仿真正确，上板或评测结果不一致
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [上板, 仿真正确, 评测失败, 隐藏测例, latch, multi-driven, 复位, locked, 多时钟, SRAM 时序, X, 后仿真]
verified: false
---

## 症状
- 行为仿真全部符合预期，但上板、在线评测或隐藏测例失败，甚至完全没有反应。

## 原因
课程问答总结的常见原因：
- 设计中有锁存器（latch）或多驱动（multi-driven net）；
- 时钟与复位不匹配：用了 PLL 输出时钟却没有用由 `locked` 派生的复位；
- 在 IP 核以外使用了多个时钟；
- 仿真激励不真实：按键时间、串口发送间隔与实际不符；
- SRAM 读写的有效时间太短（仿真模型宽松，真实芯片不行）；
- 仿真里的 X 掩盖了问题：条件为 X 时 `if` 分支不执行，上板时只有 0 和 1，行为就变了。课程问答提到，这类问题大多出在复位：某些寄存器没有复位，`sys_rst` 释放后的第一个周期关键信号（例如 `base_ram_ce_n`）仍为 X；
- 实验 6：CPU 意外写坏了 BaseRAM 中的代码段。

此外，使用平台的内存读写工具时 FPGA 会被清空并重新加载，相当于重新下载 bit 文件。

## 如何确认
1. 先清点综合与实现日志中的 latch、multi-driven、时序相关警告（explain_log 可解释）。
2. 在仿真中观察复位释放后的头几个周期，确认所有关键寄存器都有确定值、没有 X。
3. 实验 6：上传 bin 后运行，再检查 BaseRAM 中的代码是否保持不变。
4. 课程问答建议：必要时运行综合后或实现后的仿真（后仿真），它比行为仿真更接近实际。

## 怎么改的方向（不给代码）
- 逐项排除上面的原因；给每个寄存器明确的复位值，只用一个时钟域。
- 让 testbench 的激励更接近真实（按键时长、串口间隔、复位时间）。
- 不确定时先复现最小场景，再上板验证。

## 相关
- 文档：[2025 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2025/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：latch-inferred、multi-driven、pll-lock-reset、x-propagation、timing-not-met
