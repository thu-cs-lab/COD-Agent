---
id: wb-no-ack
title: Wishbone 请求一直等不到 ACK（测试卡片）
labs: [lab3, lab4]
keywords: [ACK, wishbone, 卡住, 无响应]
verified: true
---
# 现象

仿真中 Master 的 `CYC` 和 `STB` 一直为 1，`ACK` 始终为 0。

# 排查

找到第一次没有被应答的请求，确认它的地址落在哪个 Slave 的范围里，再看这个 Slave 的状态机。
