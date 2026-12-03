---
id: uart-status-sel
title: 串口状态寄存器读不到就绪位（测试卡片）
labs: [lab4]
keywords: [0x10000005, SEL, 4'b0010, 状态寄存器]
verified: false
---
读取 `0x10000005` 时字节使能要选中第 1 个字节，就绪位在数据的第 8 到 15 位。
