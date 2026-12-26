---
id: lab6
title: 大实验（lab6）：五级流水线处理器运行监控程序
labs: [lab6]
keywords: [五级流水线, pipeline, 监控程序, supervisor, kernel.bin, term, B 扩展, 0.92, .word, UTEST, show-utest, 性能测试, 前递, 冲刷, EN_UART16550, start mark, 欢迎语]
verified: false
---

## 目标与交付物
- 实验 5 只要求目标程序的 8 条指令。大实验（实验 6）要实现五级流水线 CPU，支持基础版监控程序的 19 条 RV32I 指令，能与 term 交互并运行自带测例。核对实验 1 的反汇编，其程序用到的额外 RV32I 指令也须实现，随程序一并验收。
- 额外实现分配给本组的 3 条 RISC-V B 扩展指令，编码一律以 0.92 版本为准。
- 用 SRAM 存放监控程序的代码和数据，用串口与 PC 通信；中断、异常和虚拟内存是提高要求（见 ex2）。
- 报告：结构图、数据前传的实现与冲突波形、扩展功能说明、思考题、小组分工表；通过自动评测并标记最终版本。

## 关键文件与信号
- 在实验 5 的顶层上继续，去掉演示串口。仿真时把 `tb.sv` 的 `BASE_RAM_INIT_FILE` 指向 `kernel.bin`，检查波特率并将演示回显检查换成自己的监控程序测试。
- supervisor-rv v1.19 的 `kernel` 目录下，普通 `make` 默认 `EN_INT=n EN_PAGING=n EN_UART16550=y`，生成 `kernel.elf`、`kernel.bin` 和反汇编 `kernel.asm`。`make show-utest` 列出入口，用 G 命令运行。
- 2026 评测使用直连串口，所有镜像都要 `EN_UART16550=n`。切换配置前先 `make clean`。基础功能和性能用 `make EN_UART16550=n`，需复现写入后执行 `FENCE.I` 的版本时再加 `EN_FENCEI=y`。中断、分页和 M 态启动参数见 ex2 卡。复现特定评测时以平台对应的镜像及说明为准（本卡未实测）。
- 地址：监控程序代码从 `0x80000000` 开始，用户程序 `0x80100000`-`0x803FFFFF`，用户数据 `0x80400000`-`0x807EFFFF`，监控程序数据 `0x807F0000` 起。
- term 协议（`term.py`）：先读 33 字节欢迎语 `MONITOR for RISC-V - initialized.`，再发 `W` 等待 xlen（4）；G 命令后监控程序先回 `0x06`，结束回 `0x07`，`0x80` 表示异常，`0x81` 表示超时。

## 常见症状 → 可能原因 → 如何取证
- 直连串口欢迎语前多出 `0x0c` → 默认 `EN_UART16550=y` 时初始化向 DLL 写 12，DLL 与数据寄存器同址，可能多发一个字符 → 核对镜像与串口配置，按上面的评测参数重新编译。
- 仿真 `kernel.bin` 时部分 `lb` 读出 X → `kernel.bin` 不足 4 MB（2020 问答第 40 条）→ 补齐到 4 MB 再仿真。
- 欢迎语缺字、乱码或字符重复 → 串口状态读取、字节位置或重复发起请求的问题 → 卡片 uart-status-byte-lane、tb-uart-baud-mismatch；暂停期间不要重复发起已完成的请求（“气泡和冲刷流水线”一节）。
- term 打印 `start mark should be 0x06` 或 `Got unexpected XLEN` → 命令处理过程中 CPU 执行出错或串口字节错位 → 在仿真中按 term 协议发送命令字节（字节之间留足间隔，2020 问答第 41 条、2022 问答），对照 `kernel.asm` 找第一处偏差。
- G 运行测例后结果错或不返回 → 数据冲突、x0 前递、分支冲刷 → 卡片 load-use-hazard、forwarding-x0、branch-flush。
- B 扩展指令结果不对 → 按其他版本的编码实现了 → 用 `.word` 写入机器码测试（2022 问答），用 rv32_decode 按 0.92 版本译码核对。
- 性能测试 30 s 内跑不完 → 访存周期太多 → 2022 问答建议减少 Wishbone 访存周期、加缓存、在无时序违约的前提下提高主频，且不要使用多个时钟 → 卡片 timing-not-met。
- 公开测例通过、隐藏测例失败或上板无反应 → 复位后有 X，或 CPU 改写了代码区 → 上传 bin 后检查 BaseRAM 中的代码是否仍完整；卡片 x-propagation、reset-polarity、sim-vs-board。
- CI 生成比特流失败 → 卡片 ci-vs-local、dcp-missing、nstd-1-io-standard。

## 本地复现建议
1. 用同版本 kernel 在 QEMU 中作行为参考，串口开关与模拟器的设备匹配。复现上板串口行为时使用直连版本。
2. hdl_simulate 以补齐的 `kernel.bin` 为 BaseRAM 初始化文件，先确认欢迎语完整，再在 tb 中发送命令字节，观察回复。
3. vcd_inspect 查看 PC、写回（使能、rd、数据）和 Wishbone 信号，用 `kernel.asm` 对照，定位 PC 或寄存器第一次出错的时刻。
4. rv32_decode 译码出错 PC 附近的指令和 B 扩展指令。
5. explain_log 解释 CI 的 `runme.log`、综合、实现和时序报告。

## 助手不代写的部分
流水线 CPU、冲突处理、B 扩展指令和测试程序由你们小组完成。助手可以讲解监控程序与 term 的交互、流水线冲突的分析方法、波形定位思路，帮你译码与解释日志，但不会给出 CPU 模块代码或可直接使用的测试程序。

## 相关文档
- [大实验：五级流水线 RISC-V 处理器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab6/lab6/)、[监控程序和终端程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)
- [气泡和冲刷流水线](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-bubbles-flush/)、[仲裁器](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/pipeline-arbiter/)、[调试思路与测试用例](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/debug/)
- [2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：load-use-hazard、forwarding-x0、branch-flush、uart-status-byte-lane、base-ram-init-file、supervisor-version-mismatch、timing-not-met、x-propagation、ci-vs-local、riscv-toolchain-prefix
