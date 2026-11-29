#!/usr/bin/env python3
"""
Reproducible zero-dependency AArch64 ELF generator for `vpu_scale` (720 bytes).

Target: Amlogic S905X (Meson GXL) VPP OSD1 Hardware Free-Scaler on Anker Nebula Capsule II (D2421).
Purpose:
  Maps physical VPU register range 0xd0106000 (len 0x2000) via /dev/mem and programs
  S905X VPP_OSD_SC hardware free-scaler to apply 95.6% 16:9 underscan:
    1280x720 -> 1224x688 @ (+28, +16)
  Eliminates DLPC3435 DLP optical overscan globally across all TUIs, QR codes, and Rescue Shell.

Behavior on device:
  1. Dumps 17 VPU/OSD registers BEFORE scaling (68 bytes)
  2. Programs VPP_OSD_SC_* registers with DSB SY barriers
  3. Dumps 17 VPU/OSD registers AFTER scaling (68 bytes)
  4. Writes 136 bytes to stdout and exits 0 (exit 11 on openat error, 12 on mmap error)

Usage:
  python scripts/build_vpu_scale.py --output overlay/rescue/d2421/vpu_scale
  python scripts/build_vpu_scale.py --verify overlay/rescue/d2421/vpu_scale
"""

import argparse
import hashlib
import os
import struct
import sys


