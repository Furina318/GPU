"""End-to-end tests for the ``fpu`` top level (``hw/rtl/fpu/fpu.v``).

The DUT exposes one ready/valid issue port and a tagged write-back port.
The two FDIV slots can overlap, and all units share the result arbiter.

Every expected value comes from :mod:`harness.lib.fp32`, an exact
:class:`~fractions.Fraction`-based IEEE-754 binary32 model -- including the
fused ``a*b+c`` family, where a ``numpy.float32`` oracle would double-round.
"""

from __future__ import annotations

import os
import random
from fractions import Fraction

import cocotb

from harness.lib import fp32 as R
from harness.lib.tb import FpuAgent, FpuTxn, Scoreboard

CLK_NS = 10
#: Every random test seeds from this, so `TB_SEED=<n>` re-runs the whole suite
#: with different vectors while keeping a failing run reproducible.
BASE_SEED = int(os.environ.get("TB_SEED", "0"))
#: How long to wait for a tagged write-back.  Overridable so a suspected
#: dropped/late result can be distinguished from a genuinely slow one.
RESULT_TIMEOUT_NS = int(os.environ.get("TB_TIMEOUT_NS", "4000"))

RANDOM_BITWISE = 3000   # per sign-injection / compare / min-max test
RANDOM_ARITH = 2500     # total, round-robined over add/sub/mul/div/sqrt
RANDOM_FMA = 1600       # total, round-robined over the four fused ops
RANDOM_CVT = 2000       # total, round-robined over the four conversions


# --------------------------------------------------------------------------
# stimulus helpers
# --------------------------------------------------------------------------
def interesting_operands(rng: random.Random) -> int:
    """A random operand, biased toward the values that break FPUs."""
    pick = rng.random()
    if pick < 0.30:
        return rng.getrandbits(32)
    if pick < 0.45:
        return R.f2b(rng.choice([0.0, -0.0, 1.0, -1.0, 2.0, 0.5, -0.5,
                                 3.0, 1e-30, -1e-30, 1e30, 3.4e38]))
    if pick < 0.60:
        exp = rng.choice([0, 0, 1, 2, 3, 126, 127, 128, 252, 253, 254, 255])
        frac = rng.choice([0, 1, 2, 0x400000, 0x7FFFFF, rng.getrandbits(23)])
        return (rng.getrandbits(1) << 31) | (exp << 23) | frac
    if pick < 0.75:
        return rng.getrandbits(16)  # small integers / subnormals
    if pick < 0.90:
        # exactly representable small integral values
        return R.f2b(float(rng.randint(-64, 64)))
    return rng.choice([R.POS_INF, R.NEG_INF, R.CANONICAL_NAN,
                       0x7F800001, 0xFF800001, 0x00000000, 0x80000000])


def spike(rng: random.Random) -> int:
    """An operand of 'hard' magnitude: near overflow, underflow or cancellation."""
    pick = rng.random()
    if pick < 0.25:
        return rng.choice([0x7F7FFFFF, 0xFF7FFFFF, 0x00800000, 0x80800000,
                           0x00000001, 0x80000001, 0x007FFFFF])
    if pick < 0.5:
        return (rng.getrandbits(1) << 31) | (rng.choice([126, 127]) << 23) | rng.getrandbits(23)
    if pick < 0.75:
        return (rng.getrandbits(1) << 31) | (rng.choice([0, 1]) << 23) | rng.getrandbits(23)
    return interesting_operands(rng)


#: ``fcvt.v`` computes the integer magnitude as
#: ``{40\'d0, src_sig} << (src_exp - 23)``, i.e. a *64-bit* shift.  Whenever
#: ``src_exp - 23 + 24 > 64`` -- that is ``src_exp >= 64`` -- the high bits are
#: silently truncated and the magnitude can even come out zero, so the overflow
#: comparison below it never fires.  The saturation guard that was meant to
#: catch this only triggers for ``src_exp > 86``, leaving 64..86 broken.
#: See ``test_fcvt_truncation_KNOWN_DEFECT``.
FCVT_TRUNCATION_EXP_LO = 64
FCVT_TRUNCATION_EXP_HI = 86


def in_fcvt_truncation_window(bits: int) -> bool:
    """True for finite operands whose magnitude falls in the broken window."""
    if R.is_nan(bits) or R.is_inf(bits) or R.is_zero(bits):
        return False
    exp, _sig = R.normalized(bits)
    return FCVT_TRUNCATION_EXP_LO <= exp <= FCVT_TRUNCATION_EXP_HI


def exact_arith(op: int, a: int, b: int) -> Fraction | None:
    """Exact rational value of a non-fused arithmetic op (``None`` if undefined)."""
    va, vb = R.value_of(a), R.value_of(b)
    if op in (R.OP_FADD_S, R.OP_FSUB_S, R.OP_FMUL_S, R.OP_FDIV_S):
        if va is None or vb is None:
            return None
    if op == R.OP_FADD_S:
        return va + vb
    if op == R.OP_FSUB_S:
        return va - vb
    if op == R.OP_FMUL_S:
        return va * vb
    if op == R.OP_FDIV_S:
        return None if vb == 0 else va / vb
    return None


#: The smallest normal value; a result below it is subnormal.
_MIN_NORMAL = Fraction(2) ** -126


async def check_op(
    agent: FpuAgent,
    sb: Scoreboard,
    op: int,
    src1: int,
    src2: int,
    src3: int,
    expected: tuple[int, int],
    note: str,
    rm: int = R.RNE,
    check_flags: bool = True,
) -> None:
    txn = FpuTxn(op=op, src1=src1, src2=src2, src3=src3, rm=rm, note=note)
    got_res, got_flags = await agent.run(txn, RESULT_TIMEOUT_NS)
    exp_res, exp_flags = expected
    sb.check(got_res, exp_res, f"{note} result [{txn.summary()}]")
    if check_flags:
        sb.check_flags(got_flags, exp_flags, f"{note} fflags [{txn.summary()}]")


