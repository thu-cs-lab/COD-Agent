---
id: icarus-unpacked-array-param
title: Icarus 无法编译 lab3（lfsr_prng.sv 的非压缩数组参数）
labs: [lab3]
keywords: [Icarus, iverilog, lfsr_prng, unpacked array parameters, sorry, Verilator, XSim, 开源仿真器, 编译失败]
verified: true
---

## 症状
用 Icarus Verilog（iverilog）编译 lab3 工程时报错并停止：

```text
lfsr_prng.sv:71: sorry: unpacked array parameters are not supported yet.
```

## 原因
- `sources_1/new/common/lfsr_prng.sv` 是课程提供的随机数发生器，被 `sram_tester` 使用。它在第 71 行用到了“非压缩数组类型的参数”，这是 SystemVerilog 语法，Icarus（实测 13.0）尚未支持。
- 这不是你的代码问题，也不要修改课程提供的文件。
- 其他开源仿真的已知限制：处理器 tb 里的 Flash 模型 `28F640P30.v` 在 Icarus 下需要替身；`pll_example` 是 Vivado IP，没有可移植模型，开源仿真只能用行为级替身（锁定延迟是近似值）。

## 如何确认
1. 看报错的文件是否是 `lfsr_prng.sv`，行号是否为 71。
2. 用 env_check 查看本机是否有 Verilator（需要 5.x，支持 `--binary --timing`）或 Vivado。

## 怎么改的方向（不给代码）
- lab3 用 Verilator 或 Vivado XSim 仿真；助手用 hdl_simulate 跑 lab3 时应选择 Verilator。
- 开源仿真器的结果只作为参考（替身模型、时序近似），关键结论请在 XSim 中或上板复核。
- 若只想检查自己写的模块，可用 hdl_lint 做静态检查；课程文件本身（例如 `lfsr_prng.sv`）会产生大量位宽警告，先看你自己写的文件。

## 相关
- 文档：[仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)、[实验 3](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/lab3/)
- 卡片：lab3-tb-false-pass、pll-lock-reset
