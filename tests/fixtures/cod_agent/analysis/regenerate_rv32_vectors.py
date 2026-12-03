"""Regenerate ``rv32_gnu_vectors.json`` from ``rv32_gnu_vectors.S`` with GNU binutils.

Not a test.  Run it by hand when the vector source changes:

    python tests/fixtures/cod_agent/analysis/regenerate_rv32_vectors.py [--prefix riscv64-elf-]

It assembles the vectors for RV32IM + Zicsr/Zifencei + Zba/Zbb/Zbc/Zbs/Zbkb/Zbkx,
links them at 0x80000000, and freezes both the ``-M no-aliases`` and the default
(alias) disassembly so the decoder tests stay deterministic and toolchain-free.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "rv32_gnu_vectors.S"
OUTPUT = HERE / "rv32_gnu_vectors.json"
MARCH = "rv32im_zicsr_zifencei_zba_zbb_zbc_zbs_zbkb_zbkx_f"
BASE = 0x80000000
_LINE = re.compile(r"^\s*([0-9a-f]+):\s+([0-9a-f]{8})\s+(\S+)(?:\s+(.*))?$")


def _normalize(operands: str | None) -> str:
    text = (operands or "").strip()
    text = re.sub(r"\s+#.*$", "", text)
    text = re.sub(r"\b([0-9a-f]{8}) <[^>]*>", r"0x\1", text)
    return text


def _disassemble(prefix: str, elf: Path, aliases: bool) -> dict[int, tuple[str, str]]:
    args = [f"{prefix}objdump", "-d", str(elf)]
    if not aliases:
        args.insert(2, "-Mno-aliases")
    output = subprocess.run(args, check=True, capture_output=True, text=True).stdout
    rows: dict[int, tuple[str, str]] = {}
    for line in output.splitlines():
        match = _LINE.match(line)
        if match:
            address = int(match.group(1), 16)
            text = match.group(3) + ((" " + _normalize(match.group(4))) if _normalize(match.group(4)) else "")
            rows[address] = (match.group(2), text)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", default="riscv64-elf-")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        obj = Path(tmp) / "vectors.o"
        elf = Path(tmp) / "vectors.elf"
        subprocess.run([f"{args.prefix}as", f"-march={MARCH}", "-mabi=ilp32", "-o", str(obj), str(SOURCE)], check=True)
        subprocess.run([f"{args.prefix}ld", "-m", "elf32lriscv", f"-Ttext=0x{BASE:x}", "-e", "_start", "-o", str(elf),
                        str(obj)], check=True)
        canonical = _disassemble(args.prefix, elf, aliases=False)
        aliased = _disassemble(args.prefix, elf, aliases=True)
        version = subprocess.run([f"{args.prefix}as", "--version"], check=True, capture_output=True,
                                 text=True).stdout.splitlines()[0]
    vectors = []
    for address in sorted(canonical):
        word, text = canonical[address]
        vectors.append({"pc": f"0x{address:08x}", "word": f"0x{word}", "objdump": text,
                        "objdump_alias": aliased[address][1]})
    OUTPUT.write_text(json.dumps({"toolchain": version, "march": MARCH, "vectors": vectors}, indent=1) + "\n",
                      encoding="utf-8")
    print(f"wrote {len(vectors)} vectors to {OUTPUT.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