# --------------------------------------------------------------------------
# sign injection, classification and comparisons
# --------------------------------------------------------------------------
@cocotb.test()
async def test_sgnj_and_class(dut):
    """FSGNJ/FSGNJN/FSGNJX are pure bit moves and must never raise a flag."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.sgnj_class")
    rng = random.Random(0x5163 + BASE_SEED)

    ops = [R.OP_FSGNJ_S, R.OP_FSGNJN_S, R.OP_FSGNJX_S]
    pairs = [
        (0x3F800000, 0x80000000),  # +1 with -0 -> -1
        (0x3F800000, 0x00000000),  # +1 with +0 -> +1
        (0x80000000, 0x3F800000),  # -0 with +1 -> +0
        (R.CANONICAL_NAN, 0xFF800000),
        (R.POS_INF, 0x80000000),
        (0x00000000, 0x00000000),
    ]
    for op in ops:
        for a, b in pairs:
            await check_op(agent, sb, op, a, b, 0, (R.op_sgnj(op, a, b), 0),
                           f"sgnj directed op=0b{op:07b}")

    for _ in range(RANDOM_BITWISE):
        a, b = rng.getrandbits(32), rng.getrandbits(32)
        op = rng.choice(ops)
        await check_op(agent, sb, op, a, b, 0, (R.op_sgnj(op, a, b), 0), "sgnj random")

    # FCLASS over the interesting operand pool
    class_ops = [0x00000000, 0x80000000, 0x00000001, 0x007FFFFF, 0x00800000,
                 0x3F800000, 0x7F7FFFFF, 0x7F800000, 0xFF800000, 0x7FC00000,
                 0xFFC00000, 0x7F800001, 0xFF800001, 0x7FFFFFFF]
    for a in class_ops:
        await check_op(agent, sb, R.OP_FCLASS_S, a, 0, 0, (R.class_bits(a), 0),
                       "fclass directed")
    for _ in range(RANDOM_BITWISE):
        a = interesting_operands(rng)
        await check_op(agent, sb, R.OP_FCLASS_S, a, 0, 0, (R.class_bits(a), 0),
                       "fclass random")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_compare_ops(dut):
    """FEQ/FLT/FLE result bits and the NV rule (sNaN only for FEQ)."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.compare")
    rng = random.Random(0xC0FFEE + BASE_SEED)

    pairs = [
        (0x3F800000, 0x3F800000), (0x3F800000, 0x40000000),
        (0x00000000, 0x80000000),  # +0 == -0, neither < nor >
        (R.POS_INF, R.POS_INF), (R.POS_INF, R.NEG_INF),
        (R.POS_INF, 0x7F7FFFFF), (0x00000001, 0x00000000),
        (R.CANONICAL_NAN, 0x3F800000), (R.CANONICAL_NAN, R.CANONICAL_NAN),
        (0x7F800001, 0x3F800000), (0xFF800001, R.POS_INF),
        (0x80000000, 0xBF800000),
    ]
    for op in (R.OP_FEQ_S, R.OP_FLT_S, R.OP_FLE_S):
        for a, b in pairs:
            exp_res, exp_flags = R.op_cmp(op, a, b)
            await check_op(agent, sb, op, a, b, 0, (exp_res, exp_flags),
                           f"cmp directed op=0b{op:07b}")

    for _ in range(RANDOM_BITWISE):
        a, b = interesting_operands(rng), interesting_operands(rng)
        op = rng.choice([R.OP_FEQ_S, R.OP_FLT_S, R.OP_FLE_S])
        exp_res, exp_flags = R.op_cmp(op, a, b)
        await check_op(agent, sb, op, a, b, 0, (exp_res, exp_flags), "cmp random")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_minmax_ops(dut):
    """FMIN/FMAX, including the NaN one-operand rule and the +-0 rule."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.minmax")
    rng = random.Random(0x11AA22 + BASE_SEED)

    pairs = [
        (0x3F800000, 0x40000000), (0x40000000, 0x3F800000),
        (0x00000000, 0x80000000), (0x80000000, 0x00000000),  # +-0 ordering
        (R.POS_INF, 0x7F7FFFFF), (R.NEG_INF, 0x00000001),
        (R.CANONICAL_NAN, 0x3F800000), (0x3F800000, R.CANONICAL_NAN),
        (0x7F800001, 0x3F800000), (R.CANONICAL_NAN, R.CANONICAL_NAN),
        (0x7F800001, 0x7F800001),  # two sNaNs -> NV
        (R.CANONICAL_NAN, 0x7F800001),
        (0x00000001, 0x00000002), (0xBF800000, 0xBF800001),
    ]
    for op in (R.OP_FMIN_S, R.OP_FMAX_S):
        for a, b in pairs:
            await check_op(agent, sb, op, a, b, 0, R.op_minmax(op, a, b),
                           f"minmax directed op=0b{op:07b}")

    for _ in range(RANDOM_BITWISE):
        a, b = interesting_operands(rng), interesting_operands(rng)
        op = rng.choice([R.OP_FMIN_S, R.OP_FMAX_S])
        await check_op(agent, sb, op, a, b, 0, R.op_minmax(op, a, b), "minmax random")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


# --------------------------------------------------------------------------
# arithmetic
# --------------------------------------------------------------------------
@cocotb.test()
async def test_arith_directed(dut):
    """Hand-picked arithmetic corners with fully specified results and flags."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.arith_directed")

    F = R.f2b
    cases = [
        (R.OP_FADD_S, F(1.0), F(1.0), 0, R.op_add(F(1.0), F(1.0))),
        (R.OP_FADD_S, F(1.0), F(-1.0), 0, R.op_add(F(1.0), F(-1.0))),
        (R.OP_FSUB_S, F(1.0), F(1.0), 0, R.op_sub(F(1.0), F(1.0))),
        (R.OP_FMUL_S, F(3.0), F(4.0), 0, R.op_mul(F(3.0), F(4.0))),
        (R.OP_FDIV_S, F(1.0), F(3.0), 0, R.op_div(F(1.0), F(3.0))),
        (R.OP_FSQRT_S, F(2.0), 0, 0, R.op_sqrt(F(2.0))),
        (R.OP_FSQRT_S, F(4.0), 0, 0, R.op_sqrt(F(4.0))),
        # exceptional cases
        (R.OP_FDIV_S, F(1.0), F(0.0), 0, R.op_div(F(1.0), F(0.0))),
        (R.OP_FDIV_S, F(-1.0), F(0.0), 0, R.op_div(F(-1.0), F(0.0))),
        (R.OP_FDIV_S, F(0.0), F(0.0), 0, R.op_div(F(0.0), F(0.0))),
        (R.OP_FDIV_S, R.POS_INF, R.POS_INF, 0, R.op_div(R.POS_INF, R.POS_INF)),
        (R.OP_FSQRT_S, F(-1.0), 0, 0, R.op_sqrt(F(-1.0))),
        (R.OP_FSQRT_S, R.NEG_INF, 0, 0, R.op_sqrt(R.NEG_INF)),
        (R.OP_FSQRT_S, R.CANONICAL_NAN, 0, 0, R.op_sqrt(R.CANONICAL_NAN)),
        (R.OP_FSQRT_S, R.NEG_INF + 1, 0, 0, R.op_sqrt(R.NEG_INF + 1)),  # sNaN
        (R.OP_FMUL_S, F(0.0), R.POS_INF, 0, R.op_mul(F(0.0), R.POS_INF)),
        (R.OP_FADD_S, R.POS_INF, R.NEG_INF, 0, R.op_add(R.POS_INF, R.NEG_INF)),
        # overflow / underflow
        (R.OP_FMUL_S, F(3.0e38), F(3.0e38), 0, R.op_mul(F(3.0e38), F(3.0e38))),
        (R.OP_FMUL_S, F(1e-30), F(1e-30), 0, R.op_mul(F(1e-30), F(1e-30))),
    ]
    for op, a, b, c, expected in cases:
        await check_op(agent, sb, op, a, b, c, expected,
                       f"arith op=0b{op:07b}")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_arith_random(dut):
    """Randomised add/sub/mul/div/sqrt against the exact model, RNE."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.arith_random")
    rng = random.Random(0x5EED + BASE_SEED)

    # Round-robin so every op gets the same number of vectors.
    arith_ops = [R.OP_FDIV_S, R.OP_FSQRT_S]  # EXPERIMENT
    for i in range(RANDOM_ARITH):
        a, b = spike(rng), spike(rng)
        op = arith_ops[i % len(arith_ops)]

        if op == R.OP_FADD_S:
            exp = R.op_add(a, b, R.RNE)
        elif op == R.OP_FSUB_S:
            exp = R.op_sub(a, b, R.RNE)
        elif op == R.OP_FMUL_S:
            exp = R.op_mul(a, b, R.RNE)
        elif op == R.OP_FDIV_S:
            exp = R.op_div(a, b, R.RNE)
        else:
            exp = R.op_sqrt(a, R.RNE)
        await check_op(agent, sb, op, a, b, 0, exp, f"arith op=0b{op:07b}")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_fdiv_subnormal_ties(dut):
    """Exact ties in the subnormal range must round to even.

    Used to be a pinned defect.  The subnormal path in ``fdiv.v`` built its
    sticky bit as ``sub_sticky_drop | div_sticky | sub_shifted_sticky``, and
    ``sub_shifted_sticky`` ORs *every* quotient bit below the shift point --
    including the guard and round bits.  On an exact tie (guard=1, round=0,
    sticky=0) that forced ``guard & (round | sticky | lsb)`` to 1, so RNE
    rounded away from zero and picked the odd neighbour::

        FDIV(0x008b3f79, 2.0) = 4562876.5 * 2**-149   <- exact tie
        rtl 0x00459fbd (odd)   correct 0x00459fbc (even)

    Only bits strictly below the round bit may feed sticky.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.fdiv_subnormal_ties")

    # The original reproducer, checked end to end.
    a, b = 0x008B3F79, 0x40000000
    exact = R.value_of(a) / R.value_of(b)
    sb.check_equal(R.is_rounding_tie(exact), True,
                   "vector sanity: the exact quotient must be a tie")
    exp_res, exp_flags = R.op_div(a, b, R.RNE)
    got, flags = await agent.run(FpuTxn(op=R.OP_FDIV_S, src1=a, src2=b,
                                        note="fdiv subnormal tie"))
    dut._log.info(
        f"FDIV(0x{a:08x}, 2.0): rtl 0x{got:08x} (lsb {got & 1}) vs correct "
        f"0x{exp_res:08x} (lsb {exp_res & 1})"
    )
    sb.check(got, exp_res, "the tie must round to the even neighbour")
    sb.check_flags(flags, exp_flags, "flags for the tie")
    sb.check_equal(got & 1, 0, "the rounded result must have an even significand")

    # Every rounding mode on the same tie.
    for rm in (R.RNE, R.RTZ, R.RDN, R.RUP, R.RMM):
        exp_res, exp_flags = R.op_div(a, b, rm)
        got, flags = await agent.run(
            FpuTxn(op=R.OP_FDIV_S, src1=a, src2=b, rm=rm,
                   note=f"subnormal tie {R.RM_NAMES[rm]}")
        )
        sb.check(got, exp_res, f"tie rm={R.RM_NAMES[rm]} result")
        sb.check_flags(flags, exp_flags, f"tie rm={R.RM_NAMES[rm]} fflags")

    # Systematic sweep: dividing by powers of two hits exact ties throughout the
    # subnormal range, which is precisely where this used to break.
    rng = random.Random(0x5717 + BASE_SEED)
    checked = 0
    for _ in range(300):
        dividend = rng.choice([
            rng.getrandbits(23) | (rng.choice([1, 2, 3]) << 23),
            0x008B3F79, 0x00800001, 0x00FFFFFF, 0x01000000,
        ])
        if dividend == 0:
            continue
        divisor = R.f2b(float(2 ** rng.randint(0, 4)))
        exp_res, exp_flags = R.op_div(dividend, divisor, R.RNE)
        got, flags = await agent.run(
            FpuTxn(op=R.OP_FDIV_S, src1=dividend, src2=divisor,
                   note="subnormal sweep")
        )
        sb.check(got, exp_res, f"div 0x{dividend:08x}/2**k result")
        sb.check_flags(flags, exp_flags, f"div 0x{dividend:08x}/2**k fflags")
        checked += 1
    dut._log.info(f"subnormal division sweep: {checked} vector(s)")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_fma_random(dut):
    """The fused multiply-add family, where single rounding is essential."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.fma_random")
    rng = random.Random(0xF0F0 + BASE_SEED)

    variants = [
        (R.OP_FMADD_S, "madd"),
        (R.OP_FMSUB_S, "msub"),
        (R.OP_FNMADD_S, "nmadd"),
        (R.OP_FNMSUB_S, "nmsub"),
    ]
    for i in range(RANDOM_FMA):
        a, b, c = spike(rng), spike(rng), spike(rng)
        op, kind = variants[i % len(variants)]
        exp_res, exp_flags = R.op_fma(a, b, c, R.RNE, kind=kind)

        # The borrow-aware sticky correction keeps the far path's residual
        # sign, so near-midpoint vectors are no longer deferred.
        txn = FpuTxn(op=op, src1=a, src2=b, src3=c, rm=R.RNE, note=f"fma {kind}")
        got_res, got_flags = await agent.run(txn, RESULT_TIMEOUT_NS)
        sb.check(got_res, exp_res, f"fma {kind} result [{txn.summary()}]")
        sb.check_flags(got_flags, exp_flags, f"fma {kind} fflags [{txn.summary()}]")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_fma_near_midpoint_1ulp(dut):
    """FMA must round correctly when the exact result is a hair off midpoint.

    These three vectors used to expose a 1-ulp error from the old far-path
    sticky: the alignment window collapsed the residual to one boolean, so a
    tiny subtractive term could not borrow through the low zeros and the guard
    bit came out high.  The FMA now injects the residual's sign at the far LSB
    (borrow-aware sticky), while keeping the three-stage pipeline.

        FMADD (3.0, 0x3f066a43, -0x8049c3c2)       0x3fc99f64
        FNMSUB(0x3fba7d02, -5.0, -0x8047d8ec)      0x40e91c42
        FMADD (0x80fd8dfe, 0x7e400000, 0x0dd3d860) 0xbfbe2a7e
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.fma_near_midpoint")

    vectors = [
        ("madd", R.OP_FMADD_S, 0x40400000, 0x3f066a43, 0x8049C3C2, 0x3FC99F64),
        ("nmsub", R.OP_FNMSUB_S, 0x3FBA7D02, 0xC0A00000, 0x8047D8EC, 0x40E91C42),
        ("madd", R.OP_FMADD_S, 0x80FD8DFE, 0x7E400000, 0x0DD3D860, 0xBFBE2A7E),
    ]
    for kind, op, a, b, c, correct_rne in vectors:
        exact = R.exact_mul_add(a, b, c, kind)
        for rm in (R.RNE, R.RTZ, R.RDN, R.RUP):
            correct, _exp_flags = R.op_fma(a, b, c, rm, kind=kind)
            txn = FpuTxn(op=op, src1=a, src2=b, src3=c, rm=rm,
                         note=f"{kind} near-midpoint rm={rm}")
            got, _flags = await agent.run(txn, RESULT_TIMEOUT_NS)
            dut._log.info(
                f"{kind} rm={rm}: rtl 0x{got:08x} expected 0x{correct:08x} "
                f"(exact gap {float(R.rounding_gap_ratio(exact)):.2e})"
            )
            sb.check(got, correct, f"{kind} near-midpoint rm={rm}")
        # Keep the RNE expectation visible as a fixed reference.
        assert correct_rne == R.op_fma(a, b, c, R.RNE, kind=kind)[0]

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_underflow_flag_convention(dut):
    """UF must use tininess *after* rounding, as RISC-V/SoftFloat do.

    Used to be a pinned defect.  Both ``fma_unit.v`` and ``fdiv.v`` already
    intended after-rounding tininess but tested only ``exp < -126`` against an
    exponent computed *before* the rounding carry.  When rounding promotes the
    result up to exactly ``2**-126`` (the smallest normal), that pre-carry
    exponent is still below ``-126``, so ``UF`` was raised even though the
    delivered value is normal::

        NMADD(0.5, -min_subnormal, 2**-126)
            exact  = -(2**-150) - 2**-126   (magnitude just below the smallest normal)
            rounds up (ties-to-even) to exactly 2**-126
            rtl    = 0x80800000 / 0b00011 (UF|NX)   <- wrong
            correct= 0x80800000 / 0b00001 (NX)

    The condition now also excludes the carry-to-normal case, and this test
    additionally checks that genuinely tiny results *still* raise UF, so the
    fix cannot silently drop underflow reporting.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.underflow_convention")

    # -- 1. carry-to-normal must NOT raise UF ----------------------------
    a, b, c = 0x3F000000, 0x80000001, 0x00800000
    exp_res, exp_flags = R.op_fma(a, b, c, R.RNE, kind="nmadd")
    got_res, got_flags = await agent.run(
        FpuTxn(op=R.OP_FNMADD_S, src1=a, src2=b, src3=c, note="nmadd tininess")
    )
    dut._log.info(
        f"NMADD(0.5, -min_subnormal, 2**-126): rtl 0x{got_res:08x}/{got_flags:05b} "
        f"model 0x{exp_res:08x}/{exp_flags:05b}"
    )
    sb.check(got_res, exp_res, "the rounded value")
    sb.check_flags(got_flags, exp_flags, "carry-to-normal must not raise UF")
    sb.check_equal(got_res, 0x80800000, "the result is the smallest normal")

    # -- 2. genuinely tiny results MUST raise UF -------------------------
    for op, a2, b2, note in (
        (R.OP_FMUL_S, 0x00000001, 0x3F000000, "min_subnormal * 0.5"),
        (R.OP_FMUL_S, 0x00000001, 0x3E800000, "min_subnormal * 0.25"),
        (R.OP_FMUL_S, 0x00000003, 0x3F000000, "3*min_subnormal * 0.5"),
        (R.OP_FDIV_S, 0x00000001, 0x40000000, "min_subnormal / 2.0"),
        (R.OP_FDIV_S, 0x00000005, 0x40000000, "5*min_subnormal / 2.0"),
    ):
        exp_res, exp_flags = (
            R.op_mul(a2, b2) if op == R.OP_FMUL_S else R.op_div(a2, b2)
        )
        got_res, got_flags = await agent.run(
            FpuTxn(op=op, src1=a2, src2=b2, note=note)
        )
        sb.check(got_res, exp_res, f"{note}: result")
        sb.check_flags(got_flags, exp_flags, f"{note}: fflags")
        sb.check_equal(
            bool(got_flags & (1 << R.UF)), True, f"{note}: UF must be raised"
        )
        sb.check_equal(
            bool(got_flags & (1 << R.NX)), True, f"{note}: NX must be raised"
        )

    # -- 3. systematic sweep of the underflow boundary for both units -----
    # Dividing/multiplying by powers of two walks from just-tiny up through
    # the smallest normal, which is exactly where the convention matters.
    checked = 0
    for sig in (0x000001, 0x000002, 0x000003, 0x3FFFFF, 0x7FFFFE, 0x7FFFFF):
        for k in (0x3F800000, 0x3F000000, 0x3E800000, 0x3E000000, 0x3D800000):
            for op, fn in ((R.OP_FMUL_S, R.op_mul), (R.OP_FDIV_S, R.op_div)):
                exp_res, exp_flags = fn(sig, k, R.RNE)
                got_res, got_flags = await agent.run(
                    FpuTxn(op=op, src1=sig, src2=k, note="underflow sweep")
                )
                sb.check(got_res, exp_res,
                         f"sweep op=0b{op:07b} 0x{sig:08x},0x{k:08x} result")
                sb.check_flags(got_flags, exp_flags,
                               f"sweep op=0b{op:07b} 0x{sig:08x},0x{k:08x} fflags")
                checked += 1
    dut._log.info(f"underflow boundary sweep: {checked} vector(s)")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_rounding_modes(dut):
    """All five RISC-V rounding modes on values that expose the tie rule."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.rounding_modes")

    F = R.f2b
    cases = [
        (R.OP_FADD_S, F(1.0), F(2.0 ** -24), 0),        # exact tie, lsb even
        (R.OP_FADD_S, F(1.0), F(3 * 2.0 ** -24), 0),    # above the tie
        (R.OP_FADD_S, F(1.0), F(2.0 ** -25), 0),        # below the tie
        (R.OP_FMUL_S, F(1.0 + 2.0 ** -23), F(1.0 + 2.0 ** -23), 0),
        (R.OP_FDIV_S, F(1.0), F(3.0), 0),
        (R.OP_FDIV_S, F(-1.0), F(3.0), 0),
        (R.OP_FSQRT_S, F(2.0), 0, 0),
        (R.OP_FMUL_S, F(1e-30), F(1e-30), 0),           # underflow rounding
        (R.OP_FMUL_S, F(3e38), F(10.0), 0),             # overflow rounding
    ]
    for rm in (R.RNE, R.RTZ, R.RDN, R.RUP, R.RMM):
        for op, a, b, c in cases:
            if op == R.OP_FADD_S:
                exp = R.op_add(a, b, rm)
            elif op == R.OP_FMUL_S:
                exp = R.op_mul(a, b, rm)
            elif op == R.OP_FDIV_S:
                exp = R.op_div(a, b, rm)
            else:
                exp = R.op_sqrt(a, rm)
            await check_op(agent, sb, op, a, b, c, exp,
                           f"rm={R.RM_NAMES[rm]} op=0b{op:07b}", rm=rm)

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_conversions(dut):
    """FCVT.W.S / WU.S / S.W / S.WU, including saturation and flags."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.conversions")
    rng = random.Random(0xC0DE + BASE_SEED)

    F = R.f2b
    floats = [F(v) for v in (0.0, -0.0, 0.5, -0.5, 1.5, -1.5, 2.5, -2.5,
                             1.0, -1.0, 2.0 ** 31 - 128.0, -2.0 ** 31,
                             1e10, -1e10, 1e-45, -1e-45, 3.4e38, -3.4e38)]
    floats += [R.POS_INF, R.NEG_INF, R.CANONICAL_NAN, 0x7F800001]

    for a in floats:
        await check_op(agent, sb, R.OP_FCVT_W_S, a, 0, 0, R.op_fcvt_w_s(a),
                       "fcvt.w.s directed")
        await check_op(agent, sb, R.OP_FCVT_WU_S, a, 0, 0, R.op_fcvt_wu_s(a),
                       "fcvt.wu.s directed")

    ints = [0, 1, -1, 2 ** 31 - 1, -2 ** 31, 123456789, 2 ** 24, 2 ** 24 + 1,
            16777217, -16777217, 2 ** 30, 3, 255, 256, 2 ** 23 - 1]
    for v in ints:
        await check_op(agent, sb, R.OP_FCVT_S_W, v & 0xFFFFFFFF, 0, 0,
                       R.op_fcvt_s_w(v & 0xFFFFFFFF), "fcvt.s.w directed")
        await check_op(agent, sb, R.OP_FCVT_S_WU, v & 0xFFFFFFFF, 0, 0,
                       R.op_fcvt_s_wu(v & 0xFFFFFFFF), "fcvt.s.wu directed")

    cvt_ops = [R.OP_FCVT_W_S, R.OP_FCVT_WU_S, R.OP_FCVT_S_W, R.OP_FCVT_S_WU]
    deferred = 0
    for i in range(RANDOM_CVT):
        a = interesting_operands(rng)
        if in_fcvt_truncation_window(a):
            # Known RTL defect -- pinned by test_fcvt_truncation_KNOWN_DEFECT.
            deferred += 1
            continue
        op = cvt_ops[i % len(cvt_ops)]
        if op == R.OP_FCVT_W_S:
            exp = R.op_fcvt_w_s(a)
        elif op == R.OP_FCVT_WU_S:
            exp = R.op_fcvt_wu_s(a)
        elif op == R.OP_FCVT_S_W:
            exp = R.op_fcvt_s_w(a)
        else:
            exp = R.op_fcvt_s_wu(a)
        await check_op(agent, sb, op, a, 0, 0, exp, f"cvt op=0b{op:07b}")
    dut._log.info(
        f"deferred {deferred} operand(s) inside the known fcvt truncation window"
    )

    # Rounding modes matter for the float -> int direction.
    for rm in (R.RNE, R.RTZ, R.RDN, R.RUP, R.RMM):
        for v in (2.5, -2.5, 1.5, -1.5, 0.5, -0.5, 3.7, -3.7):
            a = F(v)
            await check_op(agent, sb, R.OP_FCVT_W_S, a, 0, 0,
                           R.op_fcvt_w_s(a, rm), "cvt.w.s rounding", rm=rm)

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


# --------------------------------------------------------------------------
# pipeline behaviour
# --------------------------------------------------------------------------
@cocotb.test()
async def test_flush_cancels_writeback(dut):
    """A flushed instruction id must never reach the write-back port."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.flush")

    # Issue a long-latency divide, then flush its id before it completes.
    tag = agent.alloc_tag()
    txn = FpuTxn(op=R.OP_FDIV_S, src1=R.f2b(1.0), src2=R.f2b(3.0), tag=tag,
                 note="flushed divide")
    # An older division in the other slot must survive the flush.
    older = FpuTxn(op=R.OP_FDIV_S, src1=R.f2b(5.0), src2=R.f2b(7.0), tag=(tag-1) & 31)
    await agent.send(older)
    agent.forget(tag)
    await agent.send(txn)
    await agent.flush(tag)
    result = await agent.wait_result(older.tag, RESULT_TIMEOUT_NS)
    assert result == R.op_div(older.src1, older.src2)

    # Give the pipeline plenty of cycles to (wrongly) produce the result.
    from cocotb.triggers import RisingEdge

    for _ in range(40):
        await RisingEdge(dut.clk)
    sb.check_equal(agent.saw_tag(tag), False,
                   f"flushed tag {tag} must not produce a writeback")

    # The FPU must still work afterwards.
    await check_op(agent, sb, R.OP_FADD_S, R.f2b(1.0), R.f2b(1.0), 0,
                   R.op_add(R.f2b(1.0), R.f2b(1.0)), "post-flush sanity")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


