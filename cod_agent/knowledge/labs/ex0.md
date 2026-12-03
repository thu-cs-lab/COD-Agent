---
id: ex0
title: 选做实验 0：按键计数器
labs: [ex0]
keywords: [计数器, counter, trigger, 按键检测, 边沿检测, push_btn, reset_btn, SEG7_LUT, 数码管, lab0_top, lab0_tb, 选做实验]
verified: false
---

## 目标与交付物
用 SystemVerilog 实现一个 4 位按键计数器：每按一次 `push_btn` 加 1，到 `0xF` 后不再增长，任何时刻按 `reset_btn` 清零，计数值显示在七段数码管上；并在云平台上验证。借此熟悉 Vivado、仿真和平台流程（选做）。

## 关键文件与信号
- 顶层 `thinpad_top.srcs/sources_1/new/lab0/lab0_top.sv`：
  - `pll_example clock_gen` 由 `clk_50M` 生成 `clk_10M`，`reset_btn` 接到 PLL 的 `reset`；`locked` 经 `:101-104` 转成高有效复位 `reset_of_clk10M`。
  - 待完成：`counter u_counter`（`:113`，需要在 lab0 目录新建 `counter.sv`）、按键检测模块（`:122`）、`SEG7_LUT` 数码管译码（`:125`）。
  - 内部信号：`trigger`（按键检测输出）、`count[3:0]`。
- 测试 `sim_1/new/tb/lab0_tb.sv`：`reset_btn` 在 100–200 ns 为 1；从 300 ns 起每 200 ns 按一次 `push_btn`（共 20 次，每次 100 ns）；最后一次按键后 10 µs 结束。

## 常见症状 → 可能原因 → 如何取证
- 综合/仿真报找不到模块 `counter` → 文件没建或没加入工程 → 检查 `thinpad_top.xpr` 中是否有该文件、Sources 窗口是否显示。
- 计数比按键次数少 → 前约 2 µs PLL 未锁定，早期按键落在复位期间（按 tb 时间推算约一半，未实测）→ 波形中记下 `reset_of_clk10M` 的下降沿，只数其后的按键。卡片 pll-lock-reset。
- 按一次加很多 → 用了按键电平而不是“按下的那一刻” → 看 `trigger` 在一次按键中为 1 的周期数，应只有 1 个周期。
- `count` 一直是 X → 没有复位分支或复位接错 → 看复位释放前后 `count` 的值。卡片 x-propagation、reset-polarity。
- 超过 F 后回绕成 0 → 饱和条件没处理 → 构造 16 次以上按键观察。
- 仿真正确、上板异常 → latch、多时钟、复位未接 `locked` → 查综合警告。卡片 sim-vs-board、latch-inferred。
- 生成比特流报 NSTD-1/UCIO-1 → 顶层选错或改了端口。卡片 nstd-1-io-standard。

## 本地复现建议
1. hdl_lint 检查你新建的文件（课程文件本身的警告可以先忽略）。
2. hdl_simulate 运行 `lab0_tb`（开源仿真使用行为级 PLL 替身，锁定约 2000 ns，结论需在 XSim 中复核）。
3. vcd_inspect 查看 `locked`、`reset_of_clk10M`、`push_btn`、`trigger`、`count`：统计复位释放后 `trigger` 的脉冲数，与 `count` 的最终值比较。
4. 综合或 CI 失败时，用 explain_log 解释 `runme.log`。

## 助手不代写的部分
计数器模块、按键检测模块和数码管的连接都由你完成。助手可以用文字解释边沿检测、同步复位、饱和计数的思路，帮你画出预期波形，并对照你自己的波形指出第一处不符。

## 相关文档
- [选做实验 0](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex0/lab0/)
- [实验平台的顶层项目](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/thinpad_top/)
- [仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)、[Vivado 使用](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/vivado/)
- [错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：pll-lock-reset、reset-polarity、x-propagation、latch-inferred、sim-vs-board、nstd-1-io-standard
