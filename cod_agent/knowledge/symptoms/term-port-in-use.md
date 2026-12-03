---
id: term-port-in-use
title: QEMU 端口被占用或 term 连不上（6666/1234）
labs: [lab1, lab6, ex2]
keywords: [Address already in use, Failed to find an available port, Failed to establish TCP connection, 6666, 1234, QEMU, term.py, make sim, 端口占用, gdb, 欢迎语]
verified: true
---

## 症状
- `make sim` 启动 QEMU 时报 `Failed to find an available port: Address already in use`。
- term 打印 `Failed to establish TCP connection` 后退出，或者一直停在等待欢迎语的状态。

## 原因
- kernel 的 `make sim` 以 `-serial tcp::6666,server -s` 启动 QEMU：串口监听 TCP 6666，`-s` 再打开 gdb 端口 1234。上一次的 QEMU 没退出、或其他程序占用了这两个端口时，新的 QEMU 起不来。
- term 用 `-t 127.0.0.1:6666` 连接 QEMU 的串口；QEMU 没在运行、端口写错时连不上。
- term 默认先等待监控程序发出的欢迎语 `MONITOR for RISC-V - initialized.`；如果这句已经被之前的连接读走，term 会一直等（可用 `-c` 跳过等待）。

## 如何确认
Linux/macOS：
```shell
lsof -i tcp:6666 -n -P
lsof -i tcp:1234 -n -P
```
Windows（命令提示符）：
```shell
netstat -ano | findstr :6666
tasklist /FI "PID eq <上一条输出的PID>"
```
看占用端口的是不是残留的 QEMU 进程。

## 怎么改的方向（不给代码）
- 结束残留的 QEMU 进程后再 `make sim`；或者换一个空闲端口，同时修改 QEMU 命令和 term 的 `-t` 参数，两边保持一致。
- 不需要 gdb 时，1234 端口冲突同样可以靠结束旧进程或换端口解决。
- 先启动 QEMU，再启动 term；重连时考虑 `-c`。

## 相关
- 文档：[2023 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2023/)、[监控程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)、[RISC-V 汇编与调试](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/riscv-assembly/)
- 卡片：riscv-toolchain-prefix、supervisor-version-mismatch