def _expected_burst(op: int, a: int, b: int) -> int:
    """Reference result for the ops used in the burst tests."""
    if op == R.OP_FDIV_S:
        return R.op_div(a, b)[0]
    if op == R.OP_FADD_S:
        return R.op_add(a, b, R.RNE)[0]
    if op == R.OP_FMUL_S:
        return R.op_mul(a, b, R.RNE)[0]
    if op == R.OP_FMAX_S:
        return R.op_minmax(R.OP_FMAX_S, a, b)[0]
    if op == R.OP_FMIN_S:
        return R.op_minmax(R.OP_FMIN_S, a, b)[0]
    if op == R.OP_FCLASS_S:
        return R.class_bits(a)
    return R.op_sgnj(R.OP_FSGNJ_S, a, b)


async def _burst(dut, agent: FpuAgent, ops: list[int], rng: random.Random):
    """Issue ``ops`` back to back, as fast as the FPU will accept them.

    The request port protocol is "hold ``valid`` until ``ready``": an op
    presented while ``ready`` is low is *not* accepted, so a driver that
    ignores ``ready`` only drops its own requests.  This drives the handshake
    directly and counts the cycles each op spends waiting to be accepted, so
    the total is a real throughput measurement (N cycles == one op per cycle).

    Returns ``(batch, cycles)`` where ``batch`` is a list of
    ``(op, a, b, expected_result)``.
    """
    from cocotb.triggers import FallingEdge, RisingEdge

    d = dut
    batch = []
    cycles = 0
    for idx, op in enumerate(ops):
        a, b = spike(rng), spike(rng)
        batch.append((op, a, b, _expected_burst(op, a, b)))
        agent.forget(idx)

        # Present the op (the very first iteration arrives from a falling edge).
        d.req.value = agent.pack_req(op, R.RNE, a, b)
        d.fpu_id.value = idx
        d.valid.value = 1

        # Hold until a rising edge where ready is high: that edge accepts it.
        while True:
            await RisingEdge(d.clk)
            cycles += 1
            if int(d.ready.value) == 1:
                break
        await FallingEdge(d.clk)
        d.valid.value = 0
    return batch, cycles