# --- Minimal AArch64 instruction encoders ---
def movz(rd, imm16, shift=0, sf=1):
    return (sf << 31) | (0b10 << 29) | (0b100101 << 23) | ((shift // 16) << 21) | (imm16 << 5) | rd


def movk(rd, imm16, shift=0, sf=1):
    return (sf << 31) | (0b11 << 29) | (0b100101 << 23) | ((shift // 16) << 21) | (imm16 << 5) | rd


def movn(rd, imm16, shift=0, sf=1):
    return (sf << 31) | (0b00 << 29) | (0b100101 << 23) | ((shift // 16) << 21) | (imm16 << 5) | rd


def mov_reg(rd, rm, sf=1):
    return (sf << 31) | (0b0101010000 << 21) | (rm << 16) | (31 << 5) | rd


def ldr_uoff32(rt, rn, off):
    assert off % 4 == 0 and 0 <= off // 4 <= 0xFFF
    return (0b10 << 30) | (0b11100101 << 22) | ((off // 4) << 10) | (rn << 5) | rt


def str_uoff32(rt, rn, off):
    assert off % 4 == 0 and 0 <= off // 4 <= 0xFFF
    return (0b10 << 30) | (0b11100100 << 22) | ((off // 4) << 10) | (rn << 5) | rt


def adr(rd, delta):
    return ((delta & 3) << 29) | (0b10000 << 24) | (((delta >> 2) & 0x7FFFF) << 5) | rd


def tbnz(rt, bit, delta):
    return (((bit >> 5) & 1) << 31) | (0b0110111 << 24) | ((bit & 0x1F) << 19) | (((delta >> 2) & 0x3FFF) << 5) | rt


def svc0():
    return 0xD4000001


def dsb_sy():
    return 0xD5033F9F


def load_u32(rd, val):
    ins = [movz(rd, val & 0xFFFF, 0, sf=0)]
    if (val >> 16) & 0xFFFF:
        ins.append(movk(rd, (val >> 16) & 0xFFFF, 16, sf=0))
    return ins


class Asm:
    def __init__(self):
        self.items = []

    def label(self, name):
        self.items.append(("L", name))

    def emit(self, *words):
        for w in words:
            self.items.append(("I", w))

    def fix(self, fn):
        self.items.append(("F", fn))

    def link(self, data_bytes, bss_size=0):
        labels, pc = {}, 0
        for kind, val in self.items:
            if kind == "L":
                labels[val] = pc
            else:
                pc += 4
        pad = (-pc) & 7
        labels["_DATA"] = pc + pad
        labels["_BSS"] = pc + pad + len(data_bytes)
        words, pc = [], 0
        for kind, val in self.items:
            if kind == "L":
                continue
            words.append(val if kind == "I" else val(pc, labels))
            pc += 4
        code = b"".join(struct.pack("<I", w) for w in words)
        payload = code + b"\x00" * pad + data_bytes
        vbase, eoff = 0x400000, 0x80
        filesz = eoff + len(payload)
        memsz = filesz + bss_size
        ehdr = struct.pack(
            "<16sHHIQQQIHHHHHH",
            b"\x7fELF\x02\x01\x01" + b"\x00" * 9,
            2,
            183,
            1,
            vbase + eoff,
            64,
            0,
            0,
            64,
            56,
            1,
            0,
            0,
            0,
        )
        phdr = struct.pack("<IIQQQQQQ", 1, 7, 0, vbase, vbase, filesz, memsz, 0x1000)
        return ehdr + phdr + b"\x00" * (eoff - 120) + payload


# --- Exact D2421 hardware scaler parameters (1280x720 -> 1224x688 @ +28,+16) ---
SRC_W, SRC_H = 1280, 720
DST_X1, DST_X2 = 28, 1252  # dst_w = 1224 (28 px L/R margin)
DST_Y1, DST_Y2 = 16, 704   # dst_h = 688  (16 px T/B margin)
DST_W = DST_X2 - DST_X1
DST_H = DST_Y2 - DST_Y1

REG_SCI_WH_M1 = (((SRC_W - 1) & 0x1FFF) << 16) | ((SRC_H - 1) & 0x1FFF)
REG_SCO_H = ((DST_X1 & 0xFFF) << 16) | ((DST_X2 - 1) & 0xFFF)
REG_SCO_V = ((DST_Y1 & 0xFFF) << 16) | ((DST_Y2 - 1) & 0xFFF)
REG_VSC_STEP = (((SRC_H << 20) // DST_H) & 0xFFFFFF) << 4
REG_HSC_STEP = (((SRC_W << 18) // DST_W) & 0x3FFFFF) << 6
REG_VSC_CTRL0 = 0x01000124
REG_HSC_CTRL0 = 0x00400124
REG_SC_CTRL0 = 0x0000000C

# Register offsets relative to mmap base 0xd0106000 (len 0x2000)
DUMP_OFFS = [
    0x0840,  # VIU_OSD1_CTRL_STAT     (0xd0106840)
    0x08B4,  # VIU_OSD1_CTRL_STAT2    (0xd01068b4)
    0x086C,  # VIU_OSD1_BLK0_CFG_W0   (0xd010686c)
    0x0870,  # VIU_OSD1_BLK0_CFG_W1   (0xd0106870)
    0x0874,  # VIU_OSD1_BLK0_CFG_W2   (0xd0106874)
    0x0878,  # VIU_OSD1_BLK0_CFG_W3   (0xd0106878)
    0x084C,  # VIU_OSD1_BLK0_CFG_W4   (0xd010684c)
    0x1700,  # VPP_OSD_VSC_PHASE_STEP (0xd0107700)
    0x1704,  # VPP_OSD_VSC_INI_PHASE  (0xd0107704)
    0x1708,  # VPP_OSD_VSC_CTRL0      (0xd0107708)
    0x170C,  # VPP_OSD_HSC_PHASE_STEP (0xd010770c)
    0x1710,  # VPP_OSD_HSC_INI_PHASE  (0xd0107710)
    0x1714,  # VPP_OSD_HSC_CTRL0      (0xd0107714)
    0x1720,  # VPP_OSD_SC_CTRL0       (0xd0107720)
    0x1724,  # VPP_OSD_SCI_WH_M1      (0xd0107724)
    0x1728,  # VPP_OSD_SCO_H_START_END(0xd0107728)
    0x172C,  # VPP_OSD_SCO_V_START_END(0xd010772c)
]


def build_vpu_scale() -> bytes:
    a = Asm()
    # openat(-100, "/dev/mem", O_RDWR|O_SYNC=0x101002, 0)
    a.emit(movn(0, 99, 0, sf=1))
    a.fix(lambda pc, L: adr(1, L["_DATA"] - pc))
    a.emit(*load_u32(2, 0x101002))
    a.emit(movz(3, 0), movz(8, 56), svc0())
    a.fix(lambda pc, L: tbnz(0, 63, L["e1"] - pc))
    a.emit(mov_reg(19, 0))
    # mmap(0, 0x2000, PROT_READ|PROT_WRITE=3, MAP_SHARED=1, fd, 0xd0106000)
    a.emit(movz(0, 0), movz(1, 0x2000), movz(2, 3), movz(3, 1), mov_reg(4, 19))
    a.emit(movz(5, 0x6000), movk(5, 0xD010, 16), movz(8, 222), svc0())
    a.fix(lambda pc, L: tbnz(0, 63, L["e2"] - pc))
    a.emit(mov_reg(20, 0))
    a.fix(lambda pc, L: adr(21, L["_BSS"] - pc))

    # 1. Dump 17 regs BEFORE -> bss[0..67]
    for i, off in enumerate(DUMP_OFFS):
        a.emit(ldr_uoff32(0, 20, off))
        a.emit(str_uoff32(0, 21, i * 4))

    # 2. Program VPP OSD1 Free-Scaler cleanly
    writes = [
        (0x1720, 0x00000000),
        (0x1724, REG_SCI_WH_M1),
        (0x1728, REG_SCO_H),
        (0x172C, REG_SCO_V),
        (0x1704, 0x00000000),
        (0x1700, REG_VSC_STEP),
        (0x1710, 0x00000000),
        (0x170C, REG_HSC_STEP),
        (0x1714, REG_HSC_CTRL0),
        (0x1708, REG_VSC_CTRL0),
        (0x1720, REG_SC_CTRL0),
    ]
    for off, val in writes:
        a.emit(*load_u32(0, val))
        a.emit(str_uoff32(0, 20, off))
        a.emit(dsb_sy())

    # 3. Dump 17 regs AFTER -> bss[68..135]
    base_after = len(DUMP_OFFS) * 4
    for i, off in enumerate(DUMP_OFFS):
        a.emit(ldr_uoff32(0, 20, off))
        a.emit(str_uoff32(0, 21, base_after + i * 4))

    # 4. write(1, bss, 136) & exit_group(0)
    a.emit(movz(0, 1), mov_reg(1, 21), movz(2, base_after * 2), movz(8, 64), svc0())
    a.emit(movz(0, 0), movz(8, 94), svc0())
    a.label("e1")
    a.emit(movz(0, 11), movz(8, 94), svc0())
    a.label("e2")
    a.emit(movz(0, 12), movz(8, 94), svc0())
    return a.link(b"/dev/mem\x00" + b"\x00" * 7, bss_size=256)


def main():
    ap = argparse.ArgumentParser(description="Build or verify 720-byte D2421 vpu_scale AArch64 ELF.")
    ap.add_argument("--output", "-o", help="Write ELF binary to this path")
    ap.add_argument("--verify", "-v", help="Verify existing binary matches generated ELF byte-for-byte")
    args = ap.parse_args()

    elf = build_vpu_scale()
    sha = hashlib.sha256(elf).hexdigest()
    print(f"Generated vpu_scale: {len(elf)} bytes, SHA256={sha}")

    if args.output:
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "wb") as f:
            f.write(elf)
        os.chmod(args.output, 0o755)
        print(f"Wrote: {args.output}")

    if args.verify:
        actual = open(args.verify, "rb").read()
        if actual != elf:
            print(f"MISMATCH against {args.verify} (actual SHA256={hashlib.sha256(actual).hexdigest()})", file=sys.stderr)
            sys.exit(1)
        print(f"[VERIFIED] Exact byte-for-byte match with {args.verify}")


if __name__ == "__main__":
    main()
