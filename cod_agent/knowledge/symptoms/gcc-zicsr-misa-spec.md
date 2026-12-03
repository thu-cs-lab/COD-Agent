---
id: gcc-zicsr-misa-spec
title: 新版 GCC 编译带中断/页表的监控程序报 zicsr
labs: [lab1, lab6, ex2]
keywords: [zicsr, misa-spec, extension zicsr required, unrecognized opcode, csrw, EN_INT, EN_PAGING, GCC 12, binutils, kernel 编译失败]
verified: true
---

## 症状
用 `make EN_INT=y` 或 `make EN_PAGING=y` 编译 supervisor-rv 的 kernel 时失败：

```text
kern/init.S:114: Error: unrecognized opcode `csrw mtvec,s0', extension `zicsr' required
```

基础版 kernel 不受影响：CSR 指令都在 `ENABLE_INT`/`ENABLE_PAGING` 条件编译块里。

## 原因
- kernel 的 `Makefile` 用 `-march=rv32i` 汇编。较新的 RISC-V 工具链（GCC 12 起、binutils 2.38 起）默认采用新版 ISA 规范，CSR 指令被划入单独的 Zicsr 扩展，只写 `rv32i` 就不再接受 `csrw` 等指令。
- 课程工具包附带的 GCC 8.3.0、文档示例中的 SiFive GCC 10.1.0 不受影响；Homebrew、Linux 发行版自带的新工具链会遇到（实测 GCC 16.2.0 报上面的错误）。
- 反过来，老版本编译器不认识 `_zicsr` 后缀，会报 `unsupported ISA subset`。
- 打开 `EN_FENCEI=y` 时，`fence.i` 可能因同一原因报 zifencei（未实测）。

## 如何确认
```shell
riscv64-unknown-elf-gcc --version
```
（前缀按你安装的工具链调整。）版本号为 12 或更高，且报错指向 CSR 指令，即为此问题。也可以用 env_check 检查本机工具链。

## 怎么改的方向（不给代码）
- 在 make 命令行覆盖 `CC`，让它带上 `-misa-spec=2.2`（让编译器沿用旧版规范），不必修改 Makefile。实测这样可以编出带中断和页表的 kernel.bin。
- 另一种做法是把 `-march` 改为 `rv32i_zicsr`，但这要修改 Makefile，且老编译器不认。
- 编好后记录你用的 EN_* 参数，确保与评测使用的版本（supervisor v1.19）和选项一致。

## 相关
- 文档：[监控程序](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab1/monitor/)、[进阶实验概述](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/overview/)、[NPU 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex2/npu-faq/)
- 卡片：riscv-toolchain-prefix、supervisor-version-mismatch
