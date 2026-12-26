---
id: lab3
title: 实验 3：Wishbone SRAM 控制器
labs: [lab3]
keywords: [SRAM, sram_controller, Wishbone, sram_tester, wb_mux_2, test_done, test_error, 三态门, inout, base_ram_data, be_n, 随机种子, 内存总线分析, lab3_top, lab3_tb]
verified: false
---

## 目标与交付物
- 实现 Wishbone 从设备 `sram_controller`，按 SRAM 的读写时序访问 BaseRAM 和 ExtRAM，支持 `SEL` 字节使能；只需编写这一个模块，不必修改 `lab3_top` 和 `sram_tester`。
- 仿真验证；上板时把随机种子设在拨码开关上，按 `push_btn` 启动测试，看 LED 结果并用“内存总线分析”记录访存序列。
- 通过自动评测并标记最终版本；实验报告（状态机设计、仿真波形、与平台记录的前 20 次读写对比、思考题）。

## 关键文件与信号
- `thinpad_top.srcs/sources_1/new/lab3/sram_controller.sv`：`:34` 处 TODO；端口有 `wb_cyc_i`、`wb_stb_i`、`wb_ack_o`、`wb_adr_i`、`wb_dat_i`、`wb_dat_o`、`wb_sel_i`、`wb_we_i`，以及 `sram_addr`（20 位字地址）、`sram_data`（inout）、低有效的 `sram_ce_n`、`sram_oe_n`、`sram_we_n`、`sram_be_n`。
- `lab3_top.sv`：`sys_clk = clk_10M`、`sys_rst = reset_of_clk10M`（`:111-112`）；`uart_rdn`/`uart_wrn` 置 1 以免与 BaseRAM 冲突（`:115-116`）；`test_start = push_btn`，`random_seed = dip_sw`；`leds[0] = test_done`，`leds[1] = test_error`；仿真专用的 `test_error_round`、`test_error_addr`、`test_error_read_data`、`test_error_expected_data`。
- 地址映射（`wb_mux_2`）：BaseRAM `0x8000_0000`，ExtRAM `0x8040_0000`，掩码均为 `0xFFC0_0000`（`:220-221`、`:236-237`）；`.wbm_err_o()` 悬空（`:214`）。
- `sram_tester`：`TEST_ROUNDS = 1000`，先写 1000 次再读 1000 次；`SEL` 有整字、半字和单字节多种组合；出错后停在 `ST_ERROR`。

## 常见症状 → 可能原因 → 如何取证
- 仿真结束时 `test_done`、`test_error` 都是 0 → 旧模板在 11.2 µs 就结束，修订版有完成检查。确认是否先碰到工具的时限 → 卡片 lab3-tb-false-pass。
- Master 停在 `ST_WRITE_ACTION`/`ST_READ_ACTION` 不动 → 控制器没有给出 ACK，或 ACK 依赖了不该依赖的条件 → 卡片 wishbone-stuck-no-ack。
- 读回的数据某些字节是 Z 或 X → 三态门方向、`be_n` 位宽或极性不对，或 CPLD 串口没有禁用 → 卡片 sram-tristate-xz。
- 写入位置错乱 → 字节地址没有转换成字地址 → 卡片 sram-byte-word-address。
- `test_error` 为 1 → 在失败读的 ACK 采样沿核对 `wbm_adr_o`、`wbm_sel_o`、`wbm_dat_i` 和 `u_sram_tester.data_expected`，再回查对应写操作。旧版 `817ccb0`、`a6fe4ac` 进入 `ST_ERROR` 后才采样，地址和预期值已清零。修订版在读 ACK 时锁存，可直接查看 `test_error_round`、`test_error_addr` 和读出/预期数据。
- 四态仿真中，旧版可能漏掉 X/Z。修订版只比较 `SEL` 选中的字节，选中字节含 X/Z 也判失配，未选中字节不参与比较。Verilator 的二态仿真无法验证该项，需用四态仿真器复查。
- 仿真报 `lfsr_prng.sv:71` 一类的错误（开源仿真器）→ 卡片 icarus-unpacked-array-param。
- 仿真正确但上板失败 → 检查是否满足 SRAM 时序（地址、数据和使能信号的建立与保持）、是否有 latch 或 X → 卡片 sim-vs-board。
- 平台记录与仿真的地址对不上 → 平台只记录 BaseRAM，显示的是抹去最低两位的 Wishbone 字节地址；仿真中的种子要与上板一致（评测用 `0x1` 和 `0x6`，模板 tb 用 `0x2`）。
- 用平台的内存读写工具查看 SRAM 后，设计像被重置了 → 该工具读写时会清空并重新下载 FPGA（实验 3 文档“实验提示”第 2 条），属正常现象。

## 本地复现建议
1. hdl_lint 检查 `sram_controller.sv`。
2. hdl_simulate 选 lab3 预设。若 `lab3_tb` 例化 `sram_test_monitor`，用 `files` 补上 `thinpad_top.srcs/sim_1/new/sram_test_monitor.sv`。预设时限 1 ms，要观察修订版的 10 ms 超时，需将 `stop_ns` 设得更长。用自己的 tb 对齐评测种子并确认所有轮次都已完成。
3. vcd_inspect 查看一次读和一次写：`wb_stb_i`、`wb_ack_o`、`sram_addr`、`sram_be_n`、`sram_ce_n`/`sram_oe_n`/`sram_we_n` 与 `sram_data`，核对时序和字节使能。
4. 综合或比特流报错时，用 explain_log 解释日志。

## 助手不代写的部分
SRAM 控制器的状态机和三态门处理由你完成。助手可以讲解 SRAM 读写时序、Wishbone 握手、三态门的含义，并对照你的波形指出第一处不符合时序或协议的地方，但不会给出控制器代码。

## 相关文档
- [实验 3](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/lab3/)、[SRAM](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram/)、[Wishbone 总线协议](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/wishbone/)
- [Wishbone SRAM 控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/sram_controller/)、[三态门](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/tri_state/)
- [2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2021 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2021/)
- 卡片：lab3-tb-false-pass、wishbone-stuck-no-ack、sram-tristate-xz、sram-byte-word-address、icarus-unpacked-array-param、pll-lock-reset、sim-vs-board、reset-polarity
