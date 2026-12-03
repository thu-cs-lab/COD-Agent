---
id: forwarding-x0
title: x0 被写入或被前递了非零值（jalr x0、ret 之后出错）
labs: [lab5, lab6, ex2]
keywords: [x0, zero, 零号寄存器, 前递, forwarding, bypass, jalr, ret, jr, 写使能, 寄存器堆, rd]
verified: false
---

## 症状
- 执行 `ret`、`jr` 之后，后续用到 `zero` 的指令（如 `beq t1, zero, ...`、`addi a0, zero, ...`）结果异常。
- 参考轨迹中从不写 x0，你的 CPU 轨迹里却出现对 x0 的写回或 x0 读出非零。

## 原因
- 伪指令 `ret` 是 `jalr x0, 0(ra)`，`jr rs` 是 `jalr x0, 0(rs)`，`j` 是 `jal x0, ...`：它们的 rd 都是 x0，返回地址会被“写”到 x0。
- 寄存器堆本身若保证 x0 恒为 0，直接读是对的；但前递单元若只比较寄存器号是否相等，就会把这个本应丢弃的值前递给读 x0 的后续指令。
- 另一类来源：S 型（store）、B 型（branch）指令没有 rd 字段，第 11:7 位是立即数。如果写使能没有按指令类型关闭，这些位会被当成 rd 去写寄存器。

## 如何确认
1. 用参考轨迹（PC、是否写回、rd、数据）对比，找第一处分歧；检查分歧前是否有 rd=0 的指令。
2. 用 rv32_decode 解码相关指令，确认 rd 字段与指令类型。
3. 在波形中查看前递选择信号：源寄存器号为 0 时是否仍选择了前递数据；看 store/branch 指令经过写回级时写使能是否为 0。

## 怎么改的方向（不给代码）
- 让“写 x0”在全流程中都等价于不写：前递条件和冒险检测都应排除寄存器号 0（课程 2020 问答建议在旁路中特判 0 号寄存器）。
- 写使能只在真正需要写回的指令上有效。

## 相关
- 文档：[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[流水线](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline/)、[RISC-V 指令概况](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/riscv-inst/)
- 卡片：load-use-hazard、branch-flush
