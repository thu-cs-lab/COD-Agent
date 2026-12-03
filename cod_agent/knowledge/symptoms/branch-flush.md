---
id: branch-flush
title: 分支或跳转后错误路径上的指令没有被冲刷
labs: [lab6, ex2]
keywords: [分支, 跳转, 冲刷, flush, flush_o, bubble, 控制冒险, beq, jal, jalr, 错误路径, 取指, pipeline]
verified: false
---

## 症状
- 跳转成功后，紧跟在分支/跳转后面的一两条指令仍然执行了（多写了寄存器或内存）。
- 循环次数多一次或少一次；`beq zero, zero, loop` 之后的指令也被执行。
- 参考轨迹对比时，你的 CPU 在某个跳转之后多出一条写回。

## 原因
- 在执行级才确定跳转时，取指级和译码级已经取进了顺序执行路径上的指令。课程文档的做法是由执行级发出 `flush_o`，把更早几级的流水线寄存器清成气泡。
- 冲刷与暂停同时发生时，各流水线寄存器的 `stall_i`/`bubble_i` 组合需要按优先级正确给出（文档有表格）。
- 跳转发生时，取指可能正有一个 Wishbone 请求没有完成：此时直接改 PC 会改变总线上的地址；取回的指令也属于错误路径。文档“复杂情况下的 stall 和 flush 设计”一节建议记下新 PC，等旧请求完成后再重新取指。
- 跳转目标算错（立即数拼接、符号扩展、jalr 的最低位）也会表现为“跑飞”。

## 如何确认
1. 参考轨迹对比，找到第一处多出或缺少的写回，看它前面是否有跳转。
2. 用 rv32_decode 解码该跳转指令，手算目标地址，与波形中的新 PC 比较。
3. 在波形中查看跳转确定的那个周期：`flush_o` 是否有效、IF/ID 与 ID/EXE 寄存器是否被清成气泡、取指请求的状态。

## 怎么改的方向（不给代码）
- 明确“谁在哪一级发现跳转”“哪些级需要清空”，再对照文档表格检查每个周期的控制信号。
- 处理好跳转与未完成取指请求的关系，确保错误路径的指令不会进入译码。
- 区分“暂停流水线”和“停止总线状态机”：流水线暂停时，Master 仍要等到 ACK 结束本次请求；已完成的请求不要重复发起。

## 相关
- 文档：[流水线的暂停与冲刷](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-bubbles-flush/)、[流水线仲裁](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-arbiter/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)
- 卡片：load-use-hazard、forwarding-x0
