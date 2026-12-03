// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 COD-Agent authors.
//
// COD-Agent simulation shim -- diagnostic use only, never part of a lab
// submission.  It replaces the Vivado Clocking Wizard IP "pll_example" of the
// thinpad_top template so Icarus Verilog and Verilator can elaborate the
// unmodified lab sources.  Results are not XSim results; confirm in Vivado.
//
// Defaults follow pll_example.xci of the lab-2024 template: clk_in1 50 MHz,
// clk_out1 10 MHz, clk_out2 20 MHz, active-high reset and a locked output.
// COD-Agent regenerates this file from the student's .xci when it differs.
//
// The output clocks run freely.  locked goes low while reset is high and rises
// after LOCK_NS of clk_in1 cycles once reset is released, which mimics the
// roughly 2 us lock time of the vendor MMCM model in XSim (course FAQ 2023).
// Override the lock time at run time with the plusarg +cod_pll_lock_ns=<ns>.
`timescale 1ns / 1ps
module pll_example #(
    parameter real    CLK_IN1_MHZ  = 50.0,
    parameter real    CLK_OUT1_MHZ = 10.0,
    parameter real    CLK_OUT2_MHZ = 20.0,
    parameter integer LOCK_NS      = 2000
) (
    input  wire clk_in1,
    input  wire reset,
    output reg  clk_out1 = 1'b0,
    output reg  clk_out2 = 1'b0,
    output reg  locked = 1'b0
);
  localparam real HALF_PERIOD1_NS = 500.0 / CLK_OUT1_MHZ;
  localparam real HALF_PERIOD2_NS = 500.0 / CLK_OUT2_MHZ;

  always #(HALF_PERIOD1_NS) clk_out1 = ~clk_out1;
  always #(HALF_PERIOD2_NS) clk_out2 = ~clk_out2;

  integer lock_ns = LOCK_NS;
  integer lock_cycles = 0;
  integer cycles_since_reset = 0;
  wire in_reset = (reset === 1'b1);

  initial begin
    if (!$value$plusargs("cod_pll_lock_ns=%d", lock_ns)) lock_ns = LOCK_NS;
    lock_cycles = (lock_ns * CLK_IN1_MHZ) / 1000.0;
  end

  always @(posedge clk_in1 or posedge in_reset) begin
    if (in_reset) begin
      cycles_since_reset <= 0;
      locked <= 1'b0;
    end else if (cycles_since_reset < lock_cycles) begin
      cycles_since_reset <= cycles_since_reset + 1;
    end else begin
      locked <= 1'b1;
    end
  end
endmodule
