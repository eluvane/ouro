#!/usr/bin/env python3
"""Compare the native binary64 fixture with an exact integer reference."""

import argparse
from contextlib import ExitStack
from itertools import product
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile

from frontend_native_process import inspect_image


SIGN = 1 << 63
HIDDEN = 1 << 52
FRACTION = HIDDEN - 1
INFINITY = 0x7FF0000000000000
QUIET_NAN = 0x7FF8000000000000
MAX_FINITE = INFINITY - 1
ONE = 0x3FF0000000000000
HALF_ULP_AT_ONE = 0x3CA0000000000000
HALF_ULP_AT_MAXIMUM = 0x7C90000000000000
BATCH_SIZE = 48
ABI_DLL = "ouro_binary64_probe.dll"
ABI_EXPORTS = ("ouro_binary64_add", "ouro_binary64_ordered", "ouro_binary64_echo", "ouro_binary64_integer_echo")


def as_subnormal_units(bits: int) -> int:
    """Give the exact finite value in units of the least positive subnormal."""
    exponent = (bits & (SIGN - 1)) >> 52
    fraction = bits & FRACTION
    magnitude = fraction if exponent == 0 else (HIDDEN + fraction) << (exponent - 1)
    return -magnitude if bits & SIGN else magnitude


def exact_add(left: int, right: int) -> int:
    magnitudes = (left & (SIGN - 1), right & (SIGN - 1))
    if max(magnitudes) > INFINITY:
        return QUIET_NAN
    if magnitudes == (INFINITY, INFINITY):
        return left if left == right else QUIET_NAN
    if INFINITY in magnitudes:
        return left if magnitudes[0] == INFINITY else right

    total = as_subnormal_units(left) + as_subnormal_units(right)
    if total == 0:
        return SIGN if left == right == SIGN else 0
    sign = SIGN if total < 0 else 0
    magnitude = abs(total)
    distance = max(0, magnitude.bit_length() - 53)
    unit = 1 << distance
    rounded, remainder = divmod(magnitude, unit)
    if 2 * remainder > unit or (2 * remainder == unit and rounded % 2 == 1):
        rounded += 1
    if rounded == 2 * HIDDEN:
        rounded //= 2
        distance += 1
    exponent = distance + 1 if rounded >= HIDDEN else 0
    if exponent >= 2047:
        return sign | INFINITY
    return sign | (exponent << 52) | (rounded & FRACTION)


def operand_pairs():
    boundaries = (
        (0, SIGN, 0),
        (SIGN, SIGN, SIGN),
        (1, SIGN | 1, 0),
        (FRACTION, 1, HIDDEN),
        (HIDDEN, SIGN | FRACTION, 1),
        (HIDDEN, SIGN | 1, FRACTION),
        (2 * HIDDEN, SIGN | (2 * HIDDEN - 1), 1),
        (ONE, SIGN | (ONE - 1), HALF_ULP_AT_ONE),
        (ONE, HALF_ULP_AT_ONE, ONE),
        (ONE + 1, HALF_ULP_AT_ONE, ONE + 2),
        (ONE, HALF_ULP_AT_ONE + 1, ONE + 1),
        (ONE + 1, HALF_ULP_AT_ONE - 1, ONE + 1),
        (ONE, SIGN | HALF_ULP_AT_ONE, ONE - 1),
        (0x3FFFFFFFFFFFFFFF, HALF_ULP_AT_ONE, 0x4000000000000000),
        (MAX_FINITE, HALF_ULP_AT_MAXIMUM - 1, MAX_FINITE),
        (MAX_FINITE, HALF_ULP_AT_MAXIMUM, INFINITY),
        (SIGN | MAX_FINITE, SIGN | MAX_FINITE, SIGN | INFINITY),
        (INFINITY, SIGN | INFINITY, QUIET_NAN),
        (SIGN | (INFINITY + 1), ONE, QUIET_NAN),
    )
    for left, right, expected in boundaries:
        oracle = exact_add(left, right)
        if oracle != expected:
            raise ValueError(f"incorrect oracle result for {left:016x} + {right:016x}: {oracle:016x}")
        yield left, right

    edges = (0, 1, FRACTION, HIDDEN, HIDDEN + 1, MAX_FINITE, INFINITY, INFINITY + 1, QUIET_NAN + 1)
    signed_edges = edges + tuple(SIGN | value for value in edges)
    yield from product(signed_edges, repeat=2)

    generator = random.Random(0xB164)  # noqa: S311 - Reproduce the same numeric test vectors.
    for _ in range(1024):
        yield generator.getrandbits(64), generator.getrandbits(64)

    distances = (0, 1, 2, 3, 4, 51, 52, 53, 54, 55, 56, 57, 62, 63, 64, 65, 1023, 2046)
    for _ in range(1024):
        distance = generator.choice(distances)
        exponent = generator.randrange(distance, 2047)
        left = (exponent << 52) | generator.getrandbits(52)
        right = ((exponent - distance) << 52) | generator.getrandbits(52)
        yield left | (generator.getrandbits(1) << 63), right | (generator.getrandbits(1) << 63)

    for _ in range(256):
        left = generator.randrange(1, INFINITY)
        right = left + generator.choice((-1, 0, 1))
        yield left, SIGN | right


