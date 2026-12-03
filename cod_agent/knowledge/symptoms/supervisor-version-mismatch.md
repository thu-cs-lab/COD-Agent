---
id: supervisor-version-mismatch
title: 监控程序版本不一致：旧版分页 kernel 在新 QEMU 上报异常
labs: [lab1, lab6, ex2]
keywords: [supervisor, 监控程序版本, v1.19, db17bbc, 工具包, EN_PAGING, 页表项, PTE, 0xf1, mcause, exception during execution, QEMU]
verified: true
---

## 症状
- 用课程 Windows 工具包里的监控程序源码编译带页表（并带中断）的 kernel，在新版 QEMU 上运行，term 执行 G 命令后提示 `supervisor reported an exception during execution`，并打印 mepc/mcause/mtval（实测 G 地址 0x0 时 mcause 为 `0x0000000c`，即取指缺页）。
- 同样的程序在别人的环境或评测中表现不同。

## 原因
- 评测使用 supervisor-rv v1.19。课程工具包固定的是更早的版本（db17bbc）。
- 旧版在 `kern/init.S` 里给“指向下一级页表”的非叶页表项写入标志 `0xf1`（置了 D/A/U 位）。新版特权级规范把非叶页表项的这些位定为保留位，置位时必须触发缺页；新版 QEMU（实测 11.1.3）照此执行。v1.19 只设置 V 位（`0x01`），并在源码注释中说明了原因。
- 工具包附带的 thinpad_top 副本也是旧目录结构和旧编号（当时 lab4 为 SRAM、lab5 为串口），不要拿它代替课程模板。

## 如何确认
1. 在 kernel 源码 `kern/init.S` 中找到建立页表的位置，看非叶页表项 `ori` 的立即数是 `0xf1` 还是 `0x01`。
2. 用 v1.19 编译同样选项的 kernel 再跑一次：在 term 中执行 T 命令，v1.19 打印 `Page table at 80002000`。
3. 记录你使用的 kernel 版本和 EN_* 参数；如果自己的 CPU 实现了页表，它对非叶页表项保留位的处理也要符合规范。

## 怎么改的方向（不给代码）
- 改用 v1.19 的监控程序源码重新编译（与评测一致），而不是工具包里的旧副本。
- 实现页表遍历时对照规范处理保留位；用与评测相同的 kernel 生成参考轨迹再比对。

## 相关
- 文档：[进阶实验概述](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/overview/)、[页表](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/page-table/)、[监控程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)
- 卡片：gcc-zicsr-misa-spec、term-port-in-use
