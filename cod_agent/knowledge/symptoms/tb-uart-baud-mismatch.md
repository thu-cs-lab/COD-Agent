---
id: tb-uart-baud-mismatch
title: 处理器 testbench 的串口波特率与设计不一致或结束条件不合适
labs: [lab5, lab6]
keywords: [uart_model, 波特率, baud, 115200, 9600, uart received, 0xfe, finish, tb.sv, 串口乱码, 仿真不结束]
verified: true
---

## 症状
- 仿真日志里出现 `[...]: uart received 0xfe` 之类的乱码字节，或者始终收不到期望的字符。
- 仿真一直不结束，只能手动停止或等到超时。

## 原因
- 公开模板（lab-2024，817ccb0）的 `sim_1/new/tb.sv:132` 例化 `uart_model`，其参数 `BAUD` 默认是 115200（`uart_model.sv:4`）。
- 同一模板的 `thinpad_top.sv` 里串口演示模块 `async_receiver`/`async_transmitter` 按 50 MHz、9600 波特率配置（`:169-170`、`:199-200`）。两端速率不同，接收方只能采到错位的比特。用未修改的模板实测，Icarus 打印了 `uart received 0xfe`，随后一直运行到 300 s 墙钟超时。
- 旧版 `tb.sv` 的 initial 块发送完 '2'、'3' 两个字节后没有 `$finish`。修订版演示 tb 通过 `UART_BAUD` 指定 9600，校验五字节回显，默认 20 ms 超时。CPU 仿真应改用自己的波特率、输入和结束判据，lab4 的串口仍为 115200。

## 如何确认
1. 对照 tb 中 `uart_model` 的 `BAUD` 与设计中串口模块的波特率参数和时钟频率参数（例如 `uart_controller` 的 `CLK_FREQ`、`BAUD`），两者必须一致。
2. 用 vcd_inspect 测 `txd` 上一个比特的宽度：115200 约 8.68 µs，9600 约 104.2 µs。
3. 检查仿真是否在你期望的时刻结束；hdl_simulate 会为仿真时间和墙钟时间设上限，结果会标明“超时截断”。

## 怎么改的方向（不给代码）
- 让 testbench 的串口模型和设计使用同一个波特率（改你自己 tb 中的参数，或改设计中的串口参数，二者选一，并与平台串口设置一致）。
- 在你自己的 tb 中加入结束条件（固定时长或等待某个事件），方便在本地快速得到结论。
- 这是模板问题，不要因此怀疑你的 CPU；先排除它再看处理器本身。

## 相关
- 文档：[仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)、[UART 控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/uart_controller/)、[调试思路](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/debug/)
- 卡片：uart-status-byte-lane、base-ram-init-file、sim-vs-board
