; Lane 0 (p3) sums one group in strict left-to-right FP32 order.
; The caller broadcasts once, after the entire reduction.
; r21 is the shared byte address, r20 the running sum.
ld.s r22, 0(r21)
@p3 fadd r20, r20, r22
ld.s r22, 4(r21)
@p3 fadd r20, r20, r22
ld.s r22, 8(r21)
@p3 fadd r20, r20, r22
ld.s r22, 12(r21)
@p3 fadd r20, r20, r22
ld.s r22, 16(r21)
@p3 fadd r20, r20, r22
ld.s r22, 20(r21)
@p3 fadd r20, r20, r22
ld.s r22, 24(r21)
@p3 fadd r20, r20, r22
ld.s r22, 28(r21)
@p3 fadd r20, r20, r22
