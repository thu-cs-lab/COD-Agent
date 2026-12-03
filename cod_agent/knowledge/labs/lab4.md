---
id: lab4
title: 实验 4：Wishbone Master 与内存串口
labs: [lab4]
keywords: [Wishbone Master, lab4_master, uart_controller, wb_mux_3, 串口, UART, 0x10000005, 0x10000000, SEL, 4'b0010, 回显, 直连串口, 115200, dip_sw, addr+4, lab4_top, lab4_tb]
verified: false
---

## 目标与交付物
- 在 `lab4_master` 中实现 Wishbone Master 状态机，同时访问课程提供的串口控制器和你在实验 3 写的 SRAM 控制器。
- 评测流程：拨码开关给出起始地址 `addr`（Wishbone 字节地址，例如 `0x8000_1000`，需对齐到 4 字节）→ 按复位 → 平台从直连串口发来 10 个随机字节 → 每收到一个字节就写入 `addr+4*i` 这个字的最低 8 位，再把它从串口发回；平台比较回显数据和 BaseRAM 中各字的最低 8 位。
- 仿真波形、上板截图、通过自动评测并标记最终版本、实验报告（状态机设计、思考题）。

## 关键文件与信号
- `thinpad_top.srcs/sources_1/new/lab4/lab4_master.sv`：`:8` 处添加你需要的输入（例如拨码开关），`:21` 处实现状态机（注释里的“实验 5”是旧编号）。
- `lab4_top.sv`：`uart_rdn`/`uart_wrn` 置 1（`:115-116`）；例化 Master 时在 `:136` 处连接你添加的信号；`wb_mux_3` 映射 BaseRAM `0x8000_0000`、ExtRAM `0x8040_0000`（掩码 `0xFFC0_0000`，`:198-199`、`:214-215`）和串口 `0x1000_0000`（掩码 `0xFFFF_0000`，`:230-231`）；`.wbm_err_o()` 悬空（`:192`）。
- 串口控制器 `uart_controller.sv`：在 `:302-305` 以 `CLK_FREQ` 10 MHz、`BAUD` 115200 例化，接直连串口 `txd`/`rxd`；数据寄存器 `0x1000_0000`，状态寄存器 `0x1000_0005`（bit 0 收到数据，bit 5 可以发送）。
- 非对齐访问：读 `0x1000_0005` 时保持原地址、`SEL` 为 `4'b0010`，状态在 `DAT_I[15:8]`；读写数据寄存器用 `SEL` 为 `4'b0001`、数据在最低字节（Wishbone Master 实现一节）。
- 测试 `sim_1/new/tb/lab4_tb.sv`：`dip_sw = 32'h2`（`:46`），按 20 次 `push_btn`，然后发送 `0x32`、`0x33` 两个字节（`:65`、`:67`），收到 FPGA 发出的字节时打印 `uart received 0x..`。

## 常见症状 → 可能原因 → 如何取证
- 用模板 tb 仿真，Master 第一次写 SRAM 就卡住 → `0x2` 不在任何从设备的地址范围内 → 卡片 lab4-tb-unmapped-addr。
- 一直轮询不到“收到数据”，或读到的状态不变 → 地址被对齐成 `0x1000_0004`、`SEL` 或取数的字节位置不对 → 卡片 uart-status-byte-lane。
- 回显的字节重复出现 → 收到 ACK 后没有撤销 `STB`：串口控制器对持续的 `STB` 会反复应答并再次发送（由控制器代码推断，2022 问答也强调 ACK 后应将 `STB` 置 0）→ 看写数据寄存器时 `STB` 为 1 的周期数。
- 仿真正常、平台上没有回显 → 平台没有选“直连串口”、波特率不是 115200 或串口没开（2022 问答）；改过系统时钟却没改 `CLK_FREQ` → 先核对平台设置，再核对时钟参数。
- 评测时一直没有动作 → 实验流程中没有按 `push_btn` 的步骤 → 检查是否在复位结束后就锁存地址并开始等待串口数据。
- SRAM 中的数据位置不对 → 地址没有每次加 4，或字节地址与字地址混淆 → 卡片 sram-byte-word-address。
- `base_ram_data` 低 8 位出现 X → CPLD 串口没禁用，或三态门有问题 → 卡片 sram-tristate-xz。
- 等待 ACK 期间请求内容在变化 → Wishbone 要求等待应答时保持 `CYC`、`STB`、`ADR`、`WE`、`SEL`、写数据不变 → 卡片 wishbone-stuck-no-ack。

## 本地复现建议
1. hdl_lint 检查 `lab4_master.sv` 和你修改过的顶层。
2. hdl_simulate：在你自己的 tb 里把 `dip_sw` 改成 BaseRAM 中对齐的地址，发送更多字节并给每个字节留足间隔，再运行。
3. vcd_inspect 查看 Master 状态、`wbm_adr_o`、`wbm_sel_o`、`wbm_we_o`、`wbm_stb_o`、`wbm_ack_i`、`wbm_dat_i`，确认“读状态 → 判断 → 读数据 → 写 SRAM → 读状态 → 写数据”的顺序。
4. explain_log 可以解释仿真输出和综合日志。

## 助手不代写的部分
Master 状态机由你完成。助手可以解释 Wishbone 握手、非对齐访问时 `SEL` 与数据位置的对应关系、串口控制器寄存器的含义，并对照你的波形指出问题，但不会给出状态机代码。

## 相关文档
- [实验 4](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/lab4/)、[Wishbone Master 实现](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/wishbone_master/)
- [Wishbone 串口控制器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/uart_controller/)、[串口](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab4/uart/)、[Wishbone 总线协议](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/wishbone/)
- [云实验平台使用方法](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/instructions/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)
- 卡片：lab4-tb-unmapped-addr、uart-status-byte-lane、wishbone-stuck-no-ack、sram-byte-word-address、sram-tristate-xz、reset-polarity
