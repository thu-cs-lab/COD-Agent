---
id: sram-byte-word-address
title: 字节地址与 SRAM 字地址混淆（地址没有除以 4）
labs: [lab3, lab4, lab5, lab6, ex2]
keywords: [字地址, 字节地址, 除以 4, 地址映射, sram_addr, base_ram_addr, be_n, SEL, 按字编址, 写错位置, 地址加 4]
verified: false
---

## 症状
- 写入的数据出现在错误的位置，读回时与预期错位；相邻几次写入互相覆盖。
- lab3 读请求的地址与实际写入位置对不上。
- lab4 评测中 SRAM 里的数据与收发的数据不一致。

## 原因
- ThinPAD 上的 SRAM 按**字**编址（每个字 32 位），而 RISC-V 和 Wishbone 使用**字节**地址。SRAM 的字地址应由 Wishbone 字节地址（去掉所在区域的基址后）去掉最低 2 位得到；具体选中哪几个字节由 `SEL`（对应低有效的 `be_n`）决定。
- 每片 SRAM 为 4 MB，即 1M 个字，`base_ram_addr`/`ext_ram_addr` 为 20 位。
- 常见错误：直接把字节地址的低 20 位接到 SRAM 地址上（相当于没有除以 4）；`be_n` 极性取反；lab4 中每次写入地址没有加 4。

## 如何确认
1. 在每个请求中同时记录 Wishbone 地址 `adr` 与 SRAM 端的 `*_ram_addr`、`*_ram_be_n`，手算对应关系是否为“去掉最低 2 位”。
2. lab3 在失败读的 ACK 采样沿查看 `wbm_adr_o`，换算后与该请求的 SRAM 字地址对照。旧版 `817ccb0`、`a6fe4ac` 在 `ST_ERROR` 才采样，`test_error_addr` 可能显示为零。确认 `sram_tester` 已改为读 ACK 时锁存后，才可使用该寄存器。
3. 平台“内存总线分析”只记录 BaseRAM，显示的是抹去最低两位的 Wishbone 字节地址，可用来对照。

## 怎么改的方向（不给代码）
- 明确区分三种地址：CPU/Wishbone 的字节地址、区域内偏移、SRAM 字地址；在波形里分别核对。
- 字节选择只交给 `SEL`/`be_n`，不要用地址低 2 位去改 SRAM 地址。

## 相关
- 文档：[实验 3](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/lab3/)、[SRAM 控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram_controller/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[SoC](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/soc/)
- 卡片：sram-tristate-xz、uart-status-byte-lane、lab4-tb-unmapped-addr
