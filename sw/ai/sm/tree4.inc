; Only warp zero runs this after all four partials are visible.
; Lanes 0 and 1 combine adjacent pairs, then lane 0 combines their results.
    slli r22, r10, 3
    setp.ltu p1, r10, r26
    @p1 ld.s r17, 0(r22)
    @p1 ld.s r18, 4(r22)
    @p1 TREE_OP r17, r17, r18
    shfl.down r18, r17, r27
    @p3 TREE_OP r17, r17, r18
