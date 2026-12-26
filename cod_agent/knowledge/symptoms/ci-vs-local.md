---
id: ci-vs-local
title: 本地能生成比特流，GitLab CI 却失败
labs: [ex0, lab2, lab3, lab4, lab5, lab6, ex2]
keywords: [CI, GitLab, pipeline, 比特流, bitstream, artifacts, runme.log, linter.log, 绝对路径, xpr, 同名模块, 未提交, 大小写]
verified: false
---

## 症状
- 本地 Vivado 能综合、实现并生成 `.bit`，推送后 CI 的 bitstream 任务失败；或任务成功但评测结果与本地不同。

## 原因
课程问答总结的常见原因：
- 工程里有同名 module（例如复制出的两个版本都在工程中）；
- `thinpad_top.xpr` 中出现了绝对路径；
- 自己修改了 CI 文件（`.gitlab-ci.yml`、`.ci-scripts/`）或改坏了 xpr；
- 有文件没有加入 git 或没有推送。

另外值得检查：CI 在 Linux 上运行 Vivado 2024.2，文件名大小写必须与工程和 `include` 中的写法完全一致；`ip` 目录的 `.gitignore` 只保留 `.xci`/`.xml`，IP 的其余产物由 CI 重新生成（相关报错见 dcp-missing）。

## 如何确认
1. 在 Pipelines 打开失败的 bitstream 作业，确认提交号和失败步骤。先看控制台第一条 ERROR 及其前后几行。末尾的 `No files to upload` 只说明没找到匹配产物。
2. 有 artifacts 时，按实际目录查看 `runs/synth_1/runme.log`、`runs/impl_1/runme.log` 和 `linter.log`。后者记录 Verilator 的检查结果。旧模板 `817ccb0` 只打印 Verilator 非零退出码，修订版会把失败传给 CI。以该提交的 `.ci-scripts/run-linter.py` 为准。
3. 模板检查 `.bit` 存在后才把 `thinpad_top.runs` 改名为 `runs`。更早失败时即使配置了 `when: always` 也可能没有运行日志或归档。可将控制台首错交给 explain_log，或在本地用同一提交复现，查 `thinpad_top.runs/` 下对应步骤的 `runme.log`。
4. 用只读的 git 命令核对仓库内容：
```shell
git status
git ls-files
git log -1 --stat
```
5. 在 `thinpad_top.xpr` 中搜索盘符或用户目录形式的路径。

## 怎么改的方向（不给代码）
- 删除工程中重复的模块文件；让 xpr 只包含相对路径（必要时把 xpr 恢复为模板版本后重新添加文件）。
- 不要修改 CI 相关文件；确认新文件已 `git add`、提交并推送。
- 用课程要求的 Vivado 2024.2 打开和保存工程。

## 相关
- 文档：[2025 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2025/)、[2022 问答](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/faq2022/)、[提交与评测](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/thinpad/submission/)、[错误速查检查单](https://lab.cs.tsinghua.edu.cn/cod-lab-docs/labs/ex3/qrc/)
- 卡片：dcp-missing、vivado-path-issues、nstd-1-io-standard
