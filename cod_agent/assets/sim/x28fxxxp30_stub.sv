// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 COD-Agent authors.
//
// COD-Agent simulation shim -- diagnostic use only, never part of a lab
// submission.  It stands in for the x28fxxxp30 parallel Flash model that the
// thinpad_top CPU testbench (sim_1/new/tb.sv) instantiates, because the vendor
// model does not compile in Icarus Verilog or Verilator.  Only the port list
// is kept: the stub never drives DQ (reads see high impedance), ignores
// writes and FILENAME_MEM, and keeps WAIT released.  Simulate in Vivado when
// the design under test really uses the Flash.
`timescale 1ns / 1ps
module x28fxxxp30 (
    A, DQ, W_N, G_N, E_N, L_N, K, WAIT, WP_N, RP_N, VDD, VDDQ, VPP, Info
);
  parameter FILENAME_MEM = "";

  input  [21:0] A;
  inout  [15:0] DQ;
  input         W_N;
  input         G_N;
  input         E_N;
  input         L_N;
  input         K;
  output        WAIT;
  input         WP_N;
  input         RP_N;
  input  [35:0] VDD;
  input  [35:0] VDDQ;
  input  [35:0] VPP;
  input         Info;

  assign WAIT = 1'bz;

  initial $display("[cod-agent] x28fxxxp30 is a COD-Agent stub: Flash reads return high-Z");
endmodule
