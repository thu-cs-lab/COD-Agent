---
id: sram-tristate-xz
title: SRAM 数据线读出 X 或 Z（三态与总线冲突）
labs: [lab3, lab4, lab5, lab6, ex2]
keywords: [三态, inout, 高阻, Z, X, base_ram_data, ext_ram_data, sram_data, be_n, oe_n, uart_rdn, uart_wrn, CPLD 串口, 总线冲突]
verified: false
---

## 症状
- 读 SRAM 得到 X（红色）或 Z（蓝色），或者只有某几个字节是 X/Z。
- 写入看起来正确，读回却不对；`base_ram_data` 在读周期里一直是 X。

## 原因
- 把 `inout` 数据线当成普通输出：FPGA 在读周期也在驱动数据线，SRAM 的输出与之冲突，或者 FPGA 根本读不到外部数据。读时 FPGA 必须释放总线（高阻），写时才驱动。
- CPLD 串口没有关闭：板上 CPLD 串口与 BaseRAM 共享数据线低 8 位（处理器 tb 中 CPLD 串口模型就接在 `base_ram_data[7:0]` 上）。`uart_rdn`、`uart_wrn` 不是 1 时它会参与驱动，造成低字节 X。lab3/lab4 顶层和处理器模板 `thinpad_top.sv`（`:123-124`）都把它们置 1，改写顶层时不要丢掉。
- 字节使能 `be_n` 被声明成 1 位：接到 4 位端口时高位补 0，可能变成 `4'b0001`，最低字节未被使能而读出 Z。
- 读周期 `ce_n`/`oe_n` 没有有效（为 0），或 `we_n` 仍为 0，SRAM 不输出。
- 读的是从未写过的地址：仿真模型的存储阵列初值是 X。

## 如何确认
1. 在出问题的读周期，同时观察 `*_ram_ce_n`、`*_ram_oe_n`、`*_ram_we_n`、`*_ram_be_n`、地址、数据线，以及你的“输出使能/三态控制”信号。
2. 看 X/Z 出现在哪几个字节：只有低 8 位异常时先查 CPLD 串口；固定某几个字节为 Z 时查 `be_n` 的位宽和取值。
3. 检查该地址之前是否写过（向前搜索对该地址的写入）。
4. lab3 用四态仿真器核对读 ACK 时 `SEL` 选中的字节。旧版 `817ccb0`、`a6fe4ac` 可能漏掉 X/Z。修订后的 `sram_tester` 将选中字节中的 X/Z 判为失配，未选中字节不参与比较。

## 怎么改的方向（不给代码）
- 按三态门文档的思路，把数据线拆成“输入、输出、方向控制”三部分理解：读周期方向控制为高阻。
- 不用的外设控制信号保持非使能；空闲状态下把 SRAM 的各个使能都拉高（无效）。
- 检查所有与 SRAM 相关端口的位宽和极性（低有效）。

## 相关
- 文档：[三态门](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/tri_state/)、[SRAM](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2021 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2021/)
- 卡片：multi-driven、x-propagation、sram-byte-word-address
