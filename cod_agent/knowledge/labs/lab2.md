---
id: lab2
title: 实验 2：ALU、寄存器堆与控制状态机
labs: [lab2]
keywords: [ALU, 寄存器堆, regfile, 状态机, FSM, POKE, PEEK, push_btn, dip_sw, leds, SRA, ROL, 移位, 边沿检测, 0 号寄存器, lab2_top, lab2_tb]
verified: false
---

## 目标与交付物
- 16 位 ALU（组合逻辑），支持 ADD=1、SUB=2、AND=3、OR=4、XOR=5、NOT=6、SLL=7、SRL=8、SRA=9、ROL=10；移位量超过 16 时按 B 除以 16 的余数移位。
- 32 个 16 位寄存器的寄存器堆，1 个写端口、2 个读端口；0 号寄存器恒为 0，对它的写入被忽略。
- 控制状态机：拨码开关给出一条 32 位指令，每按一次 `push_btn` 执行一条（长按也只执行一次）。R-Type 做运算，I-Type 的 POKE 把立即数写入寄存器，PEEK 把寄存器的值显示在 LED 上。
- ALU、寄存器堆和整体流程的仿真波形；云平台验证截图（整体只需验证 POKE、1~2 条计算指令和 PEEK）；通过自动评测并标记最终版本；实验报告与思考题。

## 关键文件与信号
- 顶层 `thinpad_top.srcs/sources_1/new/lab2/lab2_top.sv`：PLL 与复位和选做实验 0 相同（使用 `reset_of_clk10M`），`:108`、`:110` 两处 TODO 是你要补充的信号声明和模块例化。
- 指令字段：`[2:0]` 区分类型（`001` 为 R-Type，`010` 为 I-Type），`[6:3]` 为 op（I-Type 中 `0001` 是 POKE、`0010` 是 PEEK），`[11:7]` 为 rd，`[19:15]` 为 rs1，`[24:20]` 为 rs2，I-Type 的立即数在 `[31:16]`；R-Type 计算 `rd = rs1 OP rs2`。
- 测试 `sim_1/new/tb/lab2_tb.sv`：用宏 `inst_rtype`、`inst_poke`、`inst_peek` 构造指令；样例在 1300 ns 第一次按键，之后每 1200 ns 按一次，依次 POKE r1~r31；“随机测试各种指令”处留给你补充；最后 `#10000 $finish`。
- 文档给出的一种状态划分：INIT → DECODE → CALC → WRITE_REG，或 DECODE → READ_REG，完成后回到 INIT。

## 常见症状 → 可能原因 → 如何取证
- 按一次执行了多次 → 把按键电平当成了触发信号 → 看一次按键期间触发信号为 1 的周期数，应只有 1 个。
- 仿真里 r1 没有被写入 → 第一次按键（1300 ns）时复位可能还没释放：仿真中 PLL 锁定约需 2000 ns（2023 问答）→ 检查 1300 ns 时 `reset_of_clk10M` 是否仍为 1。卡片 pll-lock-reset。
- PEEK r0 不为 0 → 写 0 号寄存器没有被忽略 → 先 POKE r0 再 PEEK r0；如果只在上板时出错，检查复位时是否对整个寄存器数组整体赋值（2022 问答指出 Vivado 综合这种写法会出问题，建议逐个复位）。
- SRA 左侧补 0 → 有符号与无符号类型处理不当 → 用最高位为 1 的数测试。卡片 signed-shift。
- 移位量超过 16 时结果全 0，或 ROL 在移位量为 0 时出错 → 没有按“除以 16 取余”处理 → 用 B = 0、1、15、17 分别测试（B = 16 文档未明说，按取余是移 0 位）。
- 综合出现 latch 警告 → `always_comb` 的某些分支（如 ALU 的默认分支）漏了赋值 → 卡片 latch-inferred。
- 报多驱动错误 → 同一信号在两个 always 块或 always 与 assign 中都被赋值 → 卡片 multi-driven。
- 结果是 X → 寄存器堆没有复位，或读了从未写过的寄存器 → 卡片 x-propagation。
- 仿真卡住并提示 `Iteration limit` → ALU 与控制逻辑之间形成了组合环 → 卡片 combinational-loop-iteration-limit。

## 本地复现建议
1. hdl_lint 检查 ALU、寄存器堆和控制器文件。
2. hdl_simulate 先用你自己的 tb 单独测 ALU 和寄存器堆，再运行 `lab2_tb` 测整体。
3. vcd_inspect 查看 `reset_of_clk10M`、按键触发信号、状态寄存器、寄存器堆写端口（地址、数据、使能）和 `leds`，找出第一处与预期不符的时刻。
4. 综合或实现报错时，用 explain_log 解释 `runme.log`。

## 助手不代写的部分
ALU、寄存器堆、控制状态机，以及单独测试 ALU 和寄存器堆的测试平台、`lab2_tb` 中“随机测试各种指令”处的测试序列都由你完成。助手可以解释各运算（尤其是 SRA 和 ROL）的定义、状态机的划分方法和应该测哪些情况，帮你分析波形中的问题，但不会给出模块代码或测试代码。

## 相关文档
- [实验 2](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab2/lab2/)、[选做实验 0](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex0/lab0/)（按键检测）
- [SystemVerilog 语言](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/systemverilog/)、[Vivado 开发环境中的仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)
- [作业提交流程](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/submission/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[2024 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2024/)
- 卡片：pll-lock-reset、signed-shift、latch-inferred、multi-driven、x-propagation、combinational-loop-iteration-limit
