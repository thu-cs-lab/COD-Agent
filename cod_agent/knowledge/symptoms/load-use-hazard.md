---
id: load-use-hazard
title: 流水线中紧跟在 load 之后使用其结果（load-use 冒险）
labs: [lab6, ex2]
keywords: [load-use, 数据冒险, 冒险, 暂停, stall, bubble, 气泡, 前递, forwarding, lw, lb, 流水线, stall_o, bubble_i]
verified: false
---

## 症状
- 监控程序打印了欢迎语，之后 term 卡住或输出错误；某些测例结果错。
- 参考轨迹对比发现：某条指令读到的寄存器值是旧值，而它的前一条恰好是 `lw`/`lb` 并写这个寄存器。

## 原因
- 在五级流水线中，load 的数据要到访存阶段结束才得到。紧随其后的指令在执行阶段就需要这个值，仅靠前递来不及，必须让后面的指令暂停一拍（插入气泡）后再前递。
- 课程文档把每级流水线寄存器的控制抽象为 `stall_i`（保持）和 `bubble_i`（清成气泡），由各级发出 `stall_o`/`flush_o` 请求；`stall_i` 优先于 `bubble_i`，同时置 1 达不到清空效果。
- 本课程的访存经 Wishbone 需要多个周期，有些教科书上的冲突情形在简单实现中不会出现；加了缓存或缩短 SRAM 访问周期后，这些情形会重新出现。

## 如何确认
1. 用 QEMU 运行同一程序生成参考轨迹（PC、是否写回、rd、写回数据），与你的 CPU 写回轨迹比对，找到第一处不同的 PC。
2. 用 rv32_decode 解码该 PC 及前两条指令，看是否构成“load 后立刻使用”的关系。
3. 在波形里查看那几个周期各级流水线寄存器的 `stall_i`、`bubble_i`，以及前递选择信号。

## 怎么改的方向（不给代码）
- 在译码级检测“上一条是 load 且其目的寄存器是本条的源寄存器”的情况，请求暂停并在下一级插入气泡；暂停结束后再从访存/写回级前递。
- 对照文档中的表格逐周期检查每个流水线寄存器的 `stall_i`/`bubble_i` 组合。
- 注意源寄存器为 x0 的情况不需要暂停（见 forwarding-x0）。

## 相关
- 文档：[流水线的暂停与冲刷](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-bubbles-flush/)、[流水线](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline/)、[调试思路](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/debug/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)
- 卡片：forwarding-x0、branch-flush
