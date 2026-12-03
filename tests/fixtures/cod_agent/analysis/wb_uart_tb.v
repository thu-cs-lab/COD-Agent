// Waveform source for the COD-Agent VCD analyser tests (wb_uart_icarus.vcd).
// Original code written for these tests; it is not course material.
//
// Regenerate in a scratch directory, then copy the VCD next to this file:
//   iverilog -g2012 -o wb_uart_tb.vvp <repo>/tests/fixtures/cod_agent/analysis/wb_uart_tb.v
//   vvp wb_uart_tb.vvp            (writes wb_uart_icarus.vcd in the current directory)
//
// What the waveform contains (times in the 1 ps VCD unit, clock period 100 ns):
//   * a 10 MHz clock tb.clk and an active-high reset released after three cycles;
//   * classic Wishbone transactions from the testbench master (tb.wbm_*) to a
//     registered-ack RAM (tb.u_ram.wb_*): writes, reads, a byte-enable write that
//     leaves the upper bytes of a word unknown, and one read of an unmapped
//     address that never gets an ack (the master gives up after 40 waiting cycles);
//   * tb.acc, known from reset, turns X after reading that partially written word;
//   * tb.pad_data is a tri-state bus (Z while released); tb.dangling is never driven,
//     so tb.status = {3'b101, dangling} has one floating bit;
//   * tb.uart_txd sends "OK" at 115200 baud with an integer divider of 86 (8.6 us/bit);
//   * a $dumpoff/$dumpon gap after the UART bytes, followed by one more write.
`timescale 1ns / 1ps

module toy_ram (
    input  wire        clk_i,
    input  wire        rst_i,
    input  wire        wb_cyc_i,
    input  wire        wb_stb_i,
    input  wire        wb_we_i,
    input  wire [31:0] wb_adr_i,
    input  wire [31:0] wb_dat_i,
    input  wire [3:0]  wb_sel_i,
    output reg  [31:0] wb_dat_o,
    output reg         wb_ack_o
);
    reg [31:0] mem [0:15];
    wire hit = wb_cyc_i && wb_stb_i && (wb_adr_i[31:28] == 4'h8);  // only 0x8xxx_xxxx is backed
    integer i;

    always @(posedge clk_i) begin
        if (rst_i) begin
            wb_ack_o <= 1'b0;
        end else if (hit && !wb_ack_o) begin
            wb_ack_o <= 1'b1;
            if (wb_we_i) begin
                for (i = 0; i < 4; i = i + 1)
                    if (wb_sel_i[i]) mem[wb_adr_i[5:2]][8*i +: 8] <= wb_dat_i[8*i +: 8];
            end else begin
                wb_dat_o <= mem[wb_adr_i[5:2]];
            end
        end else begin
            wb_ack_o <= 1'b0;
        end
    end
endmodule

module uart_tx #(
    parameter integer CLK_HZ = 10_000_000,
    parameter integer BAUD   = 115_200
) (
    input  wire       clk,
    input  wire       rst,
    input  wire       start,
    input  wire [7:0] data,
    output reg        txd,
    output wire       busy
);
    localparam integer DIV = CLK_HZ / BAUD;  // 86 cycles per bit
    reg [8:0]  shifter;
    reg [3:0]  bits_left;
    reg [15:0] count;
    assign busy = (bits_left != 4'd0);

    always @(posedge clk) begin
        if (rst) begin
            txd <= 1'b1;
            bits_left <= 4'd0;
            count <= 16'd0;
        end else if (bits_left == 4'd0) begin
            if (start) begin
                txd <= 1'b0;                 // start bit
                shifter <= {1'b1, data};     // stop bit and data, LSB first
                bits_left <= 4'd10;
                count <= 16'd0;
            end
        end else if (count == DIV - 1) begin
            count <= 16'd0;
            bits_left <= bits_left - 4'd1;
            if (bits_left != 4'd1) begin
                txd <= shifter[0];
                shifter <= {1'b1, shifter[8:1]};
            end else begin
                txd <= 1'b1;
            end
        end else begin
            count <= count + 16'd1;
        end
    end
endmodule

module tb;
    reg clk = 1'b0;
    reg rst = 1'b1;
    always #50 clk = ~clk;

    reg         wbm_cyc_o, wbm_stb_o, wbm_we_o;
    reg  [31:0] wbm_adr_o, wbm_dat_o;
    reg  [3:0]  wbm_sel_o;
    wire [31:0] wbm_dat_i;
    wire        wbm_ack_i;

    toy_ram u_ram (
        .clk_i(clk), .rst_i(rst),
        .wb_cyc_i(wbm_cyc_o), .wb_stb_i(wbm_stb_o), .wb_we_i(wbm_we_o),
        .wb_adr_i(wbm_adr_o), .wb_dat_i(wbm_dat_o), .wb_sel_i(wbm_sel_o),
        .wb_dat_o(wbm_dat_i), .wb_ack_o(wbm_ack_i)
    );

    reg  [31:0] acc;
    wire [15:0] leds = acc[15:0];
    reg         pad_oe;
    reg  [7:0]  pad_out;
    wire [7:0]  pad_data = pad_oe ? pad_out : 8'bz;
    wire        dangling;                       // no driver: Z for the whole run
    wire [3:0]  status = {3'b101, dangling};    // one floating bit inside a known vector

    reg        tx_start;
    reg  [7:0] tx_data;
    wire       uart_txd;
    wire       tx_busy;
    uart_tx u_uart (
        .clk(clk), .rst(rst), .start(tx_start), .data(tx_data), .txd(uart_txd), .busy(tx_busy)
    );

    task automatic wb_cycle(input we, input [31:0] adr, input [31:0] dat, input [3:0] sel);
        integer waited;
        begin
            @(posedge clk);
            wbm_cyc_o <= 1'b1;
            wbm_stb_o <= 1'b1;
            wbm_we_o  <= we;
            wbm_adr_o <= adr;
            wbm_dat_o <= dat;
            wbm_sel_o <= sel;
            waited = 0;
            @(posedge clk);
            while (!wbm_ack_i && waited < 40) begin
                waited = waited + 1;
                @(posedge clk);
            end
            if (wbm_ack_i && !we) acc <= acc + wbm_dat_i;
            wbm_cyc_o <= 1'b0;
            wbm_stb_o <= 1'b0;
            wbm_we_o  <= 1'b0;
        end
    endtask

    task automatic send_byte(input [7:0] value);
        begin
            @(posedge clk);
            tx_data  <= value;
            tx_start <= 1'b1;
            @(posedge clk);
            tx_start <= 1'b0;
            @(posedge clk);
            while (tx_busy) @(posedge clk);
        end
    endtask

    initial begin
        $dumpfile("wb_uart_icarus.vcd");
        $dumpvars(0, tb);
        wbm_cyc_o = 1'b0;
        wbm_stb_o = 1'b0;
        wbm_we_o  = 1'b0;
        wbm_adr_o = 32'h0;
        wbm_dat_o = 32'h0;
        wbm_sel_o = 4'h0;
        pad_oe    = 1'b0;
        pad_out   = 8'h00;
        tx_start  = 1'b0;
        tx_data   = 8'h00;
        repeat (3) @(posedge clk);
        rst <= 1'b0;
        acc <= 32'h0;

        wb_cycle(1'b1, 32'h8000_0000, 32'h0000_1234, 4'hf);
        wb_cycle(1'b1, 32'h8000_0004, 32'hdead_beef, 4'hf);
        wb_cycle(1'b0, 32'h8000_0000, 32'h0, 4'hf);
        wb_cycle(1'b0, 32'h8000_0004, 32'h0, 4'hf);
        wb_cycle(1'b1, 32'h8000_0008, 32'h0000_005a, 4'h1);
        wb_cycle(1'b0, 32'h2000_0000, 32'h0, 4'hf);   // unmapped: no ack
        wb_cycle(1'b0, 32'h8000_0008, 32'h0, 4'hf);   // upper bytes never written

        @(posedge clk);
        pad_oe  <= 1'b1;
        pad_out <= 8'ha5;
        repeat (4) @(posedge clk);
        pad_oe  <= 1'b0;

        send_byte("O");
        send_byte("K");

        repeat (5) @(posedge clk);
        $dumpoff;
        #2000;
        $dumpon;
        wb_cycle(1'b1, 32'h8000_000c, 32'h0000_0001, 4'hf);
        repeat (3) @(posedge clk);
        $finish;
    end
endmodule
