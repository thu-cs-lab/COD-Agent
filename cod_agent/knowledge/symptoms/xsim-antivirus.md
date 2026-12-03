---
id: xsim-antivirus
title: Windows 上 XSim 无法启动或卡在编译步骤
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [xsim, xsim.exe, 找不到, 杀毒软件, antivirus, 重装 Vivado, 应用执行别名, App Execution Aliases, python, executing analysis and compilation step, reset behavioral simulation]
verified: false
---

## 症状
- 点击 Run Simulation 后提示找不到 `xsim.exe`。
- 仿真一直停在 `executing analysis and compilation step`，迟迟不开始。

## 原因
- `xsim.exe` 缺失：安装时被杀毒软件拦截或删除。课程问答给出的位置是 `<Vivado 安装目录>/bin/unwrapped/win64.o/xsim.exe`。
- 课程问答同时提到 Windows 的“应用执行别名”：它会把 `python.exe`/`python3.exe` 指向微软商店的占位程序，建议关闭，并让 PATH 中的 python 指向真实安装。
- 编译步骤卡住时，可能是之前仿真留下的中间文件状态异常；课程问答的处理办法是重置仿真。
- 工程所在磁盘空间不足或没有写权限（检查单要求先确认这一点）。

## 如何确认
1. 在资源管理器中确认上述路径下的 `xsim.exe` 是否存在。
2. 在命令提示符中运行下面的命令，看 `python` 指向哪里：
```shell
where python
```
如果第一个结果位于 `WindowsApps` 目录，说明使用的是应用执行别名。
3. 查看 Tcl Console 中仿真编译步骤的最后几行输出与提示的日志文件（如 `xvlog.log`、`elaborate.log`），用 explain_log 解释。

## 怎么改的方向（不给代码）
- `xsim.exe` 缺失时：暂时关闭杀毒软件后重新安装 Vivado（或修复安装）。
- 在“设置 → 应用 → 应用执行别名”中关闭 Python 相关开关，并确认 PATH 中的 python 是你真正安装的版本。
- 仿真卡住时：在 Run Simulation 上右键，选择 Reset Behavioral Simulation，完成后再重新仿真。
- 确认工程目录有足够空间和写权限，路径不含中文。

## 相关
- 文档：[2025 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2025/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)、[Vivado 使用](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/vivado/vivado/)
- 卡片：vivado-path-issues
