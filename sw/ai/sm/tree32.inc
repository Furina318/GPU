; Fold four strips of eight FP32 values using TREE_OP = fadd or fmax.
; All lanes read the previous stage before just the lower half updates.
    TREE_OP r13, r13, r14
    TREE_OP r15, r15, r16
    TREE_OP r13, r13, r15
    shfl.down r17, r13, r25
    setp.ltu p1, r10, r25
    @p1 TREE_OP r13, r13, r17
    shfl.down r17, r13, r26
    setp.ltu p1, r10, r26
    @p1 TREE_OP r13, r13, r17
    shfl.down r17, r13, r27
    @p3 TREE_OP r13, r13, r17
    slli r22, r12, 2
    @p3 st.s 0(r22), r13