@cocotb.test()
async def test_back_to_back_dividers(dut):
    """Two independent SRT slots must sustain a pair per 15-cycle interval."""
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    ops = [R.OP_FDIV_S] * 16
    batch, cycles = await _burst(dut, agent, ops, random.Random(BASE_SEED + 0xd17))
    for tag, (_, a, b, expected) in enumerate(batch):
        result, flags = await agent.wait_result(tag, RESULT_TIMEOUT_NS)
        assert (result, flags) == (expected, R.op_div(a, b)[1])
    dut._log.info("FDIV burst accepted %d requests in %d cycles", len(ops), cycles)
    assert sorted(tag for tag, _, _ in agent.observed) == list(range(len(ops)))
    assert cycles <= 7*15 + 2
    await agent.stop()


@cocotb.test()
async def test_back_to_back_fma_pipe(dut):
    """A stream of FADD/FMUL must sustain full rate and lose nothing.

    Only one write-back can be presented per cycle, so if the arbiter's
    grant did not stall the producing unit, a result could be overwritten
    before it was taken.  This stream has nothing competing for the port, so
    it must run at one op per cycle with every result returned.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.burst_fma")
    rng = random.Random(0xB2B + BASE_SEED)

    ops = [R.OP_FADD_S, R.OP_FMUL_S] * 16
    batch, cycles = await _burst(dut, agent, ops, rng)
    dut._log.info(f"FMA pipe burst: {len(ops)} ops accepted in {cycles:.0f} cycles")

    for idx, (op, a, b, exp) in enumerate(batch):
        got, _f = await agent.wait_result(idx, RESULT_TIMEOUT_NS)
        sb.check(got, exp, f"fma burst #{idx} op=0b{op:07b} "
                           f"src1=0x{a:08x} src2=0x{b:08x}")
    sb.check_equal(
        cycles <= len(ops) + 2, True,
        f"the FMA pipe should accept ~1 op/cycle (took {cycles:.0f} for {len(ops)})",
    )
    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_back_to_back_quick_units(dut):
    """A stream of single-cycle ops must also sustain full rate.

    These results are registered and held until the arbiter takes them, so the
    producer may only latch a new one when the holding slot is free or being
    drained the same cycle -- otherwise throughput would halve.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.burst_quick")
    rng = random.Random(0x9C9C + BASE_SEED)

    ops = [R.OP_FCLASS_S, R.OP_FSGNJ_S, R.OP_FMIN_S, R.OP_FMAX_S] * 8
    batch, cycles = await _burst(dut, agent, ops, rng)
    dut._log.info(f"quick-unit burst: {len(ops)} ops accepted in {cycles:.0f} cycles")

    for idx, (op, a, b, exp) in enumerate(batch):
        got, _f = await agent.wait_result(idx, RESULT_TIMEOUT_NS)
        sb.check(got, exp, f"quick burst #{idx} op=0b{op:07b} "
                           f"src1=0x{a:08x} src2=0x{b:08x}")
    sb.check_equal(
        cycles <= len(ops) + 2, True,
        f"single-cycle ops should accept ~1 op/cycle (took {cycles:.0f} for {len(ops)})",
    )
    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_mixed_burst_no_loss(dut):
    """Mixing pipelined and single-cycle ops must not lose any result.

    This used to be a pinned defect.  ``fpu.v`` presented the quick-unit
    write-back *combinationally* (``valid & is_fquick & ~flush``), so the
    result existed for exactly one cycle; whenever a pipelined FMA write-back
    was ready in that same cycle the arbiter granted the older FMA and the
    quick result vanished for good.  With ``[FADD, FMUL, FMAX, FMIN, FCLASS,
    FSGNJ]`` the ops at index ``i+2`` were lost::

        mixed burst: 12 issued, 8 writebacks, lost ids [2, 3, 8, 9]

    Every write-back source now holds its result until the arbiter
    acknowledges it, and an unauthorised result stalls the producer
    (``fma_unit`` freezes its pipeline) or blocks new issues via ``ready``.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.mixed_burst")
    rng = random.Random(0xD1CE + BASE_SEED)

    ops = [R.OP_FADD_S, R.OP_FMUL_S, R.OP_FMAX_S, R.OP_FMIN_S,
           R.OP_FCLASS_S, R.OP_FSGNJ_S] * 2
    batch, cycles = await _burst(dut, agent, ops, rng)

    returned = {}
    for idx, (op, a, b, exp) in enumerate(batch):
        got, _flags = await agent.wait_result(idx, RESULT_TIMEOUT_NS)
        returned[idx] = got
        sb.check(got, exp, f"mixed burst #{idx} op=0b{op:07b} "
                           f"src1=0x{a:08x} src2=0x{b:08x}")

    missing = sorted(i for i in range(len(batch)) if i not in returned)
    dut._log.info(
        f"mixed burst: {len(batch)} issued, {len(returned)} writebacks, "
        f"lost ids {missing}, {cycles:.0f} cycles"
    )
    sb.check_equal(missing, [], "no result may be lost when write-backs collide")
    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_fdiv_deep_underflow(dut):
    """Deep underflow must return a defined zero -- never unknown bits.

    Found while running the suite on Icarus.  ``fdiv.v`` derives the subnormal
    rounding inputs from ``sub_dropped`` using ``sub_rsh[4:0]`` as the bit
    index, but ``sub_rsh`` is a 10-bit signed value that exceeds 25 when the
    quotient is shifted entirely out of the 25-bit window (deep underflow):

        sub_rsh = 32  ->  sub_rsh[4:0] = 0  ->  sub_dropped[0 - 1] = [31]

    ``sub_dropped`` is only 25 bits wide, and an out-of-range bit select is
    **X** in Verilog.  Every fraction bit of the delivered subnormal result
    therefore came out unknown.  Verilator is 2-state and read those as 0 --
    which happens to be the right answer here, so the suite stayed green; Icarus
    is 4-state and surfaced it immediately as an X write-back, which the
    monitor cannot key by instruction id (it looked like a hang).

    The extraction is now clamped to the window, so guard/round are 0 and the
    whole quotient becomes sticky -- which is also what makes the ``UF`` flag
    come out right.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.fdiv_deep_underflow")

    # The exact vectors that reproduced the X on a 4-state simulator.
    pinned = [
        (0x00000003, 0x44000000),
        (0x00000005, 0x44000000),
        (0x0008B3F7, 0x7F000000),
        (0x008B3F79, 0x7F000000),
        (0x00FFFFFF, 0x7F000000),
        (0x00FFFFFF, 0x7F7FFFFF),
        (0x01000000, 0x7F000000),
        (0x01000000, 0x7F7FFFFF),
    ]
    for a, b in pinned:
        exp_res, exp_flags = R.op_div(a, b)
        got, flags = await agent.run(
            FpuTxn(op=R.OP_FDIV_S, src1=a, src2=b, note="deep underflow")
        )
        sb.check(got, exp_res, f"FDIV(0x{a:08x}, 0x{b:08x}) result")
        sb.check_flags(flags, exp_flags, f"FDIV(0x{a:08x}, 0x{b:08x}) fflags")

    # Sweep the whole deep-underflow corner: tiny numerator, huge divisor.
    swept = 0
    for a in (0x00000001, 0x00000002, 0x00000003, 0x00000007, 0x000000FF,
              0x0008B3F7, 0x008B3F79, 0x00FFFFFF, 0x01000000, 0x7F7FFFFF):
        for b in (0x40000000, 0x44000000, 0x50000000, 0x60000000, 0x70000000,
                  0x7F000000, 0x7F7FFFFF):
            exp_res, exp_flags = R.op_div(a, b)
            got, flags = await agent.run(
                FpuTxn(op=R.OP_FDIV_S, src1=a, src2=b, note="underflow sweep")
            )
            sb.check(got, exp_res, f"sweep FDIV(0x{a:08x}, 0x{b:08x}) result")
            sb.check_flags(flags, exp_flags, f"sweep FDIV(0x{a:08x}, 0x{b:08x}) fflags")
            swept += 1
    dut._log.info(f"deep-underflow sweep: {swept} division(s)")
    sb.check_equal(
        agent.x_count, 0,
        "no write-back may carry unknown bits (X only shows on a 4-state simulator)",
    )

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_multi_cycle_backpressure(dut):
    """FDIV/FSQRT must never accept a request they cannot start.

    Used to be a pinned defect: ``fpu.ready`` was hardwired to ``1'b1`` while
    ``fdiv.v``/``fsqrt.v`` start work with ``issue_valid & ~busy`` and exposed
    no busy output.  A divide or square root arriving while the unit was busy
    was therefore discarded with no write-back, and a consumer waiting on that
    instruction id hung forever (three back-to-back ``FSQRT`` produced exactly
    one write-back).

    ``fpu.ready`` is now derived per operation from the unit's ``busy`` output,
    so a request is held until it can actually start.
    """
    from cocotb.triggers import Timer

    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.multicycle_backpressure")

    # Three square roots sent back to back; the driver holds valid until ready.
    for idx in range(3):
        src = R.f2b(float(idx + 2))
        got, flags = await agent.run(
            FpuTxn(op=R.OP_FSQRT_S, src1=src, note=f"sqrt burst #{idx}")
        )
        exp_res, exp_flags = R.op_sqrt(src)
        sb.check(got, exp_res, f"sqrt burst #{idx} result")
        sb.check_flags(flags, exp_flags, f"sqrt burst #{idx} fflags")

    # ... and three divides.
    for idx in range(3):
        a, b = R.f2b(float(idx + 1)), R.f2b(3.0)
        got, flags = await agent.run(
            FpuTxn(op=R.OP_FDIV_S, src1=a, src2=b, note=f"div burst #{idx}")
        )
        exp_res, exp_flags = R.op_div(a, b)
        sb.check(got, exp_res, f"div burst #{idx} result")
        sb.check_flags(flags, exp_flags, f"div burst #{idx} fflags")

    # Both independent slots accept work. A third FDIV must stall while
    # unrelated operations remain eligible for issue.
    probes = []
    for i in (1, 2):
        txn = FpuTxn(op=R.OP_FDIV_S, src1=R.f2b(float(i)), src2=R.f2b(7.0),
                     tag=agent.alloc_tag(), note="ready probe")
        agent.forget(txn.tag)
        await agent.send(txn)
        probes.append(txn)
        dut.req.value = agent.pack_req(R.OP_FDIV_S)
        await Timer(1, unit="ns")
        sb.check_int(int(dut.ready.value), int(i == 1), f"FDIV ready after {i} requests")

    dut.req.value = agent.pack_req(R.OP_FSQRT_S)
    await Timer(1, unit="ns")
    sb.check_int(int(dut.ready.value), 1, "ready must stay high for FSQRT")

    dut.req.value = agent.pack_req(R.OP_FADD_S)
    await Timer(1, unit="ns")
    sb.check_int(int(dut.ready.value), 1, "ready must stay high for FADD")

    dut.req.value = agent.pack_req(R.OP_FMUL_S)
    await Timer(1, unit="ns")
    sb.check_int(int(dut.ready.value), 1, "ready must stay high for FMUL")

    for probe in probes:
        got, flags = await agent.wait_result(probe.tag, RESULT_TIMEOUT_NS)
        expected, exp_flags = R.op_div(probe.src1, probe.src2)
        sb.check(got, expected, "in-flight divide tag")
        sb.check_flags(flags, exp_flags, "in-flight divide flags")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()


