---
id: dcp-missing
title: CI 报 DCP does not exist（IP 核与顶层不匹配）
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [DCP does not exist, Runs 36-527, dcp, pll_example, IP 核, xci, 顶层模块, Set as Top, isn't marked synthesis generation, CI]
verified: false
---

## 症状
本地可以综合，推送后 CI 报：

```text
ERROR: [Runs 36-527] DCP does not exist: .../pll_example.dcp
```

（路径中的 IP 名可能不同。）

## 原因
课程问答的解释：工程里存在某个 IP 核（例如 `pll_example`），但当前设置的顶层所对应的设计没有用到它，线上平台就会报这个错误。两种常见情形：
1. 顶层设置错了：CI 使用 xpr 中设置的顶层，而它不是你本次实验的顶层（各实验顶层都例化了 `clock_gen`）。
2. 曾经加入并使用过某个 IP，后来不用了，但 IP 仍留在工程里。

另一种相关报错 `The given file isn't marked synthesis generation` 出现在新加入的 Xilinx IP 上，课程问答给出了在 Tcl Console 中为该 `.xci` 设置 `generate_synth_checkpoint` 属性的办法（见 2020 问答第 44 条）。

## 如何确认
1. 在 Vivado 的 Sources/Hierarchy 窗口看当前顶层是谁（加粗显示），是否是本实验要求的顶层模块。
2. 在 IP Sources 中列出工程里的 IP，逐个确认它在当前顶层下是否被例化。
3. 先看 CI 控制台。若归档含 `runs/*/runme.log`，从中定位报错的 IP 名。若无归档，按 ci-vs-local 卡在本地复现，再用 explain_log 解释首错。

## 怎么改的方向（不给代码）
- 把正确的模块设为顶层（右键 Set as Top），提交更新后的 xpr。
- 删除不再使用的 IP（在 IP Sources 中右键移除），不要只删设计里的例化。
- `ip` 目录只需提交 `.xci`/`.xml`，其余生成文件由 CI 重新生成。

## 相关
- 文档：[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)、[提交与评测](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/submission/)
- 卡片：ci-vs-local、nstd-1-io-standard