def run(image: Path, arguments: list[str], status: int, stderr_prefix: str = "") -> None:
    result = subprocess.run([str(image), *arguments], capture_output=True, text=True, timeout=30, check=False)
    stderr_ok = result.stderr.startswith(stderr_prefix) if stderr_prefix else not result.stderr
    if result.returncode != status or result.stdout or not stderr_ok:
        raise ValueError(f"{image} exited {result.returncode}, expected {status}; "
                         f"stdout={result.stdout!r}, stderr={result.stderr!r}")


def stage_abi_image(image: Path, directory: Path, compiler: str) -> Path:
    if os.name != "nt":
        raise ValueError("Windows x86-64 is required for the binary64 ABI fixture")
    staged = Path(shutil.copyfile(image, directory / "source_binary64_abi.exe"))
    inspect_image(staged, ("advapi32.dll", "bcrypt.dll", "kernel32.dll", "shell32.dll", ABI_DLL),
                  {ABI_DLL: ABI_EXPORTS})
    source = Path(__file__).resolve().parents[1] / "tests/native_managed/binary64_probe.c"
    result = subprocess.run([compiler, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror", "-shared",
                             str(source), "-o", str(directory / ABI_DLL)],
                            capture_output=True, text=True, timeout=60, check=False)
    if result.returncode != 0:
        raise ValueError(f"{source} failed to build (exit {result.returncode}): {result.stderr}")
    return staged


def exercise(image: Path) -> int:
    first, second = "0000000000000001", "0000000000000002"
    run(image, [first, second, "0000000000000000"], 1, "binary64: incorrect sum")
    run(image, [first, second], 2, "usage: source_binary64")
    run(image, [first, second, "000000000000000g"], 2, "usage: source_binary64")

    vectors = [(left, right, exact_add(left, right))
               for first, second in operand_pairs() for left, right in ((first, second), (second, first))]
    for start in range(0, len(vectors), BATCH_SIZE):
        batch = vectors[start:start + BATCH_SIZE]
        run(image, [f"{bits:016x}" for vector in batch for bits in vector], 0)
    return len(vectors)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, help="native PE built from source_binary64.ouro or source_binary64_abi.ouro")
    parser.add_argument("--abi-cc", help="MinGW compiler for the source_binary64_abi DLL fixture")
    options = parser.parse_args()
    try:
        image = options.image.resolve(strict=True)
        with ExitStack() as stack:
            if options.abi_cc:
                work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="binary64-", dir=image.parent)))
                image = stage_abi_image(image, work, options.abi_cc)
            count = exercise(image)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(f"BINARY64_SUITE: FAIL {error}")
        return 1
    print(f"BINARY64_SUITE: OK {count} sums, 3 rejection cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