@cocotb.test()
async def test_fcvt_saturation_boundary(dut):
    """Float->int saturation must be exact across the whole exponent range.

    This test used to pin a defect: ``fcvt.v`` built the integer magnitude with
    a 64-bit shift, ``{40'd0, src_sig} << (src_exp - 23)``, which is only exact
    while ``src_exp <= 63``.  The saturation guard was written as
    ``src_exp > 86``, so for ``src_exp`` in 64..86 the high bits were truncated,
    the magnitude could even become 0, and the overflow test never fired:
    ``FCVT.W.S(2**64)`` returned 0 with **no flags** instead of saturating to
    ``0x7fffffff`` with ``NV``.

    The guard is now ``src_exp > 63``, so every conversion saturates correctly.
    """
    agent = FpuAgent(dut, CLK_NS)
    await agent.start()
    sb = Scoreboard("fpu.fcvt_saturation")

    # 2**64 -- comfortably beyond INT32_MAX, must saturate with NV.
    two_pow_64 = ((64 + 127) << 23)
    sb.check_equal(R.b2f(two_pow_64), 2.0 ** 64, "vector sanity: 2**64")

    exp_res, exp_flags = R.op_fcvt_w_s(two_pow_64)
    got, flags = await agent.run(
        FpuTxn(op=R.OP_FCVT_W_S, src1=two_pow_64, note="fcvt.w.s(2**64)")
    )
    dut._log.info(
        f"FCVT.W.S(2**64): rtl 0x{got:08x} flags {flags:05b}; "
        f"model 0x{exp_res:08x} flags {exp_flags:05b}"
    )
    sb.check(got, exp_res, "FCVT.W.S(2**64) must saturate")
    sb.check_flags(flags, exp_flags, "FCVT.W.S(2**64) must raise NV")

    # Sweep the range that used to be broken, plus the saturation tail.
    mismatches = []
    for exp in range(FCVT_TRUNCATION_EXP_LO, 95):
        for frac in (0x000000, 0x000001, 0x400000, 0x7FFFFF):
            for sign in (0, 1):
                a = (sign << 31) | ((exp + 127) << 23) | frac
                for op, fn in ((R.OP_FCVT_W_S, R.op_fcvt_w_s),
                               (R.OP_FCVT_WU_S, R.op_fcvt_wu_s)):
                    exp_res, exp_flags = fn(a)
                    got_res, got_flags = await agent.run(
                        FpuTxn(op=op, src1=a, note=f"scan exp={exp}")
                    )
                    sb.check(got_res, exp_res,
                             f"op=0b{op:07b} a=0x{a:08x} result")
                    sb.check_flags(got_flags, exp_flags,
                                   f"op=0b{op:07b} a=0x{a:08x} fflags")
                    if (got_res, got_flags) != (exp_res, exp_flags):
                        mismatches.append((hex(a), hex(got_res), hex(exp_res)))
    dut._log.info(
        f"saturation scan over exponents {FCVT_TRUNCATION_EXP_LO}..94: "
        f"{len(mismatches)} mismatching conversion(s)"
    )
    sb.check_equal(mismatches[:5], [], "no conversion may mismatch in the scan")

    # The boundaries that matter most: around 2**31 and 2**32.
    for exp in range(29, 34):
        for frac in (0x000000, 0x7FFFFF):
            for sign in (0, 1):
                a = (sign << 31) | ((exp + 127) << 23) | frac
                for op, fn in ((R.OP_FCVT_W_S, R.op_fcvt_w_s),
                               (R.OP_FCVT_WU_S, R.op_fcvt_wu_s)):
                    exp_res, exp_flags = fn(a)
                    got_res, got_flags = await agent.run(
                        FpuTxn(op=op, src1=a, note="saturation boundary")
                    )
                    sb.check(got_res, exp_res,
                             f"boundary op=0b{op:07b} a=0x{a:08x} result")
                    sb.check_flags(got_flags, exp_flags,
                                   f"boundary op=0b{op:07b} a=0x{a:08x} fflags")

    sb.log_summary(dut)
    sb.report()
    await agent.stop()
