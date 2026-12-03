    .option norelax
    .text
    .globl _start
_start:
    # ---- RV32I: U/J/I/B/S/R ----
    lui a0, 0x12345
    lui t1, 0xfffff
    lui sp, 0x80
    auipc a1, 0x1
    auipc gp, 0xfffff
    auipc t0, 0
back1:
    jal ra, fwd1
    jal zero, back1
    jal s1, fwd2
    jalr ra, 0(a0)
    jalr zero, -4(t0)
    jalr zero, 0(ra)
    jalr t1, 2047(s2)
    jalr ra, -2048(a5)
    beq t1, t2, fwd1
    bne a0, zero, back1
    blt s0, s1, fwd2
    bge a2, a3, back1
    bltu t4, t5, fwd1
    bgeu zero, a1, fwd2
    beq zero, a1, fwd1
    bge zero, a1, fwd1
    blt zero, a1, fwd1
    bge a1, zero, fwd1
    blt a1, zero, fwd1
    blt a1, zero, back1
fwd1:
    lb a0, -1(sp)
    lh a1, 2(s0)
    lw a2, 2047(gp)
    lbu a3, -2048(tp)
    lhu a4, 0(t6)
    sb a5, -1(sp)
    sh a6, 6(s11)
    sw a7, 2044(s10)
    sw t1, 0(gp)
    sw zero, -4(a0)
fwd2:
    addi zero, zero, 0
    addi a0, zero, 5
    addi a1, a2, -2048
    addi sp, sp, -16
    addi t0, t1, 0
    slti s2, s3, -1
    sltiu s4, s5, 1
    sltiu a0, a1, 7
    xori a0, a1, -1
    xori s6, s7, 0x7ff
    ori t3, t4, 0x555
    andi t5, t6, 255
    andi a0, a0, 1
    slli a0, a1, 3
    slli t0, t0, 31
    srli s8, s9, 1
    srai s10, s11, 30
    add a0, a1, a2
    sub a3, a4, a5
    sub a0, zero, a1
    sll t0, t1, t2
    slt s0, s1, s2
    slt a0, a1, zero
    slt a0, zero, a1
    sltu a0, zero, a1
    sltu s3, s4, s5
    xor a6, a7, s6
    srl s7, s8, s9
    sra s10, s11, t3
    or t4, t5, t6
    and ra, sp, gp
    fence iorw, iorw
    fence rw, rw
    fence r, r
    fence w, w
    fence i, o
    fence.tso
    fence.i
    ecall
    ebreak
    # ---- Zicsr ----
    csrrw zero, mtvec, s0
    csrrw a0, mscratch, a0
    csrrs a0, mstatus, zero
    csrrs t0, mie, t1
    csrrc zero, mip, t2
    csrrc a1, mepc, zero
    csrrwi zero, mstatus, 8
    csrrsi a2, mie, 0x1f
    csrrci zero, mstatus, 8
    csrrs a3, mcause, zero
    csrrs a4, mtval, zero
    csrrw zero, satp, a5
    csrrs a6, satp, zero
    csrrs a7, mhartid, zero
    csrrs s0, cycle, zero
    csrrs s1, time, zero
    csrrs s2, instret, zero
    csrrs s3, cycleh, zero
    csrrs s4, timeh, zero
    csrrs s5, instreth, zero
    csrrw zero, sstatus, t0
    csrrw zero, sepc, t1
    csrrs t2, scause, zero
    csrrw zero, stvec, t3
    csrrw t4, sscratch, t4
    csrrs t5, stval, zero
    csrrs t6, sip, zero
    csrrw zero, sie, a0
    csrrw zero, medeleg, a1
    csrrw zero, mideleg, a2
    csrrs a3, misa, zero
    csrrw zero, pmpcfg0, a4
    csrrw zero, pmpaddr0, a5
    csrrs a6, mcycle, zero
    csrrs a7, minstret, zero
    csrrs s0, mvendorid, zero
    csrrs s1, marchid, zero
    csrrs s2, mimpid, zero
    csrrw zero, mcounteren, s3
    csrrw zero, scounteren, s4
    csrrs s5, 0x7c0, zero
    csrrs s6, fflags, zero
    csrrs s7, frm, zero
    csrrs s8, fcsr, zero
    csrrs s9, mstatush, zero
    # ---- privileged ----
    mret
    sret
    wfi
    sfence.vma zero, zero
    sfence.vma a0, zero
    sfence.vma a0, a1
    # ---- M ----
    mul a0, a1, a2
    mulh a3, a4, a5
    mulhsu a6, a7, s2
    mulhu s3, s4, s5
    div t0, t1, t2
    divu t3, t4, t5
    rem t6, s6, s7
    remu s8, s9, s10
    # ---- Zba ----
    sh1add a0, a1, a2
    sh2add a3, a4, a5
    sh3add t0, t1, t2
    # ---- Zbb ----
    andn t1, t1, t2
    orn a0, a1, a2
    xnor s0, s1, s2
    clz t1, t1
    ctz a0, a1
    cpop t1, t1
    max a0, a1, a2
    maxu a3, a4, a5
    min t1, t1, t2
    minu t1, t1, t2
    sext.b a0, a1
    sext.h a2, a3
    zext.h a4, a5
    rol a0, a1, a2
    ror a3, a4, a5
    rori a6, a7, 7
    rori t0, t1, 31
    orc.b s0, s1
    rev8 s2, s3
    # ---- Zbc ----
    clmul a0, a1, a2
    clmulh a3, a4, a5
    clmulr a6, a7, s2
    # ---- Zbs ----
    bclr t1, t1, t2
    bclri a0, a1, 31
    bext a2, a3, a4
    bexti a5, a6, 3
    binv a7, s2, s3
    binvi s4, s5, 0
    bset t1, t1, t2
    bseti s6, s7, 16
    # ---- Zbkb / Zbkx ----
    pack t1, t1, t2
    packh a0, a1, a2
    brev8 a3, a4
    zip a5, a6
    unzip a7, s2
    xperm4 s3, s4, s5
    xperm8 s6, s7, s8
    # ---- misc aliases ----
    addi a0, a1, 0
    xori a0, a1, -1
    sub a0, zero, a1
    sltiu a0, a1, 1
    jal ra, _start
    jalr ra, 0(t0)
    jalr zero, 0(t0)
    andi a0, a1, 255
    csrrs a0, fflags, zero
end:
    jal zero, end
