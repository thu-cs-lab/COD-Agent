---
id: lab3-tb-false-pass
title: lab3 旧模板提前结束，仿真“没有报错”却未完成测试
labs: [lab3]
keywords: [lab3_tb, sram_tester, test_done, test_error, leds, TEST_ROUNDS, 11.2us, 假通过, finish, 仿真时长, 随机种子]
verified: true
---

## 症状
- lab3 仿真正常结束，没有任何报错，于是以为 SRAM 控制器写对了；上板或评测却失败。
- 即使控制器只是空壳（TODO 未实现），仿真也“安静地”结束。

## 原因
- 以下实测针对旧模板 `817ccb0`。修订版可通过 `sram_test_monitor` 识别，会检查完成、错误与超时（默认 10 ms）。先检查自己的 `lab3_tb.sv` 属于哪种。
- 旧版 `lab3_tb.sv:56-62` 复位后只等 1 µs（此时 PLL 尚未锁定），在 1.2 µs 把 `push_btn` 置 1 并保持，然后 `#10000 $finish`，即 11.2 µs 结束。
- tb 没有检查 `test_done`（`leds[0]`）和 `test_error`（`leds[1]`）。
- `sram_tester` 的 `TEST_ROUNDS` 为 1000：先写 1000 次再读 1000 次，每次访问至少占用两个 10 MHz 周期，整个测试至少需要数百微秒，11.2 µs 内不可能完成。
- 用未实现的控制器实测：结束时 `test_done=0`、`test_error=0`，Master 停在 `wbm_cyc=1 wbm_stb=1 wbm_ack=0 wbm_adr=80260003`，日志里没有任何错误提示。

## 如何确认
1. 仿真结束时读出 `test_done`、`test_error` 两个值：只有 `test_done=1` 且 `test_error=0` 才算通过；两者都为 0 说明测试根本没跑完。
2. 看 `u_sram_tester` 的状态是否停在 `ST_WRITE_ACTION`/`ST_READ_ACTION`（在等 ACK）。
3. 在失败读的 ACK 采样沿核对地址、SEL、读回数据和预期值。`817ccb0` 和已有监视器的 `a6fe4ac` 都在 `ST_ERROR` 才记录，地址和预期值已清零。确认 `sram_tester` 在读 ACK 时锁存后，才可直接查 `test_error_round`、`test_error_addr`、`test_error_read_data`、`test_error_expected_data`。
4. 四态仿真时，以上两版可能漏掉 X/Z。修订后的比较逻辑会将选中字节中的 X/Z 判为失配，忽略未选中字节。

## 怎么改的方向（不给代码）
- 在你自己的 tb 里把仿真时长加到足够跑完全部轮次（或等到 `test_done`/`test_error` 变化再结束），并在结束时打印这两个信号。
- 评测使用随机种子 `0x1` 和 `0x6`，而模板 tb 用 `dip_sw = 32'h2`（`:46`）；想和平台“内存总线分析”记录对照时，把种子改成评测值。
- 先等复位释放再按 `push_btn`（见 pll-lock-reset）。

## 相关
- 文档：[实验 3](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/lab3/lab3/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：wishbone-stuck-no-ack、pll-lock-reset、icarus-unpacked-array-param
