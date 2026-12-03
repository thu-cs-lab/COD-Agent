---
id: base-ram-init-file
title: 仿真时 BaseRAM 没有装入程序（初始化文件路径与格式）
labs: [lab5, lab6, ex2]
keywords: [BASE_RAM_INIT_FILE, EXT_RAM_INIT_FILE, Failed to open BaseRAM init file, Init Size, main.bin, kernel.bin, 绝对路径, 取指为 X, objcopy, 初始化文件]
verified: true
---

## 症状
- 仿真开始时打印 `Failed to open BaseRAM init file`，以及 `BaseRAM Init Size(words): 0`。
- CPU 从 `0x80000000` 取指得到 X，或程序跑到某处后读出 X。

## 原因
- `tb.sv:49-51` 的 `BASE_RAM_INIT_FILE`、`EXT_RAM_INIT_FILE`、`FLASH_INIT_FILE` 默认是 `/tmp/main.bin` 等占位路径，需要改成你本机文件的绝对路径；Windows 路径中的反斜杠要转义（模板注释：`D:\\foo\\bar.bin`）。文件打不开时，tb 只打印上面的提示，SRAM 模型保持未初始化（全为 X）。
- 文件格式不对：tb 按纯二进制读取，应是 `objcopy -O binary` 得到的 `.bin`，而不是 ELF 或文本格式。
- 文件只覆盖开头一段：超出文件长度的内存仍是 X。课程问答记录过实验 6 仿真 kernel.bin 时 `lb` 读出 X，原因是 kernel.bin 不够长；可以把它补齐到 4 MB 再仿真（上板时内存里是随机值而不是 X）。
- lab3/lab4 的 tb 也有同样的参数，但那两个实验不需要预装数据，看到这条提示可以忽略。

## 如何确认
1. 看仿真日志里 `BaseRAM Init Size(words)` 的数值：0 表示没读到文件；非 0 时与文件大小除以 4 对比。
2. 用 vcd_inspect 或波形查看前几次取指的地址与数据。
3. 检查 `.bin` 的大小与开头几个字，可用 rv32_decode 解码开头的指令，确认它是你期望的程序。

## 怎么改的方向（不给代码）
- 在你自己的 tb 中填写正确的绝对路径（注意转义），重新运行仿真并确认 Init Size 非 0。
- 按课程“程序和二进制文件”页面的方法生成 `.bin`；需要时补齐长度。

## 相关
- 文档：[仿真](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/simulation/)、[程序和二进制文件](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab5/program/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)
- 卡片：vivado-path-issues、tb-uart-baud-mismatch、x-propagation
