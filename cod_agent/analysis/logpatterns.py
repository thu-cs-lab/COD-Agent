"""Curated log signatures for the COD-Agent tutor.

Pure Python, no runtime access.  :data:`PATTERNS` is an ordered database of
messages that Computer Organization students meet in Vivado (synthesis,
implementation, DRC, timing, runs), XSim (xvlog/xelab/xsim), Verilator, Icarus
Verilog, the RISC-V GNU toolchain and make, QEMU, the course ``term`` tool and
GitLab CI.  Each entry carries a regular expression, the tool, a default
severity, an original Simplified Chinese title, explanation and next steps, and
the ids of related troubleshooting cards (``cod_agent/knowledge/symptoms``).
The explanations were written for this course; real logs were only used to
learn the message formats.

:func:`explain` scans text line by line (ANSI colours, GitLab section markers,
runner timestamps and carriage-return overwrites are removed), assigns each
line to the first matching signature, groups and counts the matches, and
reports the first error line.  :func:`decode_log_bytes` turns the bytes of a
log file (UTF-8, UTF-16 from PowerShell redirection, or GBK from a Chinese
Windows console) into text.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = [
    "CARD_IDS",
    "PATTERNS",
    "SEVERITIES",
    "TRIGGER_WORDS",
    "LogPattern",
    "decode_log_bytes",
    "explain",
    "get_pattern",
]

Severity = Literal["fatal", "error", "critical_warning", "warning", "info"]
SEVERITIES: tuple[str, ...] = ("fatal", "error", "critical_warning", "warning", "info")
_RANK = {name: index for index, name in enumerate(SEVERITIES)}

CARD_IDS: frozenset[str] = frozenset({
    "latch-inferred", "multi-driven", "wishbone-stuck-no-ack", "pll-lock-reset", "icarus-unpacked-array-param",
    "gcc-zicsr-misa-spec", "ci-vs-local", "dcp-missing", "nstd-1-io-standard", "combinational-loop-iteration-limit",
    "term-port-in-use", "supervisor-version-mismatch", "timing-not-met", "x-propagation", "vivado-path-issues",
    "xsim-antivirus",
    # cards added to the knowledge base later
    "base-ram-init-file", "riscv-toolchain-prefix", "sram-tristate-xz",
})
"""Troubleshooting card ids (``cod_agent/knowledge/symptoms/<id>.md``) that patterns may reference."""

MAX_LINE_CHARS = 2000
"""Characters of one cleaned line that are matched; longer lines are cut."""
SHOWN_LINE_CHARS = 240
"""Characters of a matched line that are returned."""
MAX_SUBJECTS = 8
MAX_LOCATIONS = 5
MAX_EXAMPLES = 2

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-Za-z]")
_SECTION_RE = re.compile(r"section_(?:start|end):\d+:[\w.-]+(?:\[[^\]]*\])?")
_RUNNER_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z [0-9a-f]{2}[OE]\+?\s?")
_HOME_RE = re.compile(r"(?i)(?:\b[a-z]:[\\/]+users[\\/]+|/users/|/home/)[^\\/\s'\"\]]+")
_FILE_SUBJECT_RE = re.compile(r"[\\/][^\\/]*\.\w{1,6}$")
_PREFIX_SEVERITY: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^CRITICAL WARNING\b"), "critical_warning"),
    (re.compile(r"^(?:FATAL_ERROR|FATAL|Fatal|fatal)\b"), "fatal"),
    (re.compile(r"^(?:ERROR|Error|error)\b"), "error"),
    (re.compile(r"^(?:WARNING|Warning|warning)\b"), "warning"),
    (re.compile(r"^INFO\b"), "info"),
    (re.compile(r"^%Error"), "error"),
    (re.compile(r"^%Warning"), "warning"),
    (re.compile(r":\d+(?::\d+)?:\s*(?:fatal error|[Ee]rror)\s*:"), "error"),
    (re.compile(r":\d+(?::\d+)?:\s*[Ww]arning\s*:"), "warning"),
    (re.compile(r"^[\w.+-]+:\s*(?:fatal error|error)\s*:"), "error"),
    (re.compile(r"^[\w.+-]+:\s*warning\s*:"), "warning"),
)
_ERRORISH_RE = re.compile(r"(?i)(?:^|[\s\[(:%*])(?:fatal[ _]error|error|fatal|fail(?:ed|ure)?)\b")
_NOT_ERROR_RE = re.compile(
    r"(?i)\b0 (?:errors?|failed|failures?)\b|\bno (?:errors?|failures?)\b|\b(?:errors?|failed|failures?)\s*[:=]\s*0\b"
    r"|\b0 error\(s\)|error\(s\)\s*[:=]?\s*0\b|-werror"
)
_LOCATION_RES = (
    re.compile(r"\[(?P<file>[^\[\]]+?\.(?:s?v|vh|svh|vhdl?|xdc|tcl)):(?P<line>\d+)\]\s*$", re.IGNORECASE),
    re.compile(r"^%\w+(?:-\w+)?: (?P<file>(?:[A-Za-z]:)?[^:\s]+):(?P<line>\d+):"),
    re.compile(r"\"(?P<file>[^\"]+\.(?:s?v|vh|svh))\" Line (?P<line>\d+)", re.IGNORECASE),
    re.compile(r"^(?:(?:ERROR|WARNING): )?(?P<file>(?:[A-Za-z]:)?[^:\s]+\.\w+):(?P<line>\d+):"),
)
_SOURCE_TOOLS = {
    "c": "gcc", "h": "gcc", "s": "gcc", "cpp": "gcc", "cc": "gcc", "ld": "gcc", "lds": "gcc",
    "v": "icarus", "sv": "icarus", "vh": "icarus", "svh": "icarus",
}
_COMMAND_TOOLS = (
    ("riscv", "gcc"), ("cc1", "gcc"), ("gcc", "gcc"), ("as", "gcc"), ("ld", "gcc"), ("objcopy", "gcc"),
    ("objdump", "gcc"), ("qemu", "qemu"), ("iverilog", "icarus"), ("vvp", "icarus"), ("verilator", "verilator"),
    ("vivado", "vivado"), ("xvlog", "xsim"), ("xelab", "xsim"), ("xsim", "xsim"), ("python", "python"),
    ("pip", "python"), ("py", "python"), ("make", "make"), ("mingw32-make", "make"), ("git", "git"),
)
_BANNERS = (
    ("vivado", re.compile(r"\b(?:Vivado|xvlog|xelab|xsim) v(\d{4}\.\d)")),
    ("verilator", re.compile(r"\bVerilator (\d+\.\d+)")),
    ("icarus", re.compile(r"Icarus Verilog version (\d+\.\d+)")),
    ("gcc", re.compile(r"riscv\S*-gcc(?:\.exe)? \([^)]*\) (\d+\.\d+(?:\.\d+)?)")),
    ("qemu", re.compile(r"QEMU emulator version (\d+\.\d+(?:\.\d+)?)")),
    ("gitlab-runner", re.compile(r"Running with gitlab-runner (\d+\.\d+(?:\.\d+)?)")),
)
_BANNER_KEYS = ("Vivado v", "xvlog v", "xelab v", "xsim v", "Verilator ", "Icarus", "gcc", "QEMU", "gitlab-runner")


@dataclass(frozen=True)
class LogPattern:
    """One curated signature.

    ``needles`` are lower-case substrings; a line is matched against ``regex``
    only if it contains one of them.  The subject (a named group ``subject*``
    of ``regex``, else the first non-empty group of ``subject_regex``) names
    the signal, port, module, file or message id the line is about.
    """

    id: str
    tool: str
    severity: Severity
    regex: re.Pattern[str]
    needles: tuple[str, ...]
    title_zh: str
    explain_zh: str
    next_steps_zh: tuple[str, ...]
    related_cards: tuple[str, ...] = ()
    subject_regex: re.Pattern[str] | None = None
    group_by_subject: bool = False
    normalize_digits: bool = False
    exclusive: bool = True

    def subject(self, match: re.Match[str], line: str) -> str | None:
        values = [value for name, value in match.groupdict().items() if name.startswith("subject") and value]
        if not values and self.subject_regex is not None:
            found = self.subject_regex.search(line)
            if found:
                values = [value for value in found.groups() if value]
        for value in values:
            cleaned = _clean_subject(value)
            if cleaned:
                return cleaned
        return None

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "tool": self.tool,
            "severity": self.severity,
            "title_zh": self.title_zh,
            "explain_zh": self.explain_zh,
            "next_steps_zh": list(self.next_steps_zh),
            "related_cards": list(self.related_cards),
        }


def _p(
    id: str,
    tool: str,
    severity: Severity,
    regex: str,
    needles: Iterable[str],
    title: str,
    explain: str,
    steps: Iterable[str],
    cards: Iterable[str] = (),
    *,
    subject: str | None = None,
    group_by_subject: bool = False,
    normalize_digits: bool = False,
    exclusive: bool = True,
) -> LogPattern:
    return LogPattern(
        id=id,
        tool=tool,
        severity=severity,
        regex=re.compile(regex, re.IGNORECASE),
        needles=tuple(needle.lower() for needle in needles),
        title_zh=title,
        explain_zh=explain,
        next_steps_zh=tuple(steps),
        related_cards=tuple(cards),
        subject_regex=re.compile(subject, re.IGNORECASE) if subject else None,
        group_by_subject=group_by_subject,
        normalize_digits=normalize_digits,
        exclusive=exclusive,
    )


_STEP_JUMP = "在 Vivado 的 Messages 窗口里双击这条消息，可以直接跳到对应的源代码行。"
_STEP_SHORT_PATH = (
    "把工程和 Vivado 都放在只含英文字母、数字和下划线的短路径下（例如 D:\\cod\\lab4），"
    "不要放在含中文、空格或 & 等特殊字符的目录里，也不要放在同步盘中。"
)
_STEP_ANTIVIRUS = "把 Vivado 安装目录和工程目录加入杀毒软件（包括 Windows 安全中心）的排除列表，然后重新运行。"
_STEP_FIRST_ERROR = "从日志开头往下找第一条 ERROR 并先处理它，后面的错误往往是它引起的连锁反应。"
_STEP_CHECK_TOP = "在 Sources 窗口确认加粗显示的顶层是本实验要求的顶层模块；若不是，先排除顶层文件的语法错误，再右键 Set as Top。"
_STEP_NO_LOOP = "需要“记住”的值放到时序逻辑里，在时钟沿更新，用寄存器切断环路。"
_PROBLEM_PORTS = r"Problem ports:\s*(.+?)\.?\s*$"
_B092_ONLY = (
    "pcnt|sbset|sbclr|sbinv|sbext|slo|sro|grev|gorc|shfl|unshfl|bdep|bext|bfp|cmix|cmov|fsl|fsr|fsri|crc32c?\\.[bhw]"
    "|packu|sbseti|sbclri|sbinvi|sbexti|sloi|sroi|grevi|gorci|shfli|unshfli|bmatflip|bmator|bmatxor"
)

PATTERNS: tuple[LogPattern, ...] = (
    # ------------------------------------------------------------ Vivado: logic structure
    _p(
        "vivado-latch-inferred", "vivado", "warning",
        r"\[Synth 8-327\]|inferring latch",
        ("synth 8-327]", "inferring latch"),
        "综合推断出了锁存器（latch）",
        "组合逻辑的 always 块里，这个变量在某些条件下没有被赋值，综合器只能生成锁存器来“保持旧值”。"
        "锁存器对电平敏感，时序分析难以覆盖它，常见的现象是仿真正确、上板却时好时坏，课程建议完全不要使用。",
        (
            _STEP_JUMP,
            "检查这个变量所在的组合 always 块：if 是否缺少 else，case 是否缺少 default 或漏了取值，"
            "各个分支是否都给它赋了值；最稳妥的做法是在块的开头先给所有输出赋默认值。",
            "如果它本来就需要保存状态，应把它放到时钟沿触发的 always 块中，用 <= 赋值。",
        ),
        ("latch-inferred",),
        subject=r"variable\s+'([^']+)'",
    ),
    _p(
        "vivado-always-comb-not-comb", "vivado", "warning",
        r"\[Synth 8-87\]|did not result in combinat(?:ion|or)ial logic",
        ("synth 8-87]", "did not result in combinat"),
        "always_comb 没有综合成纯组合逻辑",
        "写在 always_comb 里的某个信号并不是在所有情况下都被赋值，综合结果中出现了锁存器。"
        "always_comb 声明的是“纯组合逻辑”的意图，所以 Vivado 专门提醒这里与意图不符，原因和 [Synth 8-327] 相同。",
        (
            _STEP_JUMP,
            "给 always_comb 中的每个输出在块开头赋默认值，或者补全 if / case 的所有分支。",
        ),
        ("latch-inferred",),
        subject=r"always_comb\s+on\s+'([^']+)'",
    ),
    _p(
        "vivado-multi-driven", "vivado", "critical_warning",
        r"\[Synth 8-(?:6859|6858|3352)\]|multi-driven net",
        ("multi-driven", "synth 8-6859]", "synth 8-6858]", "synth 8-3352]"),
        "同一个信号有多个驱动源（multi-driven）",
        "同一个信号在不止一个地方被赋值：例如两个 always 块都给它赋值，assign 和 always 同时驱动它，"
        "或者它已经接在子模块的输出端口上、又在外面被赋值。硬件无法决定听谁的，综合器只会保留其中一个驱动，"
        "结果往往和仿真不一致。",
        (
            "按消息里的信号名搜索它所有被赋值的位置：assign 语句、各个 always 块，以及连接子模块输出端口的地方。",
            "把这个信号的全部赋值合并到同一个 always 块（或同一条 assign）中，用条件判断决定写入哪个值；"
            "复位和正常更新分写在两个 always 块里是常见原因。",
            "实验 5、6 中，如果没有删除模板里的串口演示模块 async_transmitter，它会和你的串口控制器同时驱动 txd；"
            "模板中被常量赋值的 SRAM 控制信号，接入自己的控制器后也要去掉原来的赋值。",
        ),
        ("multi-driven",),
        subject=r"multi-driven net\s+(?:on pin \S+ with 1st driver pin\s+)?'?([^'\s]+)'?",
    ),
    _p(
        "vivado-drc-multiple-drivers", "vivado", "error",
        r"\[DRC MDRV-1\]|Multiple Driv(?:er|en) Nets?",
        ("mdrv-1]", "multiple driv"),
        "DRC：网络有多个驱动（MDRV-1）",
        "实现阶段的设计规则检查发现某个网络同时被多个单元驱动，这个错误会阻止生成比特流。"
        "它的根源和综合阶段的 multi-driven 警告相同，只是到了这一步才变成错误。",
        (
            "在综合日志中搜索 multi-driven（例如 [Synth 8-6859]），找到对应的源代码位置。",
            "保证每个信号只在一个 always 块或一条 assign 语句中被赋值。",
        ),
        ("multi-driven",),
        subject=r"Net\s+(\S+)\s+has multiple drivers",
    ),
    _p(
        "xsim-multiple-procedural-drivers", "xsim", "error",
        r"is driven by invalid combination of procedural drivers|should not be driven by any other process",
        ("procedural drivers", "driven by any other process"),
        "变量被多个过程块驱动",
        "SystemVerilog 规定，在 always_ff 或 always_comb 中赋值的变量不能再由其他过程块或 assign 驱动。"
        "仿真编译器发现同一个变量有多处在给它赋值，这和综合时的 multi-driven 是同一类问题。",
        (
            "把这个变量的所有赋值集中到一个 always_ff 或 always_comb 块中。",
            "检查是否还在 initial 块里给它赋了初值：可综合的寄存器应通过复位来初始化。",
        ),
        ("multi-driven",),
        subject=r"'([^']+)'",
    ),
    _p(
        "vivado-mixed-assignments", "vivado", "warning",
        r"\[Synth 8-6090\]|written by both blocking and non-?blocking assignments",
        ("synth 8-6090]", "blocking and non"),
        "同一个变量混用了阻塞赋值和非阻塞赋值",
        "同一个变量既用阻塞赋值 = 又用非阻塞赋值 <= 赋值，综合器无法确定它应该是组合逻辑还是寄存器，可能删除相关逻辑。"
        "这通常也意味着它在多个地方被赋值。",
        (
            _STEP_JUMP,
            "时钟沿触发的 always 块中统一使用 <=，组合逻辑中统一使用 =，并让每个变量只在一个 always 块中被赋值。",
        ),
        ("multi-driven",),
        subject=r"variable\s+'([^']+)'",
    ),
    _p(
        "vivado-timing-loop", "vivado", "critical_warning",
        r"\[Synth 8-295\]|found timing loop|\[DRC LUTLP-1\]|Combinatorial Loop",
        ("synth 8-295]", "found timing loop", "lutlp-1]", "combinatorial loop"),
        "存在组合逻辑环路",
        "某个信号经过一串组合逻辑后又回到了它自己的输入，中间没有寄存器隔断。这样的电路没有稳定值："
        "仿真会在同一时刻反复求值（XSim 报 Iteration limit），上板后可能振荡或输出随机值。",
        (
            "查看消息列出的单元或信号；也可以对综合后的设计运行 report_drc，查看 LUTLP-1 给出的环路。",
            "常见来源：主设备的 STB 组合地依赖 ACK，而从设备的 ACK 又组合地依赖 STB；状态机的次态与输出互相引用；"
            "前递和暂停信号互相依赖。",
            _STEP_NO_LOOP,
        ),
        ("combinational-loop-iteration-limit",),
    ),
    _p(
        "vivado-undriven-net", "vivado", "warning",
        r"does not have driver|tying undriven pin|\[Synth 8-3848\]|\[Synth 8-3295\]",
        ("does not have driver", "tying undriven pin", "synth 8-3848]", "synth 8-3295]"),
        "信号没有驱动源",
        "这个信号只被读取、从来没有被赋值，综合器把它当作常数 0 处理。"
        "仿真中同一个信号通常显示为 X 或 Z，所以仿真结果和上板行为可能对不上。",
        (
            "按信号名搜索，确认它确实被 assign 或在 always 块中赋值。",
            "检查子模块的输出端口是否真的连到了这个信号：端口名或信号名拼错时，连接会悬空。",
        ),
        ("x-propagation",),
        subject=r"(?:Net|pin)\s+'?([^'\s]+)'?\s+(?:in module|to constant)",
    ),
    _p(
        "vivado-port-width-mismatch", "vivado", "warning",
        r"\[Synth 8-689\]|differs from formal bit length|does not match port width",
        ("synth 8-689]", "differs from formal bit length", "does not match port width"),
        "端口连接的位宽不一致",
        "实例化子模块时，接到某个端口的信号与端口声明的位宽不同，Verilog 会悄悄截断高位或补零。"
        "常见后果是地址、数据的高位丢失，或者只有最低位能正常工作。",
        (
            "跳到实例化语句，核对两边的位宽声明。",
            "检查是否漏写了 [31:0] 这样的范围：没有声明位宽的 wire 只有 1 位。",
        ),
        subject=r"port(?: connection)? '([^']+)'",
    ),
    _p(
        "vivado-implicit-net", "vivado", "warning",
        r"assumed default net type|is already implicitly declared",
        ("assumed default net type", "implicitly declared"),
        "使用了未声明的信号（被隐式声明为 1 位 wire）",
        "Verilog 遇到没有声明过的名字时，会自动把它当作 1 位 wire。于是多位信号被截成 1 位，"
        "或者拼错的信号名变成了一根悬空的新线，编译却不报错。",
        (
            "检查名字的拼写和大小写；多位信号要显式声明位宽。",
            "可以在源文件开头加上 `default_nettype none，让未声明的名字直接报错"
            "（它会影响之后编译的文件，可在文件末尾恢复为 wire）。",
        ),
        ("x-propagation",),
        subject=r"(?:undeclared symbol|\[Synth 8-992\])\s+'?(\w+)'?",
    ),
    _p(
        "vivado-index-out-of-range", "vivado", "warning",
        # Not Python's "IndexError: list index out of range": that line belongs to python-exception.
        r"\[Synth 8-524\]|out of range of prefix"
        r"|^(?!(?-i:(?:[\w.]+\.)?[A-Z]\w*(?:Error|Exception)):).*?\bindex\b[^\n]{0,60}?\bout of (?:range|bounds?)\b"
        r"|^%Warning-SELRANGE\b",
        ("synth 8-524]", "out of range", "out of bound", "-selrange"),
        "数组下标或位选择越界",
        "代码访问数组或向量时使用的下标超出了声明的范围。综合时越界的部分会被截断或忽略；"
        "仿真中越界读取得到 X、越界写入则被丢弃，表现为“写进去的数据读不出来”。",
        (
            "核对声明的范围（如 [31:0]、[0:31]）和实际使用的下标、位选择。",
            "用地址直接索引存储器数组时，只取需要的地址位（例如字地址），不要用整个 32 位地址作下标。",
        ),
        ("x-propagation",),
        subject=r"(?:prefix|for|into)\s+'([^']+)'",
    ),
    _p(
        "vivado-logic-removed", "vivado", "info",
        r"is unused and will be removed|\[Synth 8-3332\]|\[Synth 8-6014\]|Unused sequential element",
        ("unused and will be removed", "synth 8-3332]", "synth 8-6014]", "unused sequential element"),
        "有寄存器因为没有被用到而被综合删除",
        "综合器发现这些寄存器的输出最终不影响任何顶层输出，于是把它们删掉。少量出现通常无害；"
        "如果数量很多，或者被删的是 PC、寄存器堆这类核心寄存器，说明设计的结果没有接到顶层输出上，"
        "整个模块可能都被优化掉了。",
        (
            "看被删除的寄存器属于哪些模块，确认它们的输出最终连到了 LED、串口、SRAM 等顶层端口。",
            "打开综合后的资源利用率报告（Report Utilization）：LUT 和寄存器数量异常少，说明大部分逻辑被删除了。",
        ),
        subject=r"(?:Sequential element|Unused sequential element)\s+\(?([^)\s]+)\)?",
    ),
    _p(
        "vivado-port-no-load", "vivado", "warning",
        r"\[Synth 8-7129\]|\[Synth 8-3331\]|is either unconnected or has no load|has unconnected port",
        ("synth 8-7129]", "synth 8-3331]", "unconnected or has no load", "has unconnected port"),
        "模块的端口没有被使用",
        "模块的这个输入端口在设计中没有被使用，或者用到它的逻辑都被优化掉了。"
        "课程模板顶层有很多本实验用不到的端口（例如 clk_11M0592、Flash、视频接口），它们出现在这里是正常的。"
        "如果列出的是你本应用到的端口，说明相关逻辑没有接好或被综合删除了。",
        (
            "只关注你本应使用的端口：顺着它检查用到它的逻辑是否真的影响到了顶层输出。",
            "同时查看 [Synth 8-3332] 一类“被删除”的提示，判断是否有整块逻辑被优化掉。",
        ),
        subject=r"Port\s+(\S+)\s+in module|unconnected port\s+(\S+)",
    ),
    _p(
        "vivado-port-unconnected", "vivado", "warning",
        r"\[Synth 8-7071\]|\[Synth 8-7023\]|is unconnected for instance|connections declared, but only \d+ given"
        r"|is not connected on this instance",
        ("synth 8-7071]", "synth 8-7023]", "unconnected for instance", "connections declared",
         "not connected on this instance"),
        "实例化时有端口没有连接",
        "实例化子模块时，有端口没有连接。没有连接的输入在综合时被当作常数，在仿真中则是高阻 Z 或 X，"
        "常见于漏接时钟、复位、使能或者端口名写错。",
        (
            _STEP_JUMP,
            "补上缺少的端口连接并核对端口名拼写；确实不用的输出可以写成 .port() 表示有意悬空。",
        ),
        ("x-propagation",),
        subject=r"port\s+'([^']+)'|instance\s+'([^']+)'",
    ),
    # ------------------------------------------------------------ Vivado / XSim: compile errors
    _p(
        "vivado-not-declared", "vivado", "error",
        r"\bis not declared\b",
        ("is not declared",),
        "使用了未声明的标识符",
        "代码中用到的信号或参数名在当前模块里找不到声明。常见原因是拼写或大小写不一致（Verilog 区分大小写）、"
        "在声明之前就使用了它，或者想直接访问另一个模块内部的信号。",
        (
            "跳到出错行，检查名字的拼写和大小写。",
            "确认它在使用之前已经用 wire / reg / logic 声明；别的模块里的信号要通过端口传进来。",
        ),
        subject=r"'?([A-Za-z_][\w$]*)'?\s+is not declared",
    ),
    _p(
        "vivado-port-redeclared", "vivado", "error",
        r"redeclaration of ansi port|is already declared|\[Synth 8-2611\]",
        ("redeclaration of ansi port", "is already declared", "synth 8-2611]"),
        "同一个名字被重复声明",
        "同一个名字被声明了两次，例如在模块头中用 output reg 声明了端口后，又在模块体内再次声明它，"
        "或者两个信号起了相同的名字。在同一个模块中，每个名字只能声明一次。",
        (
            "删除重复的声明：使用 ANSI 风格的端口列表时，端口的类型和位宽只在模块头中写一次。",
            "两个不同的信号同名时，给其中一个改名。",
        ),
        subject=r"ansi port\s+'?(\w+)'?|'(\w+)' is already declared",
    ),
    _p(
        "vivado-missing-port", "vivado", "error",
        r"cannot find port|named port connection '[^']+' does not exist",
        ("cannot find port", "named port connection"),
        "实例化时连接了模块没有的端口",
        "实例化语句用 .端口名(信号) 连接了一个子模块中并不存在的端口。"
        "通常是端口名拼错、子模块的端口改过名，或者工程里还有另一个同名但版本不同的模块。",
        (
            "打开子模块的定义，逐个核对端口名，注意 _i / _o 后缀和大小写。",
            "确认工程中只有一个定义该模块的源文件处于启用状态。",
        ),
        subject=r"(?:port|connection) '([^']+)'",
    ),
    _p(
        "vivado-syntax-error", "vivado", "error",
        r"syntax error near",
        ("syntax error near",),
        "语法错误",
        "解析源文件时遇到了无法理解的写法。报错位置常常在真正出错处的后面：上一行漏了分号、begin/end 不配对，"
        "或者在 .v 文件里使用了 SystemVerilog 语法。",
        (
            "查看报错行和它上面一两行，检查分号、括号以及 begin/end、case/endcase、module/endmodule 是否配对。",
            "使用 logic、always_ff、enum 等 SystemVerilog 语法的文件，扩展名要用 .sv。",
        ),
        subject=r"syntax error near\s+(.+?)\s*(?:\[[^\]]*\])?\s*$",
    ),
    _p(
        "vivado-procedural-assign-to-wire", "vivado", "error",
        r"procedural assignment to a non-register|is not a valid left-hand side",
        ("procedural assignment to a non-register", "not a valid left-hand side"),
        "在 always 块里给 wire 赋值",
        "在 always 或 initial 块中被赋值的信号必须声明为 reg（或 SystemVerilog 的 logic），"
        "wire 只能由 assign 语句或端口连接来驱动。这是 Verilog 中 wire 和 reg 的语法区别，"
        "与它最终综合成组合逻辑还是寄存器无关。",
        (
            "把这个信号的声明改为 reg 或 logic。",
            "如果它只是简单的组合输出，也可以改写成 assign 语句。",
        ),
        subject=r"non-register\s+'?([\w.$\[\]]+)|'([^']+)' is not a valid left-hand side",
    ),
    _p(
        "vivado-assign-to-reg", "vivado", "error",
        r"concurrent assignment to a non-net",
        ("concurrent assignment to a non-net",),
        "用 assign 驱动了 reg 类型的信号",
        "assign 语句只能驱动 wire（net）类型的信号，这里的目标却被声明成了 reg。"
        "在 Verilog 中，reg 只能在 always 或 initial 块中被赋值。",
        ("把这个信号声明为 wire，或者在 SystemVerilog（.sv）文件中统一使用 logic。",),
        subject=r"non-net\s+'?([\w.$\[\]]+)'?",
    ),
    _p(
        "vivado-ambiguous-clock", "vivado", "error",
        r"\[Synth 8-91\]|ambiguous clock in event control",
        ("synth 8-91]", "ambiguous clock in event control"),
        "时钟和复位的敏感列表写法无法综合",
        "always @(posedge clk or posedge rst) 这类异步复位写法，要求块内第一层就用 if 判断复位信号。"
        "判断条件与敏感列表对不上（例如判断了别的信号，或者复位的极性写反）时，综合器分不清哪个才是时钟。",
        (
            "按标准结构书写：敏感列表里的复位信号，要在块内第一个 if 中以相同的极性判断，其余逻辑放在 else 分支里。",
            "也可以改为同步复位：敏感列表只写时钟沿，在块内判断复位。",
        ),
    ),
    _p(
        "vivado-loop-limit", "vivado", "error",
        r"\[Synth 8-403\]|loop limit \(\d+\) exceeded",
        ("synth 8-403]", "loop limit"),
        "for 循环展开次数超过了综合上限",
        "综合时 for 循环会被完全展开成硬件，这里的循环次数超过了上限。"
        "常见原因是循环变量没有正确递增，或者循环边界依赖运行时的信号值而不是常数。",
        (
            "确认循环的上下界都是常数或参数，并且循环变量每次迭代都会改变。",
            "需要随时间重复的操作，应改写成由时钟驱动的状态机或计数器，而不是 for 循环。",
        ),
    ),
    _p(
        "vivado-module-not-found", "vivado", "error",
        r"\[Synth 8-439\]|Module <[^>]+> not found|module '[^']+' not found",
        ("synth 8-439]", "> not found", "' not found"),
        "找不到被实例化的模块",
        "代码实例化了一个模块，但工程中没有它的定义：可能是源文件没有加入工程、模块名拼写不一致，"
        "或者 IP 核（例如 PLL）还没有生成输出文件。仿真时还要确认这个文件同时属于 Simulation Sources。",
        (
            "确认定义该模块的文件已加入工程且没有被禁用。",
            "核对实例化语句中的模块名拼写和大小写。",
            "如果是 IP 核，在 IP Sources 中对它执行 Generate Output Products。",
        ),
        subject=r"[Mm]odule [<']([^>']+)[>'] not found",
    ),
    _p(
        "vivado-ip-locked", "vivado", "critical_warning",
        r"IP '[^']+' is locked|\[IP_Flow 19-2162\]",
        ("is locked", "ip_flow 19-2162]"),
        "IP 核被锁定（由其他版本的 Vivado 生成）",
        "工程中的 IP 核是用另一个版本的 Vivado 生成的，当前版本不能直接使用，综合时会被跳过或报错。"
        "课程 CI 使用 Vivado 2024.2，本地版本不同时也会出现同样的差异。",
        (
            "菜单 Reports → Report IP Status，选中被锁定的 IP，点击 Upgrade Selected。",
            "尽量使用课程要求的 Vivado 版本打开和保存工程，避免本地升级过的 IP 与 CI 环境不一致。",
        ),
        ("ci-vs-local",),
        subject=r"IP '([^']+)' is locked",
    ),
    # ------------------------------------------------------------ Vivado: constraints, DRC, placement, timing
    _p(
        "vivado-nstd-1", "vivado", "error",
        r"\[DRC NSTD-1\]|Unspecified I/O Standard",
        ("nstd-1]", "unspecified i/o standard"),
        "有端口没有指定 IO 电平标准（NSTD-1）",
        "顶层模块的一些端口在约束文件（.xdc）中没有 IOSTANDARD，Vivado 因此拒绝生成比特流。"
        "各实验顶层的端口列表都与同一个约束文件对应，所以通常是顶层设错了（顶层文件有语法错误时，"
        "Vivado 会自动选别的模块作顶层），或者顶层端口被改名、增删。",
        (
            "看消息末尾 Problem ports 列出的端口名。",
            _STEP_CHECK_TOP,
            "不要随意增删或改名顶层端口；确认 .xdc 文件已加入工程并处于启用状态。",
        ),
        ("nstd-1-io-standard",),
        subject=_PROBLEM_PORTS,
    ),
    _p(
        "vivado-ucio-1", "vivado", "error",
        r"\[DRC UCIO-1\]|Unconstrained Logical Port",
        ("ucio-1]", "unconstrained logical port"),
        "有端口没有分配管脚（UCIO-1）",
        "顶层端口在约束文件中没有 PACKAGE_PIN（管脚位置）约束，Vivado 不知道它应该接到芯片的哪个引脚。"
        "原因通常和 NSTD-1 相同：顶层端口与约束文件对不上，或者约束没有生效。",
        (
            "看消息末尾 Problem ports 列出的端口，在约束文件中搜索这些名字。",
            "确认设为顶层的是本实验的顶层模块，并且没有改动它的端口列表。",
        ),
        ("nstd-1-io-standard",),
        subject=_PROBLEM_PORTS,
    ),
    _p(
        "vivado-xdc-port-missing", "vivado", "critical_warning",
        r"No ports matched|'set_property' expects at least one object",
        ("no ports matched", "expects at least one object"),
        "约束文件引用了不存在的端口",
        "约束文件（.xdc）中 get_ports 找不到对应的顶层端口，这条约束被忽略了。"
        "通常是顶层端口被改名或删除，或者设为顶层的模块不对；被忽略的约束往往接着引发 NSTD-1、UCIO-1 错误。",
        (
            "双击消息跳到 .xdc 中对应的行，核对端口名与顶层模块的端口是否一致。",
            "在 Sources 窗口确认顶层模块（加粗显示）是课程要求的顶层。",
        ),
        ("nstd-1-io-standard",),
        subject=r"No ports matched '([^']+)'",
    ),
    _p(
        "vivado-drc-blocked", "vivado", "error",
        r"\[Vivado 12-1345\]|Bitgen not run|\[Vivado_Tcl 4-23\]|Placer not run",
        ("vivado 12-1345]", "bitgen not run", "vivado_tcl 4-23]", "placer not run"),
        "设计规则检查有错误，后续步骤没有运行",
        "这条消息只是总结：前面的设计规则检查（DRC）发现了错误，所以布局或生成比特流的步骤没有运行。"
        "需要往前找具体是哪一项检查失败。",
        ("在日志中搜索“[DRC”，逐条处理具体的 DRC 错误（最常见的是 NSTD-1 和 UCIO-1）。",),
        ("nstd-1-io-standard",),
    ),
    _p(
        "vivado-io-overutilized", "vivado", "error",
        r"\[Place 30-415\]|IO Placement failed due to overutilization|\[Place 30-58\]|IO placement is infeasible",
        ("place 30-415]", "overutilization", "place 30-58]", "io placement is infeasible"),
        "顶层端口无法全部放到芯片管脚上",
        "设计顶层的端口数量超过了芯片的可用管脚，或者有端口无法放置。"
        "在本课程中这几乎总是因为顶层设错了，或者顶层端口被大量增删、改动了位宽。",
        (_STEP_CHECK_TOP, "对照课程模板检查顶层端口列表，不要增删端口或改变位宽。"),
        ("nstd-1-io-standard",),
    ),
    _p(
        "vivado-design-empty", "vivado", "error",
        r"\[Place 30-494\]|The design is empty",
        ("place 30-494]", "the design is empty"),
        "设计是空的（逻辑全部被优化掉）",
        "实现阶段发现设计中没有任何逻辑。通常是因为顶层的输出没有被任何逻辑驱动，综合器把所有“没有用处”的逻辑都删掉了，"
        "也可能是顶层设成了一个空模块。",
        (
            _STEP_CHECK_TOP,
            "查看综合日志中 [Synth 8-3332] 一类“被删除”的提示，确认你的逻辑最终驱动了 LED、串口、SRAM 等顶层输出。",
        ),
    ),
    _p(
        "vivado-lut-missing-input", "vivado", "error",
        r"\[Opt 31-67\]|is missing a connection on input pin",
        ("opt 31-67]", "missing a connection on input pin"),
        "逻辑单元的输入引脚悬空",
        "优化阶段发现某个逻辑单元的输入引脚没有连接，而它的逻辑功能需要这个输入。"
        "常见原因是子模块的输入端口没有接、信号没有驱动，或者黑盒（例如没有生成的 IP）留下了悬空的连接。",
        (
            "查看综合日志中关于未连接端口、无驱动信号的警告（例如 [Synth 8-3848]、[Synth 8-7071]），逐一补上连接。",
            "确认工程中的 IP 核都已生成输出文件。",
        ),
        ("x-propagation",),
    ),
    _p(
        "vivado-timing-not-met", "vivado", "critical_warning",
        r"\[Timing 38-282\]|\[Route 35-39\]|Timing constraints are not met|failed to meet the timing|"
        r"did not meet timing",
        ("timing 38-282]", "route 35-39]", "timing constraints are not met", "failed to meet the timing",
         "did not meet timing"),
        "时序不满足（timing not met）",
        "布线后的时序分析显示，有的路径无法在一个时钟周期内完成（WNS 为负）。"
        "比特流仍然会生成，但上板后电路可能偶尔算错，而且现象和数据、温度有关，很难复现。",
        (
            "打开实现结果的 Report Timing Summary，查看 WNS 以及最差路径的起点和终点。",
            "缩短最差路径上的组合逻辑（例如把一个周期内串联的译码、前递、ALU、分支判断拆开），或者降低时钟频率；"
            "提高主频时还要考虑 SRAM 的读写时序。",
            "整个设计只用一个时钟，不要尝试用多个时钟驱动设计。",
        ),
        ("timing-not-met",),
    ),
    _p(
        "vivado-gated-clock", "vivado", "warning",
        r"\[DRC PDRC-153\]|Gated clock check|is a gated clock net",
        ("pdrc-153]", "gated clock"),
        "用组合逻辑产生了时钟（门控时钟）",
        "有寄存器的时钟来自组合逻辑的输出，例如用计数器的某一位或按键信号当时钟。"
        "这样的时钟有毛刺和偏斜，时序分析也不可靠，上板后容易出现随机错误。",
        (
            "整个设计尽量只用一个时钟，用“使能”代替分频时钟：寄存器仍由主时钟驱动，只在使能有效的周期更新。",
            "确实需要其他频率时，用 PLL（Clocking Wizard）生成时钟。",
        ),
        subject=r"Net\s+(\S+)\s+is a gated clock",
    ),
    _p(
        "vivado-clock-dedicated-route", "vivado", "error",
        r"\[Place 30-574\]|Poor placement for routing between an IO pin and BUFG",
        ("place 30-574]", "poor placement for routing between an io pin and bufg"),
        "时钟从非时钟专用管脚输入",
        "有一个时钟（或被当作时钟使用的信号，例如按键）从普通 IO 管脚进入，到全局时钟缓冲器没有专用布线，"
        "布局器默认把它当作错误。把 push_btn 这类按键直接当时钟使用时就会遇到。",
        (
            "先确认是否真的需要把这个信号当时钟：按键通常应先同步到系统时钟，再检测它的上升沿。",
            "课程模板的约束文件已经为 push_btn、reset_btn 设置了 CLOCK_DEDICATED_ROUTE FALSE；"
            "其他信号出现这个错误时，通常说明不应该把它当时钟。",
        ),
    ),
    _p(
        "vivado-inout-buffer", "vivado", "warning",
        r"IO port buffering is incomplete|\[DRC RPBF-3\]",
        ("io port buffering is incomplete", "rpbf-3]"),
        "双向端口（inout）的三态缓冲不完整",
        "inout 端口（例如 SRAM 的数据线）在设计中只被当作输入或只被当作输出使用，Vivado 推断不出完整的三态缓冲。"
        "读写 SRAM 时会出现数据线冲突或读到错误数据，仿真中常表现为 X 或 Z。",
        (
            "inout 端口应当在写的时候输出数据、在其他时候释放为高阻（z），读取时直接使用端口上的值。",
            "对照 SRAM 的时序要求检查片选、读使能、写使能和数据线方向切换的先后关系，"
            "以及是否还有其他模块（如 CPLD 串口）在驱动同一组数据线。",
        ),
        ("sram-tristate-xz",),
        subject=r"Device port\s+(\S+)",
    ),
    # ------------------------------------------------------------ Vivado: runs, files, environment
    _p(
        "vivado-dcp-missing", "vivado", "error",
        r"\[Runs 36-527\]|DCP does not exist",
        ("runs 36-527]", "dcp does not exist"),
        "找不到 IP 核或运行结果的检查点（.dcp）",
        "Vivado 要读取某个 IP 核或某次运行生成的检查点文件（.dcp），但它并不存在。在本课程里最常见的原因是："
        "工程中存在某个 IP 核（例如 pll_example），而当前设置的顶层没有用到它——要么顶层设错了，"
        "要么这个 IP 以前用过、现在不再使用却仍留在工程里。",
        (
            "在 Sources 窗口确认加粗显示的顶层是本实验要求的顶层模块；不是的话右键 Set as Top，并提交更新后的 .xpr。",
            "在 IP Sources 中检查每个 IP 是否在当前顶层下被实例化，删除不再使用的 IP（不要只删除设计中的实例化语句）。",
            "ip 目录只需要提交 .xci / .xml，其余生成文件由 CI 重新生成。",
        ),
        ("dcp-missing", "ci-vs-local"),
        subject=r"DCP does not exist:\s*(\S+)",
    ),
    _p(
        "vivado-file-missing", "vivado", "error",
        r"(?:File or Directory|File|Directory) '[^']+' does not exist|Can't open project file|"
        r"Could not find (?:the )?file",
        ("does not exist", "can't open project file", "could not find"),
        "文件或工程不存在、打不开",
        "Vivado 要读取的文件找不到或打不开。常见原因是工程从别处复制而来、仍然引用原来的绝对路径，文件被移动或删除，"
        "或者路径中含有中文、空格、& 等特殊字符。",
        (
            "在 Sources 窗口找到标记为缺失的文件，移除后重新添加；工程文件（.xpr）中不应出现本机的绝对路径。",
            _STEP_SHORT_PATH,
        ),
        ("vivado-path-issues",),
        subject=r"'([^']+)'",
    ),
    _p(
        "vivado-run-dir-locked", "vivado", "error",
        r"Failed to remove the directory|Failed to delete one or more files|being used by another process",
        ("failed to remove the directory", "failed to delete one or more files", "being used by another process"),
        "运行目录被占用，无法清理",
        "Vivado 重新运行综合、实现或仿真之前需要删除旧的运行目录，但其中的文件被其他程序占用，"
        "例如打开着该目录的资源管理器、杀毒软件、同步盘，或者上一次没有完全退出的 Vivado 或仿真进程。"
        "Windows 不允许删除正在被使用的文件，所以这一步失败了。",
        (
            "关闭打开着工程目录的资源管理器窗口和其他 Vivado 实例；与仿真有关时先 Close Simulation，"
            "必要时在任务管理器中结束残留的 xsimk 进程。",
            _STEP_ANTIVIRUS,
        ),
        ("vivado-path-issues", "xsim-antivirus"),
    ),
    _p(
        "vivado-spawn-failed", "vivado", "error",
        r"\[Common 17-180\]|Spawn failed",
        ("common 17-180]", "spawn failed"),
        "Vivado 无法启动子进程",
        "Vivado 启动综合、实现或仿真的子进程失败。常见原因是杀毒软件拦截，路径含中文或过长，"
        "或者磁盘空间不足、系统临时目录不可写。",
        (_STEP_ANTIVIRUS, _STEP_SHORT_PATH, "确认工程所在磁盘有足够的剩余空间和写权限。"),
        ("xsim-antivirus", "vivado-path-issues"),
    ),
    _p(
        "vivado-path-too-long", "vivado", "error",
        r"path length.{0,80}(?:exceed|longer|greater|limit)|exceeds? (?:the )?(?:windows )?260|260[- ](?:byte|char)",
        ("path length", "260"),
        "路径太长（超过 Windows 的 260 字符限制）",
        "Vivado 在 Windows 上生成的某些文件路径超过了 260 个字符，这些文件写不出来，后续步骤会接连报找不到文件或无法打开。"
        "IP 核和仿真目录的层次很深，工程本身放得越深越容易触发。",
        ("把工程移到更短的路径下（例如 D:\\cod\\lab4），不要放在多层嵌套的下载、文档或解压目录里。",),
        ("vivado-path-issues",),
    ),
    _p(
        "vivado-failed-earlier", "vivado", "error",
        r"failed due to earlier errors|ignored due to previous errors",
        ("failed due to earlier errors", "ignored due to previous errors"),
        "这一步因为前面的错误而失败",
        "这一行只是总结：命令（例如 synth_design、opt_design、write_bitstream）或模块因为前面已经出现的错误而停止。"
        "真正需要处理的是它前面的第一条 ERROR。",
        (_STEP_FIRST_ERROR,),
        subject=r"'(\w+)' failed due to earlier errors|module '?(\w+)'? (?:is )?ignored",
    ),
    _p(
        "vivado-run-failed", "vivado", "error",
        r"Failed runs?\(s\)|\[Vivado 12-13638\]|needs a synthesis result|\bRun '?(?:synth|impl)_\d+'? (?:has )?failed",
        ("failed", "vivado 12-13638]", "needs a synthesis result"),
        "综合或实现的运行（run）失败",
        "这一行说明某次运行（例如 synth_1 综合或 impl_1 实现）失败了。"
        "在 CI 或脚本中通过 launch_runs 运行时，详细的错误写在该运行目录的 runme.log 中，主日志里不一定能看到。",
        (
            "打开 <工程名>.runs/synth_1/runme.log（或 impl_1/runme.log），找到第一条 ERROR；"
            "CI 中可以下载作业的 artifacts 查看。",
        ),
        ("ci-vs-local",),
        subject=r"'?((?:synth|impl)_\d+)'?",
    ),
    # ------------------------------------------------------------ XSim
    _p(
        "xsim-iteration-limit", "xsim", "fatal",
        r"Iteration limit \d+ is reached|zero delay oscillation",
        ("iteration limit", "zero delay oscillation"),
        "仿真卡在同一时刻（组合逻辑环路）",
        "仿真器在同一个仿真时刻里反复求值，次数超过了上限，仿真时间无法前进。几乎总是因为组合逻辑环路："
        "某个组合信号经过一串组合逻辑又影响到了它自己，或者两个组合块互相触发。",
        (
            "在报错的仿真时刻附近查看波形，找出在同一时刻不停变化的信号。",
            "常见来源：主设备的 STB 组合地依赖 ACK，而从设备的 ACK 又组合地依赖 STB；状态机的次态与输出互相引用；"
            "组合 always 块读了自己赋值的信号。",
            _STEP_NO_LOOP,
        ),
        ("combinational-loop-iteration-limit",),
    ),
    _p(
        "xsim-elaboration-failed", "xsim", "error",
        r"\[XSIM 43-3322\]|Static elaboration of top level",
        ("xsim 43-3322]", "static elaboration of top level"),
        "仿真展开设计（elaboration）失败",
        "编译通过以后，把设计展开成完整的模块层次时出错了。这条消息只是总结，"
        "真正的原因在它前面，例如端口不匹配、找不到模块或参数错误。",
        ("查看 elaborate.log（或 Tcl Console 中这条消息之前的输出），先处理第一条 ERROR。",),
    ),
    _p(
        "xsim-design-unit-missing", "xsim", "error",
        r"Cannot find design unit",
        ("cannot find design unit",),
        "找不到要仿真的顶层模块",
        "仿真设置中的顶层（通常是 testbench）没有被编译：可能是顶层名字设错了，"
        "testbench 文件没有加入 Simulation Sources，或者它因为前面的编译错误被跳过了。"
        "这条消息之前如果还有 xvlog 的编译错误，应先处理那些错误。",
        (
            "在 Simulation Sources 中确认 testbench 文件存在，并右键 Set as Top。",
            "先解决编译阶段（xvlog.log）中的错误。",
        ),
        subject=r"Cannot find design unit\s+(\S+)",
    ),
    _p(
        "xsim-link-failed", "xsim", "error",
        r"\[XSIM 43-3238\]|Failed to link the design|\[XSIM 43-3409\]|Failed to compile generated C file",
        ("xsim 43-3238]", "failed to link the design", "xsim 43-3409]", "failed to compile generated c file"),
        "仿真程序生成失败",
        "XSim 需要把设计编译、链接成一个可执行的仿真程序，这一步失败了。最常见的原因是杀毒软件拦截或删除了生成的文件，"
        "其次是路径含中文或特殊字符，或者上一次的仿真进程仍在运行、占用着文件。",
        (
            "关闭所有正在运行的仿真（Close Simulation），必要时在任务管理器中结束残留的 xsimk 进程，"
            "然后在 Run Simulation 上右键选择 Reset Behavioral Simulation，再重新仿真。",
            _STEP_ANTIVIRUS,
            _STEP_SHORT_PATH,
        ),
        ("xsim-antivirus", "vivado-path-issues"),
    ),
    _p(
        "xsim-step-failed", "xsim", "error",
        r"\[USF-XSim-62\]",
        ("usf-xsim-62]",),
        "仿真的某个阶段失败（compile / elaborate / simulate）",
        "这是一条总结性的消息：compile（xvlog 编译）、elaborate（xelab 展开）或 simulate 阶段出错了。"
        "具体原因在对应的 xvlog.log、elaborate.log、simulate.log 中，或者就在这条消息前面的 ERROR 里。",
        ("打开 <工程名>.sim/sim_1/behav/xsim/ 目录中对应阶段的日志，找到第一条 ERROR。",),
        subject=r"'(\w+)' step failed",
    ),
    _p(
        "xsim-readmem-file", "xsim", "warning",
        r"cannot be opened for reading|\$readmem[hb]?\b[^\n]*(?:unable to open|cannot open|could not open|not found|"
        r"does not exist)",
        ("cannot be opened for reading", "readmem"),
        "$readmemh / $readmemb 读不到初始化文件",
        "仿真时用 $readmemh / $readmemb 加载的数据文件打不开，存储器会保持未初始化（全为 X）。"
        "XSim 在 <工程名>.sim/sim_1/behav/xsim 目录中运行，相对路径是相对这个目录计算的，而不是相对源文件所在的目录。",
        (
            "在代码中使用文件的绝对路径（Windows 路径中的反斜杠要写成两个，或者改用 /），"
            "或者把数据文件加入 Simulation Sources，让 Vivado 把它复制到仿真目录。",
            "核对文件名的拼写和扩展名。",
        ),
        ("x-propagation", "vivado-path-issues"),
        subject=r"File\s+(\S+)\s+referenced|Unable to open\s+(\S+)",
    ),
    _p(
        "xsim-timescale-missing", "xsim", "warning",
        r"has a timescale but at least one module in design doesn't have timescale|\[XSIM 43-4099\]",
        ("doesn't have timescale", "xsim 43-4099]"),
        "部分源文件没有写 `timescale",
        "有的源文件写了 `timescale，有的没有，没写的模块会使用默认的时间单位。"
        "testbench 中 #10 这样的延时可能因此和预期相差很多倍，时钟周期、复位时长都会跟着变。",
        ("在所有源文件（尤其是 testbench）开头写上与课程模板一致的 `timescale。",),
    ),
    _p(
        "tb-ram-init-file", "xsim", "warning",
        r"Failed to open \w+ init file|Init Size\(words\):\s*0\b",
        ("init file", "init size(words)"),
        "仿真模型没有读到 SRAM 初始化文件",
        "testbench 中 SRAM / Flash 模型的初始化文件打不开（或读到 0 个字），存储器保持未初始化，"
        "CPU 从 0x80000000 取指会得到 X。模板中 BASE_RAM_INIT_FILE 等参数默认是占位路径，需要改成本机 .bin 文件的绝对路径；"
        "lab3、lab4 不需要预装数据，可以忽略这条提示。",
        (
            "在自己的 testbench 中把初始化文件参数改成正确的绝对路径（Windows 路径中的反斜杠要写成两个），"
            "重新仿真后确认 Init Size 不为 0。",
            "初始化文件应是用 objcopy -O binary 生成的纯二进制 .bin，而不是 ELF 或文本格式。",
        ),
        ("base-ram-init-file", "x-propagation"),
        subject=r"Failed to open (\w+) init file|(\w+) Init Size",
    ),
    _p(
        "xsim-kernel-crash", "xsim", "fatal",
        r"kernel has discovered an exceptional condition|EXCEPTION_ACCESS_VIOLATION",
        ("exceptional condition", "exception_access_violation"),
        "仿真内核异常终止",
        "XSim 在仿真运行中崩溃了。常见原因是存储器数组的下标越界、仿真规模或时长导致内存不足，偶尔也是仿真器自身的问题。",
        (
            "记下崩溃时的仿真时间，缩短仿真时长或在该时间之前用 $display 观察相关信号。",
            "检查存储器数组的下标是否可能超出声明的范围（例如用 32 位地址直接索引一个小数组）。",
        ),
    ),
    _p(
        "xsim-engine-failed", "xsim", "error",
        r"\[Simtcl 6-50\]|Simulation engine failed to start|child exe not found|Failed to launch child process|"
        r"xsimk?\.exe[^\n]{0,40}(?:not found|cannot find|找不到)|找不到[^\n]{0,20}xsimk?\.exe",
        ("simtcl 6-50]", "simulation engine failed to start", "child exe not found", "failed to launch child process",
         "xsim.exe", "xsimk.exe"),
        "仿真器无法启动",
        "仿真程序（xsim / xsimk）没能启动或已被删除。“child exe not found”或者提示找不到 xsim.exe，"
        "通常说明杀毒软件在安装或仿真时把相关程序隔离或删除了。",
        (
            "在资源管理器中确认 Vivado 安装目录下的 bin/unwrapped/win64.o/xsim.exe 是否存在；"
            "缺失时暂时关闭杀毒软件，再修复或重新安装 Vivado。",
            _STEP_ANTIVIRUS,
            "在 Run Simulation 上右键选择 Reset Behavioral Simulation，然后重新仿真。",
        ),
        ("xsim-antivirus", "vivado-path-issues"),
    ),
    # ------------------------------------------------------------ Verilator
    _p(
        "verilator-latch", "verilator", "warning",
        r"^%(?:Warning|Error)-(?:NO)?LATCH\b",
        ("-latch", "-nolatch"),
        "Verilator：组合逻辑推断出锁存器",
        "组合 always 块中，这个信号并不是在所有路径上都被赋值，硬件上会变成锁存器。"
        "它和 Vivado 的 [Synth 8-327] 是同一类问题。",
        ("给组合块中的每个输出在开头赋默认值，或者补全 if / case 的所有分支。",),
        ("latch-inferred",),
        subject=r"(?:signal|variable):?\s+'([^']+)'",
    ),
    _p(
        "verilator-multidriven", "verilator", "warning",
        r"^%(?:Warning|Error)-MULTIDRIVEN\b",
        ("-multidriven",),
        "Verilator：信号被多个块驱动",
        "同一个信号在多个 always 块（或在不同时钟的块）中被赋值，硬件上这会造成驱动冲突，综合结果与仿真不一致。"
        "Vivado 综合时通常会对同一问题报 multi-driven。",
        ("把这个信号的所有赋值合并到同一个 always 块中。",),
        ("multi-driven",),
        subject=r"'([^']+)'",
    ),
    _p(
        "verilator-unoptflat", "verilator", "warning",
        r"^%(?:Warning|Error)-(?:UNOPTFLAT|UNOPT|ALWCOMBORDER)\b",
        ("-unopt", "-alwcomborder"),
        "Verilator：组合逻辑环路或求值顺序问题",
        "Verilator 发现信号之间存在组合环路，或者看起来像环路的依赖，仿真时需要反复求值才能稳定。"
        "真正的环路和 XSim 的 Iteration limit 一样是设计错误；如果只是同一向量的不同位互相依赖，则可能是误报。",
        (
            "查看消息中列出的环路上的信号，确认是否有组合逻辑读了自己的输出。",
            "真正需要保存的值放到时序逻辑里；确认是误报时，可以把向量拆成独立的信号。",
        ),
        ("combinational-loop-iteration-limit",),
        subject=r"'([^']+)'",
    ),
    _p(
        "verilator-not-converge", "verilator", "fatal",
        r"didn'?t converge|did not converge",
        ("converge",),
        "Verilator 仿真无法收敛（组合逻辑环路）",
        "Verilator 生成的模型在同一时刻反复求值也得不到稳定的结果，相当于 XSim 的 Iteration limit，通常由组合逻辑环路引起。"
        "仿真会在这里停止，之后的结果都不可信。",
        (
            "生成波形，查看停止前一直在变化的信号。",
            "检查组合 always 块是否读了自己赋值的信号，或者两个组合块是否互相依赖。",
        ),
        ("combinational-loop-iteration-limit",),
    ),
    _p(
        "verilator-blkseq", "verilator", "warning",
        r"^%Warning-BLKSEQ\b",
        ("-blkseq",),
        "时序逻辑中使用了阻塞赋值 =",
        "在时钟沿触发的 always 块（或 always_ff）中应使用非阻塞赋值 <=。"
        "使用 = 时，同一时钟沿内语句的先后顺序会影响结果，仿真和综合可能不一致。",
        ("把时序 always 块中的 = 改为 <=；= 只用在组合 always 块中。",),
    ),
    _p(
        "verilator-combdly", "verilator", "warning",
        r"^%Warning-COMBDLY\b",
        ("-combdly",),
        "组合逻辑中使用了非阻塞赋值 <=",
        "always @(*) 或 always_comb 中应使用阻塞赋值 =。"
        "组合块中使用 <= 可能让后面的语句读到旧值，仿真结果与预期不符。",
        ("把组合 always 块中的 <= 改为 =。",),
    ),
    _p(
        "verilator-caseincomplete", "verilator", "warning",
        r"^%Warning-CASEINCOMPLETE\b",
        ("-caseincomplete",),
        "case 没有覆盖所有取值",
        "case 语句缺少部分取值的分支，也没有 default。在组合逻辑中这会推断出锁存器；"
        "在状态机中，进入未定义的状态后可能一直卡住。",
        ("补上 default 分支，在其中给出安全的默认值，或者回到初始状态。",),
        ("latch-inferred",),
    ),
    _p(
        "verilator-width", "verilator", "warning",
        r"^%Warning-WIDTH\w*",
        ("-width",),
        "位宽不匹配",
        "赋值或运算两边的位宽不同，Verilator 会截断高位或补零。地址、立即数符号扩展、计数器宽度等问题常由此引起；"
        "与不带位宽的整数常量比较这类情况则通常无害。",
        (
            "阅读消息中 expects N bits、generates M bits 的说明，确认是哪一边的位宽不对。",
            "常量写成带位宽的形式（如 32'd1）；需要符号扩展时，显式扩展符号位或使用 $signed()。",
        ),
        subject=r"^%Warning-(WIDTH\w*)",
    ),
    _p(
        "verilator-undriven", "verilator", "warning",
        r"^%Warning-UNDRIVEN\b",
        ("-undriven",),
        "信号没有被驱动",
        "这个信号（或其中某些位）从来没有被赋值。仿真中它会是 X 或 Z，综合后则被当作常数，因此仿真和上板的结果可能不同。",
        ("确认它被 assign 或在 always 块中赋值；如果它来自子模块的输出，检查端口连接是否写对。",),
        ("x-propagation",),
        subject=r"'([^']+)'",
    ),
    _p(
        "verilator-pinmissing", "verilator", "warning",
        r"^%Warning-(?:PINMISSING|PINCONNECTEMPTY)\b",
        ("-pinmissing", "-pinconnectempty"),
        "实例化时有端口没有连接",
        "子模块的某个端口在实例化时没有连接。悬空的输入在仿真中是 Z 或 X，常见于漏接时钟、复位或使能信号。",
        ("检查实例化语句，补上缺少的端口；确实不用的输出可以写成 .port() 表示有意悬空。",),
        ("x-propagation",),
        subject=r"'([^']+)'",
    ),
    _p(
        "verilator-implicit", "verilator", "warning",
        r"^%Warning-IMPLICIT\b",
        ("-implicit",),
        "使用了未声明的信号（隐式 wire）",
        "Verilator 发现一个没有声明的名字被当成了 1 位 wire。多位信号会因此被截断，拼错的名字则会变成一根悬空的新线。",
        ("检查拼写并显式声明位宽；可以在文件开头加 `default_nettype none，让这种情况直接报错。",),
        ("x-propagation",),
        subject=r"'([^']+)'",
    ),
    _p(
        "verilator-timing", "verilator", "warning",
        r"^%(?:Warning|Error)-(?:NEEDTIMINGOPT|STMTDLY)\b",
        ("-needtimingopt", "-stmtdly"),
        "Verilator 遇到了 # 延时语句",
        "Verilator 面向可综合的设计，遇到 #10 这类延时语句时需要明确选择处理方式。"
        "在可综合的模块中，延时本来就会被综合器忽略。",
        ("从可综合模块中去掉 # 延时；testbench 中的延时可以用 Verilator 5 的 --timing 选项处理，或者改用 XSim / Icarus 仿真。",),
    ),
    _p(
        "verilator-undeclared", "verilator", "error",
        r"^%Error[^:]*:.*Can't find definition of",
        ("can't find definition",),
        "Verilator：使用了未声明的标识符",
        "Verilator 在当前作用域中找不到这个变量、任务或函数的定义。常见原因是拼写或大小写不一致、在声明之前就使用，"
        "或者直接引用了别的模块内部的信号。",
        ("跳到报错行检查名字的拼写，并确认它在使用之前已经声明。",),
        subject=r"Can't find definition of [^']*'([^']+)'",
    ),
    _p(
        "verilator-pin-not-found", "verilator", "error",
        r"Pin not found",
        ("pin not found",),
        "Verilator：实例化时连接了模块没有的端口",
        "实例化语句中连接的端口名在子模块里不存在。通常是拼写错误，或者子模块的端口改过名，也可能工程中有两个同名但端口不同的模块。",
        ("打开子模块的定义核对端口名，注意 _i / _o 后缀和大小写。",),
        subject=r"Pin not found: '([^']+)'",
    ),
    _p(
        "verilator-missing-module", "verilator", "error",
        r"Cannot find file containing module",
        ("cannot find file containing module",),
        "Verilator 找不到模块的源文件",
        "被实例化的模块没有出现在 Verilator 的源文件列表或搜索路径中。"
        "Vivado 生成的 IP（例如 PLL）不能直接交给 Verilator，需要行为级的替代模块。",
        ("把定义该模块的文件加入命令行，或用 -y 指定搜索目录。", "核对模块名与文件名的拼写。"),
        subject=r"module:\s*'?([^'\s]+)",
    ),
    _p(
        "verilator-syntax-error", "verilator", "error",
        r"^%Error[^:]*:.*\bsyntax error\b",
        ("syntax error",),
        "Verilator：语法错误",
        "Verilator 解析源文件时遇到无法理解的写法。真正的错误常在报错位置之前，例如上一行漏了分号或 begin/end 不配对。",
        ("查看报错行和它前面一两行，检查分号、括号和 begin/end 是否配对。",),
        subject=r"syntax error,?\s*(.+)$",
    ),
    _p(
        "verilator-warnings-as-errors", "verilator", "error",
        r"^%Error: Exiting due to \d+ warning",
        ("exiting due to",),
        "Verilator 因为警告而退出",
        "Verilator 默认在出现 lint 警告时以失败状态退出（可以用 -Wno-fatal 改变这一行为）。"
        "课程 CI 中的 linter 检查（linter.log）不会让任务失败，但这些警告往往指出了真实的问题。",
        ("从日志开头逐条查看 %Warning-XXX 消息，判断是否需要修改。",),
        ("ci-vs-local",),
    ),
    # ------------------------------------------------------------ Icarus Verilog
    _p(
        "icarus-unpacked-array-param", "icarus", "error",
        r"sorry:.*unpacked array param|unpacked array param\w* (?:are|is) not (?:yet )?supported",
        ("unpacked array param",),
        "Icarus 不支持非压缩数组类型的参数",
        "Icarus Verilog 尚未支持把 parameter 声明成非压缩（unpacked）数组。"
        "lab3 中课程提供的 lfsr_prng.sv 用到了这种写法，这不是你的代码问题，也不要修改课程提供的文件。",
        ("改用 Verilator 或 XSim（Vivado 自带的仿真器）仿真这个工程。",),
        ("icarus-unpacked-array-param",),
    ),
    _p(
        "icarus-unknown-module", "icarus", "error",
        r"Unknown module type",
        ("unknown module type",),
        "Icarus 找不到模块定义",
        "被实例化的模块没有出现在 iverilog 的源文件列表中。如果它是 Vivado 生成的 IP（如 PLL），Icarus 无法仿真，"
        "需要使用 XSim，或为仿真准备一个行为级的替代模块。",
        ("把定义该模块的文件加到 iverilog 命令行（或用 -y 指定库目录）。", "核对模块名的拼写和大小写。"),
        subject=r"Unknown module type:\s*(\S+)",
    ),
    _p(
        "icarus-invalid-lvalue", "icarus", "error",
        r"is not a valid l-value",
        ("valid l-value",),
        "给不能被赋值的对象赋值",
        "在 always 或 initial 块中给 wire（或模块的 input 端口）赋了值。过程赋值的目标必须是 reg / logic，wire 只能由 assign 驱动。",
        ("把信号声明为 reg 或 logic，或者改用 assign。", "如果它是 input 端口，说明子模块在试图修改自己的输入，请检查设计意图。"),
        subject=r"([\w.$\[\]]+) is not a valid l-value",
    ),
    _p(
        "icarus-unable-to-bind", "icarus", "error",
        r"Unable to bind (?:wire/reg/memory|wire/reg|parameter)",
        ("unable to bind",),
        "Icarus：使用了未声明的信号",
        "代码引用的名字在当前作用域中找不到。常见于拼写或大小写错误、在声明之前使用，或者直接引用了别的模块内部的信号。",
        ("跳到报错行检查名字的拼写，并确认它在使用之前已经声明。",),
        subject=r"Unable to bind \S+ [`']([^'`]+)'",
    ),
    _p(
        "icarus-not-a-port", "icarus", "error",
        r"is not a port of",
        ("is not a port of",),
        "Icarus：实例化时连接了模块没有的端口",
        "实例化语句中的端口名在子模块里不存在。通常是拼写错误，或者子模块的端口改过名。",
        ("打开子模块的定义核对端口名，注意 _i / _o 后缀和大小写。",),
        subject=r"port\s+`*([^'`\s]+)'*\s+is not a port",
    ),
    _p(
        "icarus-port-width", "icarus", "warning",
        r"Port \d+ \([^)]*\) of \S+ expects \d+ bits?, got \d+",
        ("expects",),
        "端口连接的位宽不一致",
        "实例化时接到这个端口的信号位宽与端口声明不同。Icarus 会截断或补零，后面通常跟着 Padding 或 Pruning 提示。",
        ("核对实例化语句两边的位宽声明，必要时显式写出位选择。",),
        subject=r"Port \d+ \(([^)]*)\)",
    ),
    _p(
        "icarus-implicit-wire", "icarus", "warning",
        r"implicit definition of wire",
        ("implicit definition of wire",),
        "使用了未声明的信号（隐式 wire）",
        "iverilog 发现一个没有声明的名字被当成了 1 位 wire。多位信号会因此被截断，拼错的名字则变成一根悬空的新线。",
        ("检查拼写并显式声明位宽；可以在文件开头加 `default_nettype none，让这种情况直接报错。",),
        ("x-propagation",),
        subject=r"implicit definition of wire\s+'?([\w.$]+?)'?\.?$",
    ),
    _p(
        "icarus-syntax-error", "icarus", "error",
        r"^(?:[A-Za-z]:)?[^:\s]+:\d+: syntax error",
        (": syntax error",),
        "Icarus：语法错误",
        "iverilog 解析源文件时遇到无法理解的写法，真正的错误常在报错行之前。"
        "代码使用了 SystemVerilog 语法时，还需要给 iverilog 加上 -g2012。",
        (
            "查看报错行和它前面一两行，检查分号、括号和 begin/end 是否配对。",
            "代码使用 logic、always_ff 等 SystemVerilog 语法时，用 iverilog -g2012 编译。",
        ),
    ),
    _p(
        "icarus-no-top", "icarus", "error",
        r"No top level modules|Unable to find the root module",
        ("no top level modules", "unable to find the root module"),
        "Icarus 找不到顶层模块",
        "iverilog 没有找到可以作为顶层的模块，或者 -s 指定的顶层名字不存在。"
        "通常是 testbench 文件没有出现在命令行中，或者模块名拼写不一致。",
        ("用 -s 指定 testbench 模块名，并确认 testbench 文件在命令行中。",),
    ),
    _p(
        "icarus-sorry", "icarus", "warning",
        r":\s*sorry:",
        ("sorry:",),
        "Icarus 暂不支持这种写法",
        "Icarus Verilog 还没有实现这一语言特性。有的只是提示（仿真结果可能不完全精确），有的会导致编译失败。",
        ("换一种等价的写法，或者改用 XSim / Verilator 仿真这个文件。",),
        subject=r"sorry:\s*(.+?)\s*$",
        group_by_subject=True,
    ),
    # ------------------------------------------------------------ RISC-V GNU toolchain, make
    _p(
        "gcc-zicsr-required", "gcc", "error",
        r"extension [`']zicsr' required|unrecognized opcode [`']csr",
        ("zicsr' required", "opcode `csr", "opcode 'csr"),
        "新版汇编器要求 Zicsr 扩展才能使用 CSR 指令",
        "较新的 RISC-V 工具链（GCC 12 / binutils 2.38 起）采用新版 ISA 规范，csrr、csrw 等指令被划入单独的 Zicsr 扩展，"
        "-march=rv32i 时不再接受它们。课程工具包附带的旧版工具链不受影响；反过来，老版本编译器也不认识 _zicsr 后缀。",
        (
            "不修改 Makefile 的做法：在 make 命令行覆盖 CC，给编译器加上 -misa-spec=2.2，让它沿用旧版规范。",
            "另一种做法是把 -march 改为 rv32i_zicsr（老版本编译器不认识这种写法）。",
            "编译监控程序时记下所用的 EN_* 选项，确保与评测使用的版本和选项一致。",
        ),
        ("gcc-zicsr-misa-spec",),
        subject=r"opcode [`']([^'`]+)'",
    ),
    _p(
        "gcc-zifencei-required", "gcc", "error",
        r"extension [`']zifencei' required|unrecognized opcode [`']fence\.i",
        ("zifencei' required", "opcode `fence.i", "opcode 'fence.i"),
        "新版汇编器要求 Zifencei 扩展才能使用 fence.i",
        "新版 RISC-V 工具链把 fence.i 划入单独的 Zifencei 扩展。-march 中没有它时汇编器会拒绝这条指令，原因与 Zicsr 相同。",
        ("在 -march 中加上 _zifencei（例如 rv32i_zicsr_zifencei），或者给编译器加上 -misa-spec=2.2。",),
        ("gcc-zicsr-misa-spec",),
    ),
    _p(
        "gcc-b092-mnemonic", "gcc", "error",
        r"unrecognized opcode [`'](?:" + _B092_ONLY + r")\b",
        ("unrecognized opcode",),
        "新版汇编器不认识 B 扩展 0.92 草案中的指令名",
        "课程实验 6 的 B 扩展指令以 0.92 草案为准，而新版 GNU 汇编器只支持已批准的 Zba / Zbb / Zbc / Zbs，"
        "草案中的 pcnt、sbset 等指令已经改名或被删除。两版中 max 与 minu 的编码还互换了，直接换用新名字可能得到错误的编码。",
        (
            "用助手的指令解码功能（rv32_decode）确认需要的机器码，必要时用 .word 直接写入 0.92 的编码。",
            "按课程文档给出的工具链和 -march 参数编译测试程序。",
        ),
        subject=r"opcode [`']([^'`]+)'",
    ),
    _p(
        "gcc-bitmanip-required", "gcc", "error",
        r"extension [`'](?P<subject>zb[a-z]+|b)' required",
        ("' required",),
        "这条指令需要 B 扩展的子扩展",
        "这条指令属于 B 扩展的某个子扩展（Zba / Zbb / Zbc / Zbs），而 -march 中没有启用它。"
        "课程实验 6 以 B 扩展 0.92 草案为准，新版汇编器按已批准的版本编码，两版中 max 与 minu 的编码互换了，部分指令也已改名或删除。",
        (
            "需要时在 -march 中加上对应的子扩展（例如 rv32i_zicsr_zbb），再用 rv32_decode 确认生成的机器码与 0.92 的编码一致。",
            "编码不一致的指令可以用 .word 直接写入 0.92 的编码。",
        ),
    ),
    _p(
        "gcc-extension-required", "gcc", "error",
        r"extension [`'](?P<subject>\w+)' required",
        ("' required",),
        "汇编器提示这条指令需要某个扩展",
        "这条指令属于 -march 中没有启用的扩展（例如乘除法属于 M 扩展），汇编器因此拒绝它。"
        "注意：即使修改 -march 让汇编通过，你的 CPU 也必须真正实现这条指令，否则运行时会触发非法指令异常。",
        ("确认程序是否真的需要这条指令；需要时在 -march 中加上对应的扩展（例如 rv32im）。",),
    ),
    _p(
        "gcc-unrecognized-opcode", "gcc", "error",
        r"unrecognized opcode",
        ("unrecognized opcode",),
        "汇编器不认识这条指令",
        "汇编器不认识这条指令。可能是拼写错误、操作数的格式或个数不对，或者 -march 中没有包含这条指令所属的扩展。",
        ("检查指令拼写和操作数，对照 RISC-V 手册确认这条指令的格式。", "核对 -march 参数是否包含了需要的扩展。"),
        subject=r"opcode [`']([^'`]+)'",
    ),
    _p(
        "gcc-illegal-operands", "gcc", "error",
        r"illegal operands",
        ("illegal operands",),
        "指令的操作数不合法",
        "汇编器认识这条指令，但它的操作数不合法。常见原因是操作数个数不对、寄存器名写错，"
        "或者立即数超出了范围（例如 addi 的立即数只有 12 位，范围是 -2048 到 2047）。",
        ("对照 RISC-V 手册检查这条指令的操作数格式；较大的常数用 li 伪指令，或者用 lui 加 addi 组合。",),
        subject=r"operands [`']([^'`]+)'",
    ),
    _p(
        "gcc-isa-string", "gcc", "error",
        r"(?:unsupported|invalid) ISA (?:subset|string)|ISA string must begin|unsupported standard extension|"
        r"unrecognized (?:command[- ]line )?option [`']-misa-spec",
        ("isa subset", "isa string", "unsupported standard extension", "-misa-spec"),
        "-march 或 -misa-spec 参数不被当前编译器支持",
        "当前版本的 GCC 不认识 -march 中的某个扩展名、ISA 字符串的格式不对，或者它太旧、还不支持 -misa-spec 选项。"
        "老版本编译器不认识 _zicsr 后缀，新版本则必须写上它（或者使用 -misa-spec=2.2）。",
        ("运行 gcc --version 确认工具链版本：旧版工具链去掉 _zicsr、_zifencei 后缀和 -misa-spec；新版加上后缀或使用 -misa-spec=2.2。",),
        ("gcc-zicsr-misa-spec",),
    ),
    _p(
        "command-not-found", "environment", "error",
        r"Couldn't run|couldn't execute|command not found|: not found\s*$|不是内部或外部命令|is not recognized as (?:the name "
        r"of a cmdlet|an internal or external command)|无法将“[^”]+”项识别为|^make(?:\[\d+\])?: [\w.+-]+: No such file or "
        r"directory\s*$",
        ("couldn't run", "couldn't execute", "not found", "不是内部或外部命令", "is not recognized as", "项识别为",
         "no such file or directory"),
        "找不到命令（程序没有安装或不在 PATH 中）",
        "系统找不到要运行的程序：它没有安装、所在目录没有加入 PATH，或者名字（前缀）与实际安装的不一致。"
        "RISC-V 工具链的前缀因来源而异，例如课程默认使用 riscv64-unknown-elf-，而 Homebrew 安装的是 riscv64-elf-。",
        (
            "在终端中用 where（Windows）或 which（Linux / macOS）检查这个程序能否找到；找不到就把它所在的 bin 目录加入 PATH。",
            "工具链前缀不同时，make 可以在命令行指定 GCCPREFIX=前缀，term.py 则读取同名的环境变量。",
        ),
        ("riscv-toolchain-prefix",),
        subject=(r"Couldn't run\s+(\S+)|couldn't execute \"([^\"]+)\"|command not found:\s*(\S+)|"
                 r"([\w.+-]+): (?:command )?not found\s*$|'([^']+)' 不是内部或外部命令|无法将“([^”]+)”|"
                 r"The term '([^']+)' is not recognized|'?([\w.+-]+)'? is not recognized|"
                 r"^make(?:\[\d+\])?: ([\w.+-]+): No such file"),
    ),
    _p(
        "ld-relocation-truncated", "gcc", "error",
        r"relocation truncated to fit",
        ("relocation truncated",),
        "跳转或访问的目标太远（重定位被截断）",
        "链接时，某条指令的立即数放不下到目标的偏移，例如 jal 只能跳转 ±1 MiB 的范围。"
        "通常是链接地址设置得与课程要求不一致，或者代码引用了距离很远的绝对地址。",
        ("检查链接脚本和 -Ttext 等地址参数是否与课程要求一致。", "跨度很大的调用改用 call / tail 伪指令，它们会展开为 auipc 加 jalr。"),
        subject=r"relocation truncated to fit:\s*(R_RISCV_\w+)",
    ),
    _p(
        "ld-undefined-reference", "gcc", "error",
        r"undefined reference to",
        ("undefined reference to",),
        "链接时找不到符号",
        "代码引用了一个函数或变量，但所有目标文件中都没有它的定义。可能是源文件没有加入编译、名字拼写不一致，"
        "或者裸机程序调用了 printf 这类标准库函数却没有可用的库。",
        ("确认定义该符号的 .c / .S 文件已加入 Makefile；汇编中定义的全局符号需要用 .global 导出。", "裸机程序不要直接调用标准库函数。"),
        subject=r"undefined reference to [`']([^'`]+)'",
    ),
    _p(
        "make-no-rule", "make", "error",
        r"No rule to make target",
        ("no rule to make target",),
        "make 找不到目标或依赖的文件",
        "make 不知道怎样生成某个文件。要么命令里写错了目标名，要么某个依赖的源文件不存在（被删除、改名，或者路径大小写不一致）。",
        ("核对 make 命令中的目标名，以及报错中提到的文件是否存在。",),
        subject=r"target [`']([^'`]+)'",
    ),
    _p(
        "make-recipe-failed", "make", "error",
        r"make(?:\[\d+\])?: \*\*\* \[[^\]]+\] Error \d+",
        ("] error",),
        "make 构建失败（真正的错误在前面）",
        "这一行只是 make 报告某条命令执行失败，真正的错误信息在它前面（编译器、汇编器或脚本的输出）。"
        "末尾的 Error 127 通常表示要运行的命令不存在，Error 2 则表示子目录中的 make 失败了。",
        ("从这一行往上找第一条 error / Error 消息并先处理它。",),
        subject=r"\*\*\* \[([^\]]+)\]",
    ),
    # ------------------------------------------------------------ QEMU, term, Python
    _p(
        "port-in-use", "term", "error",
        r"Address already in use|Failed to bind socket|Failed to find an available port|WinError 10048|通常每个套接字地址",
        ("address already in use", "failed to bind socket", "failed to find an available port", "10048", "套接字地址"),
        "端口已被占用",
        "要监听的 TCP 端口已经被其他程序占用。最常见的是上一次启动的 QEMU 没有退出，仍然占着串口端口（6666）或 gdb 端口（1234）。",
        (
            "结束残留的 QEMU 进程：Windows 用 netstat -ano 配合 findstr 查到占用端口的 PID，Linux / macOS 用 lsof -i tcp:6666 查看。",
            "或者换一个空闲的端口，同时修改 QEMU 的命令和 term 的 -t 参数，让两边保持一致。",
        ),
        ("term-port-in-use",),
    ),
    _p(
        "connection-refused", "term", "error",
        r"Connection refused|ConnectionRefusedError|WinError 10061|积极拒绝|Failed to establish TCP connection",
        ("connection refused", "connectionrefusederror", "10061", "积极拒绝", "failed to establish tcp connection"),
        "连接被拒绝：对方没有在监听",
        "term 连接 QEMU（或调试器连接 gdb 端口）时，目标端口上没有程序在监听。"
        "通常是 QEMU 还没有启动或已经退出，或者两边的端口号不一致。",
        (
            "先启动 QEMU（make sim）并确认它在运行，再启动 term。",
            "核对 term 的 -t 参数（例如 127.0.0.1:6666）与 QEMU 的 -serial tcp::6666,server 设置是否一致。",
        ),
        ("term-port-in-use",),
    ),
    _p(
        "qemu-load-failed", "qemu", "error",
        r"qemu-system-\w+: .*(?:could not load|cannot load|failed to load|unable to load|could not open|No such file)",
        ("qemu-system",),
        "QEMU 加载程序失败",
        "QEMU 找不到或无法加载 -kernel / -bios 指定的文件。常见原因是还没有成功编译出 kernel 文件，或者在错误的目录中启动了 QEMU。",
        ("先确认 make 编译成功并生成了对应的文件，再在监控程序的目录中运行 make sim。",),
        subject=r"(?:kernel|bios|load|open)\s+['\"]([^'\"]+)['\"]",
    ),
    _p(
        "serial-port-open-failed", "term", "error",
        r"could not open port|SerialException",
        ("could not open port", "serialexception"),
        "串口打不开",
        "term 或其他程序无法打开串口。可能是端口名不对、设备没有连接，或者串口已被另一个程序（另一个 term、串口助手）占用。",
        (
            "确认端口名（Windows 在设备管理器中查看 COM 号，Linux / macOS 查看 /dev/tty* 设备）。",
            "关闭其他可能占用这个串口的程序后重试。",
        ),
        subject=r"could not open port '?([^':\s]+)",
    ),
    _p(
        "term-supervisor-exception", "term", "error",
        r"supervisor reported an exception",
        ("supervisor reported an exception",),
        "监控程序报告用户程序发生了异常",
        "监控程序运行用户程序时捕获到了异常，并打印了 mepc、mcause、mtval。常见原因是 CPU 还没有实现某些指令"
        "（mcause 为 2，非法指令），或者访问了未映射、未对齐的地址；用旧版监控程序开启页表时，新版 QEMU 也会报取指缺页（mcause 为 0xc）。",
        (
            "记下 term 输出的 mepc / mcause / mtval，用指令解码功能（rv32_decode）解码 mepc 处的指令。",
            "确认使用的监控程序版本（评测使用 supervisor v1.19）和编译选项（EN_INT、EN_PAGING 等）与当前实验一致。",
        ),
        ("supervisor-version-mismatch",),
    ),
    _p(
        "python-module-missing", "python", "error",
        r"No module named",
        ("no module named",),
        "缺少 Python 模块",
        "运行脚本所需的 Python 模块没有安装。term.py 依赖 pyserial，它的模块名是 serial。",
        (
            "用运行脚本的同一个 Python 安装缺少的包，例如 python -m pip install pyserial。",
            "Windows 上 python、python3、py 可能指向不同的安装，“应用执行别名”还可能把 python 指向微软商店的占位程序；"
            "安装和运行时要使用同一个解释器。",
        ),
        subject=r"No module named '([^']+)'",
    ),
    # ------------------------------------------------------------ GitLab CI
    _p(
        "ci-no-bitstream", "gitlab-ci", "error",
        r"\.bit:? no matching files|No files to upload|(?:bitstream|\.bit)\b.{0,40}\b(?:not found|not generated|missing|"
        r"does not exist)",
        ("no matching files", "no files to upload", "bitstream", ".bit"),
        "CI 没有产出比特流",
        "CI 作业结束时没有找到要上传的 .bit 文件，说明综合或实现在 CI 上失败了。本地能生成而 CI 不能时，"
        "常见原因是有文件没有提交、工程中有同名模块或本机绝对路径，或者顶层设置与 IP 不匹配。",
        (
            "下载这个作业的 artifacts（失败时也会保留），查看 runs 目录下 synth_1、impl_1 的 runme.log 中的第一条 ERROR，"
            "再交给 explain_log 分析。",
            "用 git status 检查新加的源文件、约束文件和 IP 的 .xci 是否都已提交并推送。",
        ),
        ("ci-vs-local",),
    ),
    _p(
        "ci-job-failed", "gitlab-ci", "error",
        r"^ERROR: Job failed",
        ("job failed",),
        "CI 作业失败",
        "这一行是 GitLab Runner 的总结：作业中的某条命令以非零状态退出。真正的原因在日志更前面。",
        (
            "从这一行往上找第一条 error / ERROR。",
            "注意 CI 使用全新的代码检出：本地未提交的文件在 CI 上不存在，文件名的大小写也必须一致。",
        ),
        ("ci-vs-local",),
        subject=r"Job failed:\s*(.+)$",
    ),
    _p(
        "ci-linter-log", "gitlab-ci", "info",
        r"\blinter\.log\b",
        ("linter.log",),
        "linter.log 中有代码检查的详细结果",
        "linter.log 是 CI 中 Verilator 代码检查的输出。它本身不会让任务失败，但其中的警告常常能提示语法、位宽和锁存器等问题；"
        "需要下载作业的 artifacts 才能看到。",
        ("在作业页面下载 artifacts，打开 linter.log，把其中的内容交给 explain_log 逐条分析。",),
        ("ci-vs-local",),
    ),
    # ------------------------------------------------------------ orthogonal hint (checked on every non-ASCII line)
    _p(
        "non-ascii-path", "environment", "warning",
        r"(?:\b[A-Za-z]:[\\/]|(?<![\w.:/])/)[^\s'\"\[\]<>|]*[^\x00-\x7f][^\s'\"\[\]<>|]*",
        (),
        "路径中含有中文或其他非 ASCII 字符",
        "日志中的文件路径含有中文或其他非 ASCII 字符。Vivado 不支持中文目录（中文用户名也会把中文带进路径），"
        "这类路径会导致综合失败、仿真找不到文件等看似无关的错误。",
        (_STEP_SHORT_PATH,),
        ("vivado-path-issues",),
        exclusive=False,
    ),
    # ------------------------------------------------------------ generic fallbacks
    _p(
        "vivado-other", "vivado", "warning",
        r"^(?-i:ERROR|CRITICAL WARNING|WARNING|FATAL_ERROR):\s*\[(?P<subject>[A-Za-z][\w-]*(?: [\w-]+)?)\]",
        ("error: [", "warning: ["),
        "Vivado 的其他消息（排障知识库未收录）",
        "这条消息不在排障知识库中。方括号中的消息编号可以用来在课程文档中搜索，消息末尾的 [文件:行号] 指出了相关的源代码位置。",
        ("完整阅读这条消息，留意其中提到的文件名、行号和信号名。", "用消息编号或关键词在课程文档中搜索。"),
        group_by_subject=True,
    ),
    _p(
        "verilator-other", "verilator", "warning",
        r"^%(?:Error|Warning)(?:-(?P<subject>[A-Z0-9_]+))?:",
        ("%error", "%warning"),
        "Verilator 的其他提示（排障知识库未收录）",
        "这条 Verilator 消息不在排障知识库中。%Warning- 后面的代码（例如 UNUSED、DECLFILENAME）表示检查的类别，"
        "可以在 Verilator 文档的“Errors and Warnings”一节中查到解释。",
        ("根据消息中的文件名和行号，判断这条提示是否需要修改。",),
        group_by_subject=True,
    ),
    _p(
        "compiler-other", "icarus", "error",
        r"^(?:[A-Za-z]:)?[^:\s]+:\d+:(?:\d+:)?\s*(?:fatal error|error):\s*(?P<subject>.+)$",
        (": error:", ":error:", ": fatal error:"),
        "编译器报告的其他错误（排障知识库未收录）",
        "编译器或汇编器报告了一个排障知识库未收录的错误。消息开头的“文件:行号”指出了出错位置。",
        ("跳到对应的文件和行阅读完整的错误信息；同时有多条错误时，先处理最前面的一条。",),
        group_by_subject=True,
        normalize_digits=True,
    ),
    _p(
        "python-exception", "python", "error",
        r"^(?-i:(?:[\w.]+\.)?(?P<subject>[A-Z]\w*(?:Error|Exception))):",
        ("error:", "exception:"),
        "Python 脚本抛出了异常",
        "脚本运行时抛出了异常并退出。最后一行给出异常类型和原因，它上面的 Traceback 显示了出错的代码位置。",
        ("阅读异常的最后一行；如果是参数、文件路径或环境的问题，按提示修正后重新运行。",),
        group_by_subject=True,
    ),
    _p(
        "other-error", "other", "error",
        r"^(?:[\w.+-]+:\s*)?(?:fatal[ _]error|error|fatal)\s*:\s*(?P<subject>\S.*)$",
        ("error", "fatal"),
        "其他错误消息（排障知识库未收录）",
        "这条错误消息不在排障知识库中。请结合它前后几行的输出，判断是哪个工具在处理哪个文件时报的错。",
        ("完整阅读这条消息以及它前面的几行输出。",),
        group_by_subject=True,
        normalize_digits=True,
    ),
)

_BY_ID = {pattern.id: pattern for pattern in PATTERNS}
_EXCLUSIVE = tuple(pattern for pattern in PATTERNS if pattern.exclusive)
_HINTS = tuple(pattern for pattern in PATTERNS if not pattern.exclusive)
_GENERIC_TRIGGERS = ("error", "warn", "fatal", "fail", "critical", "sorry", "exception", "not found")


def _build_triggers() -> tuple[str, ...]:
    words = list(_GENERIC_TRIGGERS)
    for pattern in _EXCLUSIVE:
        for needle in pattern.needles:
            if not any(word in needle for word in words):
                words.append(needle)
    return tuple(words)


TRIGGER_WORDS: tuple[str, ...] = _build_triggers()
"""Cheap pre-filter: every needle of every exclusive pattern contains one of these words."""


def get_pattern(pattern_id: str) -> LogPattern:
    """Return the pattern with this id (``KeyError`` if unknown)."""

    return _BY_ID[pattern_id]


def _clean_subject(value: str) -> str | None:
    text = value.strip().strip("'\"`<>").strip()
    if not text:
        return None
    text = _HOME_RE.sub("~", text)
    if _FILE_SUBJECT_RE.search(text):
        text = re.split(r"[\\/]+", text)[-1]
    return text if len(text) <= 120 else text[:119] + "…"


def _clean(raw: str) -> str:
    line = _ANSI_RE.sub("", raw) if "\x1b" in raw else raw
    if "section_" in line:
        line = _SECTION_RE.sub("", line)
    if "\r" in line:
        parts = [part for part in line.split("\r") if part.strip()]
        line = parts[-1] if parts else ""
    line = line.strip()
    if line[:4].isdigit():
        stamp = _RUNNER_TS_RE.match(line)
        if stamp:
            line = line[stamp.end():].strip()
    return line


def _severity_of(line: str, default: str | None) -> str | None:
    for regex, severity in _PREFIX_SEVERITY:
        if regex.search(line):
            return severity
    return default


def _looks_like_error(line: str) -> bool:
    prefix = _severity_of(line, None)
    if prefix is not None:
        return prefix in ("fatal", "error")
    return bool(_ERRORISH_RE.search(line)) and not _NOT_ERROR_RE.search(line)


def _location(line: str) -> str | None:
    for regex in _LOCATION_RES:
        match = regex.search(line)
        if match:
            path = _HOME_RE.sub("~", match.group("file"))
            parts = [part for part in re.split(r"[\\/]+", path) if part]
            if parts:
                return "/".join(parts[-2:]) + f":{match.group('line')}"
    return None


def _shown(line: str) -> str:
    text = _HOME_RE.sub("~", line)
    return text if len(text) <= SHOWN_LINE_CHARS else text[: SHOWN_LINE_CHARS - 1] + "…"


def _command_tool(name: str | None, default: str) -> str:
    if not name:
        return default
    base = re.split(r"[\\/]", name.lower())[-1]
    if base.endswith(".exe"):
        base = base[:-4]
    for prefix, tool in _COMMAND_TOOLS:
        if base == prefix or base.startswith(prefix + "-") or (len(prefix) > 2 and base.startswith(prefix)):
            return tool
    return default


def _tool_of(pattern: LogPattern, line: str, low: str, location: str | None, subject: str | None) -> str:
    if line.startswith(("%Error", "%Warning")):
        return "verilator"
    if pattern.tool in ("vivado", "xsim"):
        if re.match(r"^(?:ERROR|WARNING): [^\s:]+\.s?v:\d+:", line):
            return "icarus"  # vvp runtime messages
        if pattern.tool == "vivado" and any(tag in line for tag in ("[VRFC", "[XSIM", "[USF-XSim", "[Simtcl")):
            return "xsim"
    if pattern.id in ("port-in-use", "connection-refused") and "qemu" in low:
        return "qemu"
    if pattern.id == "compiler-other" and location:
        suffix = location.rpartition(":")[0].rpartition(".")[2].lower()
        return _SOURCE_TOOLS.get(suffix, "gcc")
    if pattern.id == "command-not-found":
        return _command_tool(subject, pattern.tool)
    if pattern.id == "other-error":
        head = line.split(":", 1)[0] if ":" in line else ""
        return _command_tool(head if head and " " not in head else None, pattern.tool)
    return pattern.tool


@dataclass
class _Group:
    pattern: LogPattern
    severity: str
    tool: str
    first_line: int
    line: str
    count: int = 0
    subjects: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    examples: list[str] = field(default_factory=list)

    def add(self, severity: str, subject: str | None, location: str | None, shown: str) -> None:
        self.count += 1
        if _RANK[severity] < _RANK[self.severity]:
            self.severity = severity
        if subject and subject not in self.subjects and len(self.subjects) < MAX_SUBJECTS:
            self.subjects.append(subject)
        if location and location not in self.locations and len(self.locations) < MAX_LOCATIONS:
            self.locations.append(location)
        if shown != self.line and shown not in self.examples and len(self.examples) < MAX_EXAMPLES:
            self.examples.append(shown)

    def render(self) -> dict[str, Any]:
        pattern = self.pattern
        item: dict[str, Any] = {
            "id": pattern.id,
            "title_zh": pattern.title_zh,
            "severity": self.severity,
            "tool": self.tool,
            "count": self.count,
            "first_line": self.first_line,
            "line": self.line,
            "explain_zh": pattern.explain_zh,
            "next_steps_zh": list(pattern.next_steps_zh),
            "related_cards": list(pattern.related_cards),
        }
        if self.locations:
            item["location"] = self.locations[0]
            if len(self.locations) > 1:
                item["locations"] = list(self.locations)
        if self.subjects:
            item["subjects"] = list(self.subjects)
        if self.examples:
            item["examples"] = list(self.examples)
        return item


def _group_key(pattern: LogPattern, subject: str | None) -> tuple[str, str]:
    if not pattern.group_by_subject:
        return pattern.id, ""
    key = subject or ""
    if pattern.normalize_digits:
        key = re.sub(r"\d+", "N", key)
    return pattern.id, key


def _first_hit(line: str, low: str) -> tuple[LogPattern, re.Match[str]] | None:
    if not any(word in low for word in TRIGGER_WORDS):  # substring tests beat one big regex alternation
        return None
    for pattern in _EXCLUSIVE:
        for needle in pattern.needles:
            if needle in low:
                match = pattern.regex.search(line)
                if match:
                    return pattern, match
                break
    return None


def explain(text: str, *, max_matches: int = 30) -> dict[str, Any]:
    """Match ``text`` against :data:`PATTERNS`.

    Each line is assigned to the first matching signature; a line that shows a
    non-ASCII path also counts for the ``non-ascii-path`` hint.  Returns
    ``summary`` (line counts per tool and severity, hints excluded),
    ``matches`` (one entry per signature -- per message id or message text for
    the generic fallbacks -- with title, severity, tool, occurrence count,
    first line number and text, explanation, next steps, related cards, the
    first ``location`` (all distinct ``locations`` when there are several),
    distinct ``subjects`` and up to two other ``examples``; most severe first,
    then by first line), ``omitted`` (signatures beyond ``max_matches``),
    ``first_error`` (the first error-level line, matched or not: line number,
    text and matching pattern id or ``None``) and ``detected`` tool versions
    from banner lines.  Line numbers count ``\\n``-separated lines from 1.
    """

    limit = max(0, int(max_matches))
    groups: dict[tuple[str, str], _Group] = {}
    by_tool: dict[str, dict[str, int]] = {}
    by_severity: dict[str, int] = {}
    detected: dict[str, str] = {}
    first_error: dict[str, Any] | None = None
    matched_lines = 0
    if "\n" not in text and "\r" in text:
        text = text.replace("\r", "\n")  # classic Mac line endings
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for number, raw in enumerate(lines, 1):
        if not raw or raw.isspace():
            continue
        line = _clean(raw)
        if not line:
            continue
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS]
        if len(detected) < len(_BANNERS) and any(key in line for key in _BANNER_KEYS):
            for tool, regex in _BANNERS:
                if tool not in detected:
                    banner = regex.search(line)
                    if banner:
                        detected[tool] = banner.group(1)
        low = line.lower()
        hit = _first_hit(line, low)
        hints: list[tuple[LogPattern, re.Match[str]]] = []
        if not line.isascii():
            for pattern in _HINTS:
                match = pattern.regex.search(line)
                if match:
                    hints.append((pattern, match))
        if hit is None:
            if first_error is None and _looks_like_error(line):
                first_error = {"line": number, "text": _shown(line), "id": None}
            if not hints:
                continue
        shown = _shown(line)
        if hit is not None:
            matched_lines += 1
            pattern, match = hit
            severity = _severity_of(line, pattern.severity) or pattern.severity
            if pattern.id == "ci-linter-log" and severity in ("fatal", "error"):
                severity = "info"  # the line only points at the artifact
            location = _location(line)
            subject = pattern.subject(match, line)
            tool = _tool_of(pattern, line, low, location, subject)
            key = _group_key(pattern, subject)
            group = groups.get(key)
            if group is None:
                group = groups[key] = _Group(pattern, severity, tool, number, shown)
            group.add(severity, subject, location, shown)
            bucket = by_tool.setdefault(tool, {})
            bucket[severity] = bucket.get(severity, 0) + 1
            by_severity[severity] = by_severity.get(severity, 0) + 1
            if first_error is None and severity in ("fatal", "error"):
                first_error = {"line": number, "text": shown, "id": pattern.id}
        for pattern, match in hints:
            key = _group_key(pattern, None)
            group = groups.get(key)
            if group is None:
                group = groups[key] = _Group(pattern, pattern.severity, pattern.tool, number, shown)
            group.add(pattern.severity, pattern.subject(match, line), None, shown)
    ordered = sorted(groups.values(), key=lambda group: (_RANK[group.severity], group.first_line))
    return {
        "summary": {
            "lines": len(lines),
            "matched_lines": matched_lines,
            "signatures": len(groups),
            "by_severity": {name: by_severity[name] for name in SEVERITIES if name in by_severity},
            "by_tool": {
                tool: {name: counts[name] for name in SEVERITIES if name in counts}
                for tool, counts in sorted(by_tool.items())
            },
        },
        "matches": [group.render() for group in ordered[:limit]],
        "omitted": max(0, len(ordered) - limit),
        "first_error": first_error,
        "detected": detected,
    }


def _decode_prefix(data: bytes, encoding: str) -> str:
    """Strict decode that tolerates one incomplete character at the end (a truncated read)."""

    return codecs.getincrementaldecoder(encoding)("strict").decode(data, final=False)


def decode_log_bytes(data: bytes) -> tuple[str, str]:
    """Decode log bytes; returns ``(text, encoding)`` and never raises.

    Handles UTF-8 (with or without BOM), UTF-16 (PowerShell ``>`` redirection
    writes UTF-16 LE with a BOM) and GB18030/GBK output of a Chinese Windows
    console.  An incomplete multi-byte character at the end (a read cut in the
    middle) is dropped.
    """

    raw = bytes(data)
    if raw.startswith(codecs.BOM_UTF8):
        try:
            return _decode_prefix(raw[3:], "utf-8"), "utf-8-sig"
        except UnicodeDecodeError:
            return raw[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    for bom, encoding in ((codecs.BOM_UTF16_LE, "utf-16-le"), (codecs.BOM_UTF16_BE, "utf-16-be")):
        if raw.startswith(bom):
            body = raw[2:]
            return body[: len(body) - len(body) % 2].decode(encoding, errors="replace"), encoding
    sample = raw[:4096]
    if len(sample) >= 4 and sample.count(0) * 4 >= len(sample):
        encoding = "utf-16-le" if sample[1::2].count(0) >= sample[0::2].count(0) else "utf-16-be"
        return raw[: len(raw) - len(raw) % 2].decode(encoding, errors="replace"), encoding
    for encoding in ("utf-8", "gb18030"):
        try:
            return _decode_prefix(raw, encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8"
