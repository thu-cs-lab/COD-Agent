"""Course lab catalogue and the per-project selection the tutor uses as context."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cod_agent.paths import STATE_FILE
from cod_agent.usage_log import ensure_product_dir

DOCS_BASE_URL = "https://lab.cs.tsinghua.edu.cn/cod-lab-docs/"


@dataclass(frozen=True)
class Lab:
    id: str
    title: str
    summary: str
    docs: str

    @property
    def url(self) -> str:
        return DOCS_BASE_URL + self.docs


LABS: tuple[Lab, ...] = (
    Lab("ex0", "选做实验 0：计数器", "熟悉 Vivado、仿真与上板流程", "labs/ex0/lab0/"),
    Lab("lab1", "实验 1：汇编语言与监控程序", "RISC-V 汇编、在 QEMU 上运行监控程序与终端", "labs/lab1/lab1/"),
    Lab("lab2", "实验 2：ALU 与寄存器堆", "组合/时序逻辑、ALU、寄存器堆与控制状态机", "labs/lab2/lab2/"),
    Lab("lab3", "实验 3：SRAM 控制器", "Wishbone 从设备与 SRAM 读写时序", "labs/lab3/lab3/"),
    Lab("lab4", "实验 4：内存串口", "Wishbone 主设备：串口收数据并写入 SRAM", "labs/lab4/lab4/"),
    Lab("lab5", "实验 5：处理器", "RISC-V 处理器（多周期或流水线）运行给定程序", "labs/lab5/lab5/"),
    Lab("lab6", "大实验：五级流水线处理器", "五级流水线、冲突处理、运行监控程序、扩展指令", "labs/lab6/lab6/"),
    Lab("ex2", "大实验进阶：中断异常与页表", "CSR、异常与中断、Sv32 分页及选做挑战", "labs/ex2/overview/"),
)

LAB_IDS = tuple(lab.id for lab in LABS)


def lab(lab_id: str | None) -> Lab | None:
    return next((item for item in LABS if item.id == lab_id), None)


class ProjectState:
    """Small Host-owned JSON state in ``.cod-agent/state.json`` (never model-writable)."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)
        self.path = self.workspace / STATE_FILE

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        # /lab works before the folder is trusted: the folder still gets its .gitignore,
        # and a linked .cod-agent is refused instead of written through.  os.replace
        # swaps a link at state.json for the file; it never writes through it.
        ensure_product_dir(self.workspace)
        fd, tmp = tempfile.mkstemp(prefix=".state-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @property
    def lab(self) -> str | None:
        value = self.load().get("lab")
        return value if value in LAB_IDS else None

    def set_lab(self, lab_id: str | None) -> None:
        if lab_id is not None and lab_id not in LAB_IDS:
            raise ValueError(f"unknown lab: {lab_id}")
        data = self.load()
        if lab_id is None:
            data.pop("lab", None)
        else:
            data["lab"] = lab_id
        self.save(data)

