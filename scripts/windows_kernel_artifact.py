"""Build kernel fixtures and inspect their PE images offline."""
from __future__ import annotations

import argparse
from pathlib import Path
import re
import struct
import sys
import tempfile

from redundant_work_support import run_bounded
from repo_support import require


ROOT = Path(__file__).resolve().parents[1]
KERNEL = "x86_64-windows-kernel"
MAX_BYTES = 16 * 1024 * 1024
SECTION_FLAGS = {
    b".text": 0x60000020, b".rdata": 0x40000040, b".data": 0xC0000040,
    b".idata": 0xC0000040, b".pdata": 0x40000040, b".xdata": 0x40000040,
    b".ouromap": 0x40000040, b".reloc": 0x42000040,
}


def checksum(image, offset):
    zeroed = image[:offset] + bytes(4) + image[offset + 4:]
    total = sum(word for word, in struct.iter_unpack("<H", zeroed + bytes(len(zeroed) % 2)))
    while total > 0xffff:
        total = (total & 0xffff) + (total >> 16)
    return total + len(image)


def read_sections(image, table, count, header_size, image_size):
    require(count == len(SECTION_FLAGS) and table + 40 * count <= header_size <= len(image),
            "invalid section table")
    sections = {}
    raw_end = header_size
    virtual_end = header_size
    for row in range(table, table + 40 * count, 40):
        name = image[row:row + 8].rstrip(b"\0")
        flags, = struct.unpack_from("<I", image, row + 36)
        require(name not in sections and SECTION_FLAGS.get(name) == flags,
                f"unexpected section or permissions for {name!r}")
        size, rva, raw_size, start = struct.unpack_from("<4I", image, row + 8)
        require(start >= raw_end and start % 512 == 0 and raw_size % 512 == 0
                and 0 < size <= raw_size and start + raw_size <= len(image),
                f"invalid file range for {name!r}")
        require(rva >= virtual_end and rva % 4096 == 0 and rva + size <= image_size,
                f"invalid virtual range for {name!r}")
        sections[name] = (rva, image[start:start + size])
        raw_end = start + raw_size
        virtual_end = rva + size
    require(raw_end == len(image) and ((virtual_end + 4095) & ~4095) == image_size,
            "section extents disagree with image size")
    return sections


