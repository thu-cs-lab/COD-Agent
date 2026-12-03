---
id: lab3
title: 实验 3 排障指南（测试卡片）
labs: [lab3]
keywords: [SRAM, Wishbone, ACK, 三态门]
verified: true
related: [wb-no-ack]
---
# 实验 3 排障指南

1. 先确认仿真等到了 PLL 锁定再开始访问。
2. Master 卡在等待 ACK 时，沿着 Slave 状态机找到停住的状态。
3. 读回的数据是 X 时，检查三态门方向和 `oe_n`。
