"""COD-Agent VCD analyser: Icarus-generated fixture, XSim-style text and bounded scanning."""

from __future__ import annotations

from pathlib import Path

import pytest

from cod_agent.analysis.vcd import VcdError, VcdFile, format_time

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "cod_agent" / "analysis" / "wb_uart_icarus.vcd"
US = 1_000_000  # ticks of the fixture's 1 ps timescale


@pytest.fixture(scope="module")
def vcd() -> VcdFile:
    return VcdFile(FIXTURE.read_bytes())


def _clocked_vcd(signals: dict[str, int], steps: dict[int, dict[str, str]], cycles: int) -> str:
    """A 1 ns VCD: rising edge of ``clk`` at 10*c, changes of ``steps[c]`` right after it (same stamp)."""

    codes = {name: chr(34 + index) for index, name in enumerate(signals)}
    lines = ["$timescale 1ns $end", "$scope module tb $end", "$var wire 1 ! clk $end"]
    for name, width in signals.items():
        lines.append(f"$var wire {width} {codes[name]} {name}{f' [{width - 1}:0]' if width > 1 else ''} $end")
    lines += ["$upscope $end", "$enddefinitions $end", "#0", "$dumpvars", "0!"]

    def change(name: str, value: str) -> str:
        return f"{value}{codes[name]}" if signals[name] == 1 else f"b{value} {codes[name]}"

    lines += [change(name, "0") for name in signals] + ["$end"]
    for cycle in range(1, cycles + 1):
        lines += [f"#{cycle * 10}", "1!"] + [change(name, value) for name, value in steps.get(cycle, {}).items()]
        lines += [f"#{cycle * 10 + 5}", "0!"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Header, names and formatting
# ---------------------------------------------------------------------------


def test_header_of_icarus_fixture(vcd: VcdFile) -> None:
    summary = vcd.summary()
    assert summary["timescale"] == "1ps" and summary["version"] == "Icarus Verilog"
    assert vcd.timescale_fs == 1000
    assert "tb.u_ram" in vcd.header.scopes and "tb.u_uart" in vcd.header.scopes
    adr = vcd.resolve("tb.u_ram.wb_adr_i")
    assert (adr.width, adr.kind, adr.range, adr.leaf, adr.scope) == (32, "wire", "[31:0]", "wb_adr_i", "tb.u_ram")
    # Icarus aliases scalar port connections: the RAM's clk_i is the testbench clock net.
    assert vcd.resolve("u_ram.clk_i").code == vcd.resolve("tb.clk").code


def test_resolve_accepts_suffixes_ranges_and_reports_suggestions(vcd: VcdFile) -> None:
    assert vcd.resolve("wbm_ack_i").path == "tb.wbm_ack_i"
    assert vcd.resolve("tb.wbm_adr_o[31:0]").path == "tb.wbm_adr_o"
    assert vcd.resolve("clk").path == "tb.clk"  # one net under three names: the shallowest wins
    with pytest.raises(VcdError) as missing:
        vcd.resolve("wbm_ackk_i")
    assert missing.value.code == "signal_not_found"
    assert "tb.wbm_ack_i" in missing.value.candidates
    assert missing.value.to_dict()["message_zh"].startswith("在 VCD 中找不到信号")


def test_ambiguous_names_need_a_longer_path() -> None:
    text = (
        "$timescale 1ns $end $scope module tb $end $var wire 1 ! ack $end "
        "$scope module u_a $end $var wire 1 \" ack $end $var wire 1 # done $end $upscope $end "
        "$scope module u_b $end $var wire 1 $ done $end $upscope $end $upscope $end $enddefinitions $end\n#0\n0!\n"
    )
    vcd = VcdFile(text)
    notes: list[str] = []
    assert vcd.resolve("ack", notes).path == "tb.ack"
    assert notes and "tb.u_a.ack" in notes[0]
    with pytest.raises(VcdError) as ambiguous:
        vcd.resolve("done")
    assert ambiguous.value.code == "ambiguous_signal"
    assert ambiguous.value.candidates == ["tb.u_a.done", "tb.u_b.done"]


def test_list_signals_by_substring_and_glob(vcd: VcdFile) -> None:
    listed = vcd.list_signals(["wbm_"], limit=3)
    assert listed["matched"] == 8 and len(listed["signals"]) == 3
    assert any("只列出前 3 个" in note for note in listed["notes"])
    globbed = vcd.list_signals(["tb.u_ram.wb_*_o"])
    assert [item["path"] for item in globbed["signals"]] == ["tb.u_ram.wb_ack_o", "tb.u_ram.wb_dat_o"]
    assert {"scope": "tb.u_uart", "signals": 12} in globbed["scopes"]
    assert vcd.list_signals(["no_such_thing"])["matched"] == 0


def test_time_parsing_and_formatting(vcd: VcdFile) -> None:
    assert vcd.parse_time("1.5us") == 1_500_000
    assert vcd.parse_time("120 ns") == 120_000
    assert vcd.parse_time("2e3ps") == 2000
    assert vcd.parse_time(42) == 42 and vcd.parse_time("42") == 42
    for bad in ("soon", "-5ns", "3 parsecs", True):
        with pytest.raises(VcdError):
            vcd.parse_time(bad)  # type: ignore[arg-type]
    assert format_time(198_032_549, 1000) == "198.032549 us"
    assert format_time(50_000, 1000) == "50 ns"
    assert format_time(0, 1000) == "0"
    assert format_time(7, None) == "7"
    with pytest.raises(VcdError):
        vcd.values(["clk"], start="2us", end="1us")


def test_extreme_times_are_rejected_as_invalid(vcd: VcdFile) -> None:
    # Beyond 64-bit VCD time: decimal overflow, an unparsable exponent, or a huge integer to build.
    for bad in ("1e999999ns", "1e9999999999999999999999", "1e100000", "1e20", 2**64, "18446744073709551616"):
        with pytest.raises(VcdError) as rejected:
            vcd.parse_time(bad)
        assert rejected.value.code == "invalid_time", bad
    assert vcd.parse_time("1e-999999999ns") == 0
    assert vcd.parse_time("18446744073709551615") == vcd.parse_time(2**64 - 1) == 2**64 - 1


# ---------------------------------------------------------------------------
# Value queries
# ---------------------------------------------------------------------------


def test_values_in_a_window(vcd: VcdFile) -> None:
    result = vcd.values(["wbm_adr_o", "wbm_ack_i", "acc"], start="1us", end="1.5us", time_format="ticks")
    adr, ack, acc = result["signals"]
    assert adr["initial"] == "0x80000000" and adr["changes"] == [[1_250_000, "0x80000004"]]
    assert ack["initial"] == "0" and ack["changes"] == [[1_050_000, "1"], [1_150_000, "0"], [1_350_000, "1"],
                                                       [1_450_000, "0"]]
    assert (ack["rises"], ack["falls"]) == (2, 2)
    assert acc["changes"] == [[1_150_000, "0x00001234"], [1_450_000, "0xdeadd123"]]
    assert result["scan"]["stopped"] == "time_window_end"
    assert result["window"] == {"start": 1_000_000, "end": 1_500_000}


def test_values_limits_each_change_list(vcd: VcdFile) -> None:
    result = vcd.values(["tb.clk"], end="2us", limit=4)
    clk = result["signals"][0]
    assert clk["initial"] == "0" and len(clk["changes"]) == 4 and clk["changes"][0] == ["50 ns", "1"]
    assert clk["change_count"] == 40 and clk["omitted_changes"] == 36 and clk["last_change"] == "2 us"
    assert any("最多列出 4 个变化" in note for note in result["notes"])


def test_unknown_bits_are_rendered_per_nibble(vcd: VcdFile) -> None:
    result = vcd.values(["status", "dangling", "u_ram.wb_dat_o", "pad_data"], start="6us", end="6.3us")
    status, dangling, data, pad = result["signals"]
    assert status["initial"] == "0b101z"  # one floating bit inside a nibble
    assert dangling["initial"] == "z" and dangling["change_count"] == 0
    assert data["initial"] == "0xdeadbeef" and data["changes"] == [["6.15 us", "0xxxxxxx5a"]]
    assert pad["initial"] == "z"


def test_toggles_reports_aliases_once_and_constant_signals(vcd: VcdFile) -> None:
    result = vcd.toggles(["*clk*", "tb.rst"])
    clock = next(row for row in result["changed"] if row["path"] == "tb.clk")
    assert clock["rises"] == 1804 and set(clock["aliases"]) == {"tb.u_ram.clk_i", "tb.u_uart.clk"}
    assert {"path": "tb.u_uart.CLK_HZ", "value": "0x00989680"} in result["never_changed"]
    reset = next(row for row in result["changed"] if row["path"] == "tb.rst")
    assert reset["changes"] == 1 and reset["first_change"] == "250 ns" and reset["final"] == "0"


def test_a_window_from_the_first_timestamp_does_not_count_the_dumped_values(vcd: VcdFile) -> None:
    for end in (None, "10us"):
        whole = vcd.toggles(["*"], end=end, limit=500)
        assert [item["path"] for item in whole["never_changed"]] == [
            "tb.dangling", "tb.status", "tb.u_uart.BAUD", "tb.u_uart.CLK_HZ", "tb.u_uart.DIV"]
        for start in (0, "0", "0ns"):
            windowed = vcd.toggles(["*"], start=start, end=end, limit=500)
            assert windowed["never_changed"] == whole["never_changed"], (start, end)
            assert windowed["changed"] == whole["changed"], (start, end)
    signals = ["tb.rst", "tb.dangling", "tb.wbm_cyc_o"]
    whole_values = vcd.values(signals)["signals"]
    assert vcd.values(signals, start=0)["signals"] == vcd.values(signals, start="0ns")["signals"] == whole_values
    reset = whole_values[0]
    assert (reset["initial"], reset["change_count"], reset["changes"]) == ("1", 1, [["250 ns", "0"]])


# Icarus with $dumpvars called at 100 ns: the parameters are written before the first timestamp.
LATE_DUMP = (
    "$version Icarus Verilog $end\n$timescale 1ps $end\n$scope module tb $end\n"
    "$var parameter 32 ! WIDTH $end\n$var reg 1 \" clk $end\n$var reg 1 # rst $end\n"
    "$var reg 1 $ constant0 $end\n$var reg 8 % counter [7:0] $end\n$upscope $end\n$enddefinitions $end\n"
    "$comment Show the parameter values. $end\n$dumpall\nb1000 !\n$end\n"
    "#100000\n$dumpvars\n1#\n0$\nb0 %\n0\"\n$end\n#105000\n1\"\n#110000\n0\"\n#115000\n1\"\n"
    "#120000\n0\"\n0#\n#125000\nb1 %\n1\"\n"
)


def test_a_late_dumpvars_gives_initial_values_not_changes() -> None:
    vcd = VcdFile(LATE_DUMP)
    for window in ({}, {"start": 0}, {"start": "100ns"}):
        toggles = vcd.toggles(["*"], **window)
        assert toggles["never_changed"] == [
            {"path": "tb.WIDTH", "value": "0x00000008"}, {"path": "tb.constant0", "value": "0"}], window
        moved = {row["path"]: (row["changes"], row["first_change"]) for row in toggles["changed"]}
        assert moved == {"tb.clk": (5, "105 ns"), "tb.rst": (1, "120 ns"), "tb.counter": (1, "125 ns")}, window
        reset, constant, counter = vcd.values(["rst", "constant0", "counter"], **window)["signals"]
        assert (reset["initial"], reset["changes"], reset["change_count"]) == ("1", [["120 ns", "0"]], 1), window
        assert (constant["initial"], constant["changes"], constant["change_count"]) == ("0", [], 0), window
        assert (counter["initial"], counter["changes"]) == ("0x00", [["125 ns", "0x01"]]), window


def test_first_x_finds_the_earliest_known_to_x_transition(vcd: VcdFile) -> None:
    result = vcd.first_x(time_format="ticks")
    became = [(row["path"], row["time"]) for row in result["became_x"]]
    assert became == [
        ("tb.u_ram.wb_dat_o", 6_150_000),
        ("tb.wbm_dat_i", 6_150_000),
        ("tb.acc", 6_250_000),
        ("tb.leds", 6_250_000),
    ]
    assert result["became_x"][0]["previous"] == "0xdeadbeef"
    # The tri-state pad is released, not X.
    assert [(row["path"], row["time"], row["value"]) for row in result["became_z"]] == [
        ("tb.pad_data", 6_750_000, "z")]
    assert [row["path"] for row in result["never_known"]] == ["tb.dangling", "tb.status"]
    # The $dumpoff block writes x for every signal; that is not a real X.
    assert result["x_at_end"] == ["tb.acc", "tb.leds", "tb.u_ram.wb_dat_o", "tb.wbm_dat_i"]
    assert (result["became_x_total"], result["became_z_total"]) == (4, 1)
    assert "最早由已知值变成 X 的是 tb.u_ram.wb_dat_o" in result["notes"][0]
    assert any("高阻 z" in note for note in result["notes"])


# A tri-state SRAM bus released after an access (fully and in one byte), then real X in the CPU.
TRI_STATE = (
    "$timescale 1ps $end\n$scope module tb $end\n$var wire 1 ! clk $end\n"
    "$var wire 32 \" base_ram_data [31:0] $end\n$var wire 16 % ext_ram_data [15:0] $end\n"
    "$scope module cpu $end\n$var reg 32 # pc_reg [31:0] $end\n$var reg 32 $ rf_x1 [31:0] $end\n"
    "$upscope $end\n$upscope $end\n$enddefinitions $end\n"
    "#0\n$dumpvars\n0!\nbz \"\nbz %\nb10000000000000000000000000000000 #\nb0 $\n$end\n"
    "#100\n1!\nb10011 \"\nb1010101010101010 %\n#120\nbz \"\nbzzzzzzzz10101010 %\n"
    "#200\n0!\n#300\n1!\n#400\n0!\n#500\n1!\nbx #\n#600\n0!\n#700\n1!\nbx $\n"
)


def test_first_x_reports_tri_state_releases_apart_from_x() -> None:
    vcd = VcdFile(TRI_STATE)
    result = vcd.first_x(time_format="ticks")
    assert [(row["path"], row["time"], row["value"]) for row in result["became_x"]] == [
        ("tb.cpu.pc_reg", 500, "x"), ("tb.cpu.rf_x1", 700, "x")]
    assert [(row["path"], row["time"], row["value"], row["previous"]) for row in result["became_z"]] == [
        ("tb.base_ram_data", 120, "z", "0x00000013"), ("tb.ext_ram_data", 120, "0xzzaa", "0xaaaa")]
    assert (result["became_x_total"], result["became_z_total"]) == (2, 2)
    assert result["x_at_end"] == ["tb.cpu.pc_reg", "tb.cpu.rf_x1"]
    assert "initialized_from_x" not in result  # the buses start undriven (z), not X
    assert result["notes"][0].startswith("最早由已知值变成 X 的是 tb.cpu.pc_reg（500 ps）")
    assert any("高阻 z" in note and "tb.base_ram_data" in note for note in result["notes"])

    bus, pc = vcd.first_x(["base_ram_data", "pc_reg"])["signals"]
    assert bus["became_x"] is None
    assert bus["became_z"] == {"time": "120 ps", "value": "z", "previous": "0x00000013", "count": 1}
    assert pc["became_x"] == {"time": "500 ps", "value": "x", "previous": "0x80000000", "count": 1}
    assert pc["became_z"] is None


def test_first_x_without_any_x_explains_released_buses_instead() -> None:
    result = VcdFile(TRI_STATE.split("#500")[0]).first_x()
    assert result["became_x"] == [] and result["became_z_total"] == 2
    notes = " ".join(result["notes"])
    assert result["notes"][0].startswith("没有信号由已知值变成 X；最早由已知值变成高阻 Z 的是 tb.base_ram_data（120 ps）")
    assert "X 会沿组合逻辑" not in notes and "三态总线" in notes


def test_first_x_for_selected_signals(vcd: VcdFile) -> None:
    result = vcd.first_x(["acc", "uart_txd"])
    acc, txd = result["signals"]
    assert acc["first_xz"] == {"time": "0", "value": "x"} and acc["first_known"] == "250 ns"
    assert acc["became_x"] == {"time": "6.25 us", "value": "x", "previous": "0xdeadd123", "count": 1}
    assert txd["became_x"] is None and txd["first_known"] == "50 ns" and txd["final"] == "1"
    windowed = vcd.first_x(["acc"], start="7us")
    assert windowed["signals"][0]["first_xz"] == {"time": "7 us", "value": "x"}
    assert windowed["signals"][0]["first_known"] is None


# ---------------------------------------------------------------------------
# Clocked queries
# ---------------------------------------------------------------------------


def test_wishbone_transactions_from_both_sides_of_the_bus(vcd: VcdFile) -> None:
    master = vcd.wishbone("tb.wbm_")
    slave = vcd.wishbone("u_ram")
    assert master["bus"]["perspective"] == "master" and slave["bus"]["perspective"] == "slave"
    assert master["clock"] == "tb.clk" and slave["clock"] == "tb.u_ram.clk_i"
    assert master["bus"]["signals"]["dat_r"] == "tb.wbm_dat_i"
    assert slave["bus"]["signals"]["dat_r"] == "tb.u_ram.wb_dat_o"
    rows = [(row["op"], row["adr"], row["data"], row["latency"], row["status"]) for row in master["transactions"]]
    assert rows == [
        ("W", "0x80000000", "0x00001234", 2, "ack"),
        ("W", "0x80000004", "0xdeadbeef", 2, "ack"),
        ("R", "0x80000000", "0x00001234", 2, "ack"),
        ("R", "0x80000004", "0xdeadbeef", 2, "ack"),
        ("W", "0x80000008", "0x0000005a", 2, "ack"),
        ("R", "0x20000000", None, 41, "aborted"),
        ("R", "0x80000008", "0xxxxxxx5a", 2, "ack"),
        ("W", "0x8000000c", "0x00000001", 2, "ack"),
    ]
    assert [row[:4] for row in rows] == [
        (row["op"], row["adr"], row["data"], row["latency"]) for row in slave["transactions"]
    ]
    assert master["transactions"][0]["start"] == "450 ns" and master["transactions"][0]["sel"] == "0xf"
    assert master["summary"]["aborted"] == 1 and master["summary"]["reads"] == 4
    assert any("cyc/stb 就撤销了" in note for note in master["notes"])


def test_wishbone_without_prefix_lists_candidate_buses(vcd: VcdFile) -> None:
    with pytest.raises(VcdError) as ambiguous:
        vcd.wishbone()
    assert ambiguous.value.code == "ambiguous_bus"
    assert ambiguous.value.candidates == ["tb.wbm_ (master)", "tb.u_ram.wb_ (slave)"]
    with pytest.raises(VcdError) as missing:
        vcd.wishbone("tb.cpu_")
    assert missing.value.code == "bus_not_found"


def test_stuck_request_without_ack(vcd: VcdFile) -> None:
    result = vcd.stuck(prefix="tb.wbm_")
    assert result["request"] == ["tb.wbm_cyc_o", "tb.wbm_stb_o"] and result["response"] == ["tb.wbm_ack_i"]
    assert (result["handshakes"], result["max_latency_cycles"], result["stuck_total"]) == (7, 2, 1)
    stuck = result["stuck"][0]
    assert stuck == {
        "start": "1.95 us",
        "end": "6.05 us",
        "cycles": 41,
        "status": "request_dropped",
        "context": {"tb.wbm_adr_o": "0x20000000", "tb.wbm_we_o": "0", "tb.wbm_sel_o": "0xf"},
        "response_values": {"tb.wbm_ack_i": ["0"]},
    }
    manual = vcd.stuck(["wbm_cyc_o", "wbm_stb_o"], ["wbm_ack_i"], min_cycles=50)
    assert manual["stuck_total"] == 0 and manual["handshakes"] == 7


def test_wishbone_protocol_problems_on_a_synthetic_bus() -> None:
    signals = {"wbm_cyc_o": 1, "wbm_stb_o": 1, "wbm_we_o": 1, "wbm_adr_o": 32, "wbm_dat_o": 32, "wbm_dat_i": 32,
               "wbm_sel_o": 4, "wbm_ack_i": 1}
    steps = {
        1: {"wbm_cyc_o": "1", "wbm_stb_o": "1", "wbm_adr_o": "100000000", "wbm_sel_o": "1111"},
        2: {"wbm_ack_i": "1", "wbm_dat_i": "10001"},
        3: {"wbm_adr_o": "100000100"},  # next request while ack is still high
        4: {"wbm_cyc_o": "0", "wbm_stb_o": "0", "wbm_ack_i": "0"},
        6: {"wbm_cyc_o": "1", "wbm_stb_o": "1", "wbm_we_o": "1", "wbm_adr_o": "1000000000", "wbm_dat_o": "10101011"},
        8: {"wbm_adr_o": "1000000100"},  # address changes while waiting
        9: {"wbm_ack_i": "1"},
        10: {"wbm_cyc_o": "0", "wbm_stb_o": "0", "wbm_we_o": "0", "wbm_ack_i": "0"},
        12: {"wbm_ack_i": "1"},  # ack without a request
        13: {"wbm_ack_i": "0"},
        15: {"wbm_cyc_o": "1", "wbm_stb_o": "1", "wbm_adr_o": "1100000000", "wbm_ack_i": "x"},
    }
    vcd = VcdFile(_clocked_vcd(signals, steps, 20))
    result = vcd.wishbone("wbm_", time_format="ticks")
    rows = [(row["start"], row["op"], row["adr"], row["latency"], row["status"], row.get("flags"))
            for row in result["transactions"]]
    assert rows == [
        (20, "R", "0x00000100", 2, "ack", None),
        (40, "R", "0x00000104", 1, "ack", ["ack_held_over"]),
        (70, "W", "0x00000200", 4, "ack", ["changed_while_waiting"]),
        (160, "R", "0x00000300", 5, "pending", ["ack_unknown"]),
    ]
    assert result["transactions"][0]["data"] == "0x00000011"
    assert result["transactions"][2]["data"] == "0x000000ab"
    summary = result["summary"]
    assert (summary["ack_without_request"], summary["pending"], summary["max_latency_cycles"]) == (1, 1, 4)
    notes = " ".join(result["notes"])
    for fragment in ("连续两个周期", "保持这些信号不变", "没有请求", "ack 是 X/Z", "一直没有收到"):
        assert fragment in notes

    stuck = vcd.stuck(["wbm_cyc_o", "wbm_stb_o"], ["wbm_ack_i"], context=["wbm_adr_o"], min_cycles=3,
                      time_format="ticks")
    assert [(item["start"], item["cycles"], item["status"]) for item in stuck["stuck"]] == [
        (70, 3, "answered_late"),
        (160, 5, "still_waiting"),
    ]
    assert stuck["stuck"][1]["response_values"] == {"tb.wbm_ack_i": ["x"]}
    assert stuck["stuck"][0]["context"] == {"tb.wbm_adr_o": "0x00000200"}
    assert any("X/Z" in note for note in stuck["notes"])


def test_clock_detection_and_errors() -> None:
    vcd = VcdFile(_clocked_vcd({"req": 1, "ack": 1}, {}, 3))
    assert vcd.find_clock().path == "tb.clk"
    with pytest.raises(VcdError) as wide:
        VcdFile(_clocked_vcd({"bus": 8}, {}, 2)).find_clock("bus")
    assert wide.value.code == "invalid_clock"
    no_clock = VcdFile("$scope module t $end $var wire 1 ! req $end $upscope $end $enddefinitions $end\n#0\n0!\n")
    with pytest.raises(VcdError) as missing:
        no_clock.find_clock()
    assert missing.value.code == "clock_not_found"


def test_uart_decodes_bytes_and_estimates_the_baud_rate(vcd: VcdFile) -> None:
    result = vcd.uart("uart_txd")
    assert result["text"] == "OK"
    assert [frame["byte"] for frame in result["frames"]] == ["0x4f", "0x4b"]
    assert result["frames"][0]["time"] == "6.95 us"
    assert result["bit_time"] == "8.6 us"
    assert result["estimated_baud"] == 116279.1 and result["nearest_standard_baud"] == 115200
    assert result["error_percent"] == 0.94 and result["frame_errors"] == 0
    assert any("一开始是 x" in note for note in result["notes"])


def test_uart_with_a_mismatched_expected_baud(vcd: VcdFile) -> None:
    result = vcd.uart("uart_txd", baud=9600)
    assert result["text"] == "OK"
    assert any("与期望的 9600 不符" in note for note in result["notes"])
    partial = vcd.uart("uart_txd", start="20us", end="100us")
    assert partial["frames"] == [] and any("没有完整的 UART 帧" in note for note in partial["notes"])
    with pytest.raises(VcdError) as wide:
        vcd.uart("wbm_adr_o")
    assert wide.value.code == "invalid_signal"


def test_uart_on_an_idle_line_explains_missing_activity() -> None:
    vcd = VcdFile(_clocked_vcd({"txd": 1}, {1: {"txd": "1"}}, 4))
    result = vcd.uart("txd")
    assert result["frames"] == [] and "bit_time" not in result
    assert any("没有足够的跳变" in note for note in result["notes"])


# ---------------------------------------------------------------------------
# Robustness and bounds
# ---------------------------------------------------------------------------

XSIM_STYLE = (
    "$date\r\n  Tue Dec  1 10:00:00 2026\r\n$end\r\n$version\r\n  Vivado Simulator 2019.2\r\n$end\r\n"
    "$timescale\r\n  1 ns\r\n$end\r\n"
    "$scope module lab_tb $end\r\n$var reg 1 ! clk_50M $end\r\n$var wire 8 \" leds [7:0] $end\r\n"
    "$var real 64 # vref $end\r\n$var event 1 $ tick $end\r\n$attrbegin misc 07 lab_tb.leds 1 $end\r\n"
    "$scope module dut $end\r\n$var wire 1 % led_bit[3] $end\r\n$var wire 4 & state[3:0] $end\r\n"
    "$upscope $end\r\n$upscope $end\r\n$enddefinitions $end\r\n"
    "#0\r\n$dumpvars\r\n0! b1 \" r0.5 # U% bX10 &\r\n$end\r\n"
    "$comment free text #999 1! b111 \" $end\r\n"
    "#10 1! b10 \" r1.25 # 1%\r\n#20 0! bz \" H% b1010 &\r\n"
    "$dumpoff\r\nx! bx \" x% bx &\r\n$end\r\n#30\r\n$dumpon\r\n1! b11 \" 0% b1 &\r\n$end\r\n"
)


def test_xsim_style_text_with_crlf_reals_and_shared_lines() -> None:
    vcd = VcdFile(XSIM_STYLE)
    assert vcd.summary()["timescale"] == "1ns" and vcd.timescale_fs == 1_000_000
    assert vcd.resolve("led_bit[3]").path == "lab_tb.dut.led_bit[3]"
    state = vcd.resolve("dut.state")
    assert (state.name, state.range, state.width) == ("state", "[3:0]", 4)
    result = vcd.values(["leds", "vref", "led_bit[3]", "state"], time_format="ticks")
    leds, vref, bit, state_values = result["signals"]
    assert leds["initial"] == "0x01" and leds["changes"] == [[10, "0x02"], [20, "z"], [30, "0x03"]]
    assert vref["initial"] == "0.5" and vref["changes"] == [[10, "1.25"]]
    assert bit["initial"] == "x" and bit["changes"] == [[10, "1"], [30, "0"]]  # H at 20 is a weak 1
    assert state_values["initial"] == "0bxx10" and state_values["changes"][0] == [20, "0xa"]
    assert result["scan"]["dumpoff"] == [[20, 30]]
    assert vcd.parse_time("1.5us") == 1500


def test_truncated_input_drops_the_partial_line_and_says_so() -> None:
    data = FIXTURE.read_bytes()
    cut = data[: len(data) // 2]
    assert not cut.endswith(b"\n")
    vcd = VcdFile(cut, truncated=True)
    result = vcd.time_range(time_format="ticks")
    assert result["scan"]["input_truncated"] is True
    assert 0 < result["end"] < 182_350_000
    assert any("只读取了 VCD 文件的前一部分" in note for note in result["notes"])
    with pytest.raises(VcdError) as header_cut:
        VcdFile(data[:300], truncated=True)
    assert header_cut.value.code == "not_vcd"


def test_max_changes_bounds_the_scan(vcd: VcdFile) -> None:
    result = vcd.values(["acc"], max_changes=500, time_format="ticks")
    assert result["scan"]["stopped"] == "max_changes"
    assert result["scan"]["scanned_until"] < 182_350_000
    assert any("为控制耗时" in note for note in result["notes"])


def test_damaged_vector_values_are_shown_as_unknown_bits() -> None:
    # Bytes overwritten in a VCD that was still being written.
    vcd = VcdFile(
        b"$timescale 1ns $end\n$scope module tb $end\n$var wire 1 ! clk $end\n$var wire 8 # data [7:0] $end\n"
        b"$upscope $end\n$enddefinitions $end\n#0\n$dumpvars\n0!\nb00000000 #\n$end\n"
        b"#10\n1!\nb1010\x0001 #\n#20\n0!\nb1111q000 #\n"
    )
    data = vcd.values(["data"], time_format="ticks")["signals"][0]
    assert data["changes"] == [[10, "0b01010x01"], [20, "0b1111x000"]]
    assert vcd.toggles(["data"])["changed"][0]["final"] == "0b1111x000"
    assert vcd.first_x(["data"])["signals"][0]["final"] == "0b1111x000"


def test_damaged_header_numbers_stay_bounded() -> None:
    digits = "9" * 100_000  # more digits than int() converts, or than a timescale can have
    vcd = VcdFile(
        f"$timescale {digits} ns $end\n$scope module tb $end\n$var wire 2000000000 ! data $end\n"
        f"$var wire 8 \" bus[{digits}:0] $end\n$upscope $end\n$enddefinitions $end\n#0\nb1 !\nb1 \"\n"
    )
    assert vcd.timescale_fs is None
    assert vcd.resolve("data").width <= 4096  # one short value must not expand to gigabytes
    assert len(vcd.values(["data"])["signals"][0]["initial"]) <= 2 + 4096 // 4
    assert vcd.values([f"bus[{digits}:0]"])["signals"][0]["initial"] == "0x01"


def test_large_generated_dump_stays_bounded() -> None:
    parts = ["$timescale 1ns $end $scope module tb $end $var wire 1 ! clk $end $var wire 16 \" cnt [15:0] $end",
             "$upscope $end $enddefinitions $end", "#0", "0!", "b0 \""]
    for cycle in range(1, 20_001):
        parts += [f"#{cycle * 10}", "1!", f"b{cycle & 0xffff:b} \"", f"#{cycle * 10 + 5}", "0!"]
    vcd = VcdFile("\n".join(parts) + "\n")
    windowed = vcd.values(["cnt"], start="100us", end="101us", time_format="ticks")
    # ``initial`` is the value just before the window; the change at exactly 100 us is listed.
    assert windowed["signals"][0]["initial"] == "0x270f"
    assert windowed["signals"][0]["changes"][0] == [100_000, "0x2710"]
    assert windowed["signals"][0]["change_count"] == 101
    assert windowed["scan"]["scanned_until"] == 101_000 and windowed["scan"]["stopped"] == "time_window_end"
    toggles = vcd.toggles(["clk"])
    assert toggles["changed"][0]["rises"] == 20_000


def test_sources_paths_iterables_and_non_vcd_input(tmp_path: Path) -> None:
    from_path = VcdFile(FIXTURE)
    assert from_path.uart("uart_txd")["text"] == "OK"
    assert from_path.uart("uart_txd")["text"] == "OK"  # paths can be scanned again
    lines = iter(XSIM_STYLE.splitlines(keepends=True))
    one_shot = VcdFile(lines)
    assert one_shot.values(["leds"])["signals"][0]["change_count"] == 3
    with pytest.raises(VcdError) as consumed:
        one_shot.values(["leds"])
    assert consumed.value.code == "consumed"
    wdb = tmp_path / "dump.wdb"
    wdb.write_bytes(b"\x00\x01WDB binary waveform" * 20)
    with pytest.raises(VcdError) as not_vcd:
        VcdFile(wdb)
    assert not_vcd.value.code == "not_vcd"
    with pytest.raises(VcdError) as empty:
        VcdFile("$timescale 1ns $end $enddefinitions $end\n")
    assert empty.value.code == "no_signals"