def check_unwind(name, body, xdata, index):
    require(0 <= index <= len(xdata) - 4 and index % 4 == 0, f"invalid unwind RVA for {name!r}")
    version, prolog, slots, frame = struct.unpack_from("<4B", xdata, index)
    require(version == 1 and frame == 0 and prolog < len(body)
            and index + 4 + 4 * ((slots + 1) // 2) <= len(xdata), f"invalid unwind record for {name!r}")
    require(body.startswith(bytes.fromhex("48 81 ec")) and prolog == 7, f"unexpected frame prolog for {name!r}")
    allocation, = struct.unpack_from("<I", body, 3)
    require(32 <= allocation < 4096 and allocation % 16 == 8, f"invalid fixture stack allocation for {name!r}")
    if allocation <= 128:
        expected = bytes((7, 2 | ((allocation // 8 - 1) << 4)))
    else:
        expected = struct.pack("<BBH", 7, 1, allocation // 8)
    require(slots * 2 == len(expected) and xdata[index + 4:index + 4 + len(expected)] == expected,
            f"unwind stack allocation differs from machine code for {name!r}")


def function_bodies(sections, entry):
    text_rva, text = sections[b".text"]
    _, pdata = sections[b".pdata"]
    xdata_rva, xdata = sections[b".xdata"]
    _, names = sections[b".ouromap"]
    signature, version, count = struct.unpack_from("<8sII", names)
    require(signature == b"OUROMAP\0" and version == 1 and count > 0 and count * 12 == len(pdata),
            "invalid function map or exception table")
    offset = 16
    previous_end = text_rva
    functions = {}
    addresses = {}
    entry_name = None
    for begin, end, unwind in struct.iter_unpack("<III", pdata):
        _, map_begin, map_end, name_size = struct.unpack_from("<4I", names, offset)
        offset += 16
        name = names[offset:offset + name_size]
        offset += (name_size + 3) & ~3
        require(0 < name_size == len(name) and offset <= len(names) and name not in functions
                and (begin, end) == (map_begin, map_end)
                and previous_end <= begin < end <= text_rva + len(text), "invalid mapped function range")
        body = text[begin - text_rva:end - text_rva]
        check_unwind(name, body, xdata, unwind - xdata_rva)
        functions[name] = body
        addresses[name] = begin
        if begin == entry:
            entry_name = name
        previous_end = end
    require(offset == len(names) and entry_name == b"DriverEntry",
            f"entry RVA does not select DriverEntry: {entry_name!r}")
    return functions, addresses


def check_records(functions, addresses):
    def symbol(name):
        matches = [key for key in functions if re.fullmatch(rb"_ouro_m_[0-9]+_" + name.encode(), key)]
        require(len(matches) == 1, f"expected one function for {name}")
        return matches[0]

    def access(name, *encodings):
        body = functions[symbol(name)]
        for encoding in encodings:
            require(body.count(bytes.fromhex(encoding)) == 1, f"{name}: expected one {encoding}")

    def call(name, target, offset=None):
        source = symbol(name)
        body = functions[source]
        position = body.index(b"\xe8")
        delta, = struct.unpack_from("<i", body, position + 1)
        require(addresses[source] + position + 5 + delta == addresses[symbol(target)], f"{name}: wrong callee")
        if offset is not None:
            require(body[:position].endswith(b"\xb8" + struct.pack("<I", offset) + b"\x48\x89\xc2"),
                    f"{name}: expected byte offset {offset}")

    add_eight = "41 ba 08 00 00 00 4c 01 d0"
    access("kernel_length_at", "0f b7 00")
    call("kernel_unicode_length", "kernel_length_at", 0)
    call("kernel_unicode_maximum_length", "kernel_length_at", 2)
    access("kernel_unicode_buffer", add_eight, "48 8b 00")
    access("kernel_list_flink", "48 8b 00")
    access("kernel_list_blink", add_eight)
    call("kernel_list_blink", "kernel_list_flink")
    access("raw_load_word_at", "8b 00 89")
    call("kernel_io_status", "raw_load_word_at", 0)
    access("raw_load_size_at", "48 8b 00")
    call("kernel_io_information", "raw_load_size_at", 8)


def check_relocations(sections):
    _, relocations = sections[b".reloc"]
    offset = 0
    previous_page = -1
    while offset < len(relocations):
        page, block = struct.unpack_from("<II", relocations, offset)
        require(previous_page < page and page % 4096 == 0 and block >= 12 and block % 4 == 0
                and offset + block <= len(relocations), "invalid relocation block")
        require(any(rva <= page < rva + len(data) for rva, data in sections.values()),
                "relocation page is outside all sections")
        for value, in struct.iter_unpack("<H", relocations[offset + 8:offset + block]):
            if value:
                address = page + (value & 0xfff)
                require(value >> 12 == 10 and any(rva <= address and address + 8 <= rva + len(data)
                                                   for rva, data in sections.values()), "invalid DIR64 relocation")
        previous_page = page
        offset += block


def inspect_image(path):
    require(512 <= path.stat().st_size <= MAX_BYTES, f"unexpected fixture size for {path.name}")
    image = path.read_bytes()
    pe, = struct.unpack_from("<I", image, 60)
    require(image[:2] == b"MZ" and 64 <= pe <= len(image) - 24 and image[pe:pe + 4] == b"PE\0\0",
            "missing DOS or PE signature")
    machine, count, _, _, _, size, flags = struct.unpack_from("<HHIIIHH", image, pe + 4)
    require(machine == 0x8664 and flags == 0x1022 and size == 240, "unexpected AMD64 image header")
    optional = pe + 24
    require(optional + size <= len(image) and struct.unpack_from("<H", image, optional) == (0x20b,),
            "missing PE32+ optional header")
    entry, = struct.unpack_from("<I", image, optional + 16)
    image_size, header_size, stored_checksum, subsystem, dll_flags = struct.unpack_from("<IIIHH", image, optional + 56)
    require(subsystem == 1 and dll_flags == 0x160 and image[optional + 72:optional + 104] == bytes(32),
            "expected native subsystem with ASLR, NX and no process stack or heap")
    require(struct.unpack_from("<II", image, optional + 32) == (4096, 512), "unexpected PE alignment")
    require(stored_checksum == checksum(image, optional + 64), "PE checksum mismatch")
    sections = read_sections(image, optional + size, count, header_size, image_size)
    require(struct.unpack_from("<I", image, optional + 108) == (16,), "unexpected directory count")
    directories = list(struct.iter_unpack("<II", image[optional + 112:optional + size]))
    expected = [(0, 0)] * 16
    for index, name in ((3, b".pdata"), (5, b".reloc")):
        rva, data = sections[name]
        expected[index] = (rva, len(data))
    require(directories == expected, "expected only exception and base relocation directories")
    check_relocations(sections)
    functions, addresses = function_bodies(sections, entry)
    return functions, addresses, sections[b".text"]


def check_memory(functions):
    fence = bytes.fromhex("0f ae f0")
    transfers = {8: ("0f b6 01", "88 11"), 16: ("0f b7 01", "66 89 11"),
                 32: ("8b 01", "89 11"), 64: ("48 8b 01", "48 89 11")}
    vectors = {fence: "barrier"}
    for width, pair in transfers.items():
        for name, encoding in zip(("read", "write"), pair, strict=True):
            operation = bytes.fromhex(encoding)
            vectors[operation] = f"{name}{width}"
            vectors[fence + operation + fence] = f"mmio-{name}{width}"
    for width, add, compare in ((32, "f0 0f c1 01", "f0 44 0f b1 01"),
                                (64, "f0 48 0f c1 01", "f0 4c 0f b1 01")):
        vectors[bytes.fromhex(add)] = f"xadd{width}"
        vectors[bytes.fromhex(compare)] = f"cmpxchg{width}"
    # Fenced accesses and 64-bit encodings contain shorter vectors.
    pattern = re.compile(b"|".join(re.escape(key) for key in sorted(vectors, key=len, reverse=True)))

    def check(name, expected):
        require(name.encode() in functions, f"missing {name} in function map")
        actual = [vectors[match] for match in pattern.findall(functions[name.encode()])]
        require(actual == expected, f"{name}: expected {expected}, observed {actual}")

    for width in transfers:
        check(f"kernel_memory_access_u{width}",
              [f"read{width}"] * 2 + [f"write{width}"] * 2 + ["barrier"]
              + [f"mmio-read{width}"] * 2 + [f"mmio-write{width}"] * 2)
    for width in (32, 64):
        check(f"kernel_atomic_update_u{width}", [f"xadd{width}", f"cmpxchg{width}"])


def check_lifecycle(functions, addresses):
    entry = functions[b"DriverEntry"]
    require(b"DriverUnload" in functions, "missing local unload callback")
    require(entry[7:10] == bytes.fromhex("48 8d 05"), "missing RIP-relative unload address")
    offset, = struct.unpack_from("<i", entry, 10)
    require(addresses[b"DriverEntry"] + 14 + offset == addresses[b"DriverUnload"],
            "registered address does not select DriverUnload")
    store = bytes.fromhex("48 89 41 68")
    require(entry[14:18] == store and entry.count(store) == 1, "expected one write to DRIVER_OBJECT.DriverUnload")
    require(entry.endswith(bytes.fromhex("b8 00 00 00 00 48 81 c4 38 00 00 00 c3")),
            "DriverEntry must return STATUS_SUCCESS")
    require(functions[b"DriverUnload"].endswith(bytes.fromhex("48 81 c4 28 00 00 00 c3")),
            "DriverUnload must restore its frame and return")


def emulate_lifecycle(work, tools, addresses, text):
    nasm, qemu = tools
    start, code = text
    require(len(code) < 60 * 1024, "fixture exceeds the test ROM capacity")
    (work / "image.bin").write_bytes(code)
    source = ROOT / "tests/native_kernel/lifecycle.asm"
    assembly = run_bounded([str(nasm), "-f", "bin", "-Werror",
                            f"-DENTRY={addresses[b'DriverEntry'] - start}",
                            f"-DUNLOAD={addresses[b'DriverUnload'] - start}",
                            "-o", "test.rom", str(source)], work, timeout_seconds=10, memory_mib=256)
    require(assembly["status"] == "ok" and (work / "test.rom").stat().st_size == 65536,
            f"NASM {assembly['status']}: {assembly['stderr'][:1000]}")
    guest = run_bounded([str(qemu), "-machine", "pc", "-accel", "tcg,tb-size=16", "-cpu", "qemu64",
                         "-smp", "1", "-m", "32M", "-nodefaults", "-no-user-config", "-display", "none",
                         "-nic", "none", "-serial", "none", "-parallel", "none", "-monitor", "none",
                         "-no-reboot", "-bios", "test.rom", "-device", "isa-debug-exit,iobase=0xf4,iosize=0x04"],
                        work, timeout_seconds=15, memory_mib=768)
    # The runner classifies every nonzero exit as failed. QEMU encodes the guest result in that exit.
    require(guest["status"] == "failed" and guest["returncode"] == (42 << 1 | 1),
            f"emulated lifecycle {guest['status']} exit {guest['returncode']}: {guest['stderr'][:1000]}")
    print("WINDOWS_KERNEL_EMULATION: OK entry status, callback address, unload return, stack and object guards")


def build(producer, work, fixture, target=KERNEL, error=None, emulator=None):
    source = f"tests/native_kernel/{fixture}.ouro"
    output = work / (fixture + (".sys" if target == KERNEL else ".exe"))
    logical = output.relative_to(ROOT).as_posix()
    result = run_bounded([str(producer), "--coil-dispatch", "build", "--target", target, "--out", logical, source],
                         ROOT, timeout_seconds=240, memory_mib=3072, max_output_bytes=65536, max_file_bytes=MAX_BYTES)
    expected = ("failed", 1) if error else ("ok", 0)
    require((result["status"], result["returncode"]) == expected,
            f"{source} ({target}): {result['status']} exit {result['returncode']}: {result['stderr'][:1000]}")
    if error:
        require(result["stdout"] == "" and re.fullmatch(rf"coil: lower:{error}:[0-9]+\n", result["stderr"])
                and not output.exists(), f"{source} ({target}): invalid rejection: {result['stderr'][:1000]!r}")
        return
    require(result["stdout"] == logical + "\n" and result["stderr"] == "", f"{source}: invalid producer output")
    try:
        functions, addresses, text = inspect_image(output)
        if fixture == "lifecycle":
            check_lifecycle(functions, addresses)
            if emulator:
                emulate_lifecycle(work, emulator, addresses, text)
        else:
            require(bytes.fromhex("48 89 41 68") not in functions[b"DriverEntry"], "unexpected callback registration")
            if fixture == "memory":
                check_memory(functions)
                check_records(functions, addresses)
            else:
                require(bytes.fromhex("b8 01 00 00 c0") in functions[b"DriverEntry"], "expected STATUS_UNSUCCESSFUL")
    except (OSError, ValueError, struct.error) as exc:
        raise ValueError(f"{output.name}: {exc}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producer", type=Path, required=True, help="existing ouro-native-build command")
    parser.add_argument("--emulate", nargs=2, type=Path, metavar=("NASM", "QEMU"),
                        help="also exercise the two callbacks in an isolated x64 CPU emulator")
    args = parser.parse_args()
    try:
        producer = args.producer.resolve(strict=True)
        root = ROOT / "_build"
        root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="kernel-artifact-", dir=root) as directory:
            work = Path(directory)
            emulator = [path.resolve(strict=True) for path in args.emulate] if args.emulate else None
            build(producer, work, "lifecycle", emulator=emulator)
            build(producer, work, "entry")
            build(producer, work, "memory")
            build(producer, work, "wrong_entry", error="entry")
            build(producer, work, "wrong_pointer", error="entry")
            build(producer, work, "wrong_unload", error="entry")
            build(producer, work, "unused_import", error="call")
            build(producer, work, "memory", target="x86_64-windows", error="call")
    except (OSError, ValueError) as error:
        print(f"WINDOWS_KERNEL_ARTIFACT: FAIL {error}", file=sys.stderr)
        return 1
    print("WINDOWS_KERNEL_ARTIFACT: OK 3 inspected kernel images, 6 memory functions, 7 field readers, 5 rejected builds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
