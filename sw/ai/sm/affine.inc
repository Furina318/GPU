    add r15, r3, r12
    add r16, r4, r12
    ld.g r17, 0(r15)
    ld.g r18, 0(r16)
    ld.s r13, 32(r12)
    fmul r13, r13, r14
    fmul r13, r13, r17
    fadd r13, r13, r18
