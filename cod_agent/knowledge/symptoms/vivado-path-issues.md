---
id: vivado-path-issues
title: 路径问题导致 Vivado 打不开工程、综合失败或仿真读不到文件
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [中文路径, 中文用户名, 计算机名, 非法字符, 绝对路径, Can't open project file, xpr, Windows, 路径分隔符, 综合失败, autorun]
verified: false
---

## 症状
- Vivado 综合莫名失败，或报 `Can't open project file ...`。
- 工程在同学电脑上或 CI 上无法使用。
- 仿真读不到初始化文件（见 base-ram-init-file）。

## 原因
- Vivado 不支持中文计算机名和中文目录：工程或 Vivado 安装在含中文的路径下（中文用户名也会把中文带进路径）会导致综合失败。
- 工程路径中含有特殊字符（课程问答提到 `&` 也不行）。
- `thinpad_top.xpr` 中写入了本机绝对路径，换一台机器或在 CI 上就失效。
- Windows 下的个别系统设置也会干扰综合：课程问答记录过注册表中命令提示符的 AutoRun 项导致综合失败的情况。
- testbench 中的文件路径要写绝对路径；Windows 路径里的反斜杠在字符串中需要转义（模板注释给出的形式是 `D:\\foo\\bar.bin`）。

## 如何确认
1. 查看工程完整路径与计算机名是否包含中文、空格以外的特殊字符。
2. 在 `thinpad_top.xpr` 中搜索 `C:/`、`D:/`、`/Users/`、`/home/` 等绝对路径片段。
3. 查看 Vivado 的 Tcl Console 或 `*.runs/synth_1/runme.log` 中的第一条错误，用 explain_log 解释。

## 怎么改的方向（不给代码）
- 把工程放到纯英文、无特殊字符的路径下（例如磁盘根目录下的英文文件夹）；必要时也把 Vivado 装在英文路径。
- 让 xpr 只包含相对路径；不要提交带本机路径的工程文件。
- 只在 testbench 参数中使用本机绝对路径，并注意转义。

## 相关
- 文档：[Vivado 使用](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/vivado/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[2020 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2020/)
- 卡片：ci-vs-local、base-ram-init-file、xsim-antivirus
