#!/usr/bin/env python3
"""
Standalone reproducible USB image builder for Anker Nebula Capsule II (D2421/DM8261) OOWOW.

Injects all files from an overlay directory (default: ./overlay) into the FAT16 `rescue`
partition of the official Khadas VIM1 base image (`vim1-oowow-260522.000-sd.img.gz`),
preserving MBR, reserved sectors, LABEL="rescue", and UUID=DEAD-BEEF, then runs a full
FAT16 filesystem integrity audit (and optional 7-Zip exact-case SHA-256 verification).

Zero third-party Python dependencies (standard library only).

Usage:
  python scripts/build_image.py \\
      --base /path/to/vim1-oowow-260522.000-sd.img.gz \\
      --overlay ./overlay \\
      --output ./nebula-capsule2-d2421-oowow-260522-v12-usb.img.gz
"""

import argparse
import datetime
import gzip
import hashlib
import os
import shutil
import struct
import subprocess
import tempfile

FAT_VALID_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789$%'-_@~`!(){}^#&")


def lfn_checksum(short11: bytes) -> int:
    assert len(short11) == 11
    s = 0
    for b in short11:
        s = (((s & 1) << 7) + (s >> 1) + b) & 0xFF
    return s


def dos_datetime(dt: datetime.datetime):
    year = max(1980, min(2107, dt.year))
    d = ((year - 1980) << 9) | (dt.month << 5) | dt.day
    t = (dt.hour << 11) | (dt.minute << 5) | (dt.second // 2)
    return t, d


def classify_fat_name(name: str):
    if name in (".", "..") or not name or name.startswith(".") or name.endswith(".") or " " in name:
        return True, None, 0
    parts = name.split(".")
    if len(parts) > 2:
        return True, None, 0
    base = parts[0]
    ext = parts[1] if len(parts) == 2 else ""
    if not (1 <= len(base) <= 8) or len(ext) > 3:
        return True, None, 0
    if any(ch.upper() not in FAT_VALID_CHARS for ch in base + ext):
        return True, None, 0
    base_has_lo = any("a" <= c <= "z" for c in base)
    base_has_up = any("A" <= c <= "Z" for c in base)
    ext_has_lo = any("a" <= c <= "z" for c in ext)
    ext_has_up = any("A" <= c <= "Z" for c in ext)
    if (base_has_lo and base_has_up) or (ext_has_lo and ext_has_up):
        return True, None, 0
    ntres = (0x08 if base_has_lo else 0) | (0x10 if ext_has_lo else 0)
    short11 = (base.upper().ljust(8) + ext.upper().ljust(3)).encode("ascii")
    return False, short11, ntres


def make_unique_short11(name: str, existing_shorts: set) -> bytes:
    stripped = name.lstrip(".")
    if "." in stripped:
        idx = stripped.rfind(".")
        raw_base, raw_ext = stripped[:idx], stripped[idx + 1 :]
    else:
        raw_base, raw_ext = stripped, ""
    clean_base = "".join(c.upper() for c in raw_base if c.upper() in FAT_VALID_CHARS) or "FILE"
    clean_ext = "".join(c.upper() for c in raw_ext if c.upper() in FAT_VALID_CHARS)[:3]

    for n in range(1, 1000000):
        tail = f"~{n}"
        b = clean_base[: 8 - len(tail)] + tail
        cand = (b.ljust(8) + clean_ext.ljust(3)).encode("ascii")
        if cand not in existing_shorts:
            return cand
    raise RuntimeError(f"Could not allocate unique 8.3 alias for {name!r}")


def build_lfn_entries(long_name: str, short11: bytes) -> list:
    chk = lfn_checksum(short11)
    u16 = [ord(ch) for ch in long_name]
    n_entries = (len(u16) + 12) // 13
    if len(u16) < n_entries * 13:
        u16.append(0x0000)
        while len(u16) < n_entries * 13:
            u16.append(0xFFFF)

    entries = []
    for seq in range(n_entries, 0, -1):
        chunk = u16[(seq - 1) * 13 : seq * 13]
        ent = bytearray(32)
        ent[0] = seq | (0x40 if seq == n_entries else 0)
        ent[1:11] = struct.pack("<5H", *chunk[0:5])
        ent[11] = 0x0F
        ent[12] = 0x00
        ent[13] = chk
        ent[14:26] = struct.pack("<6H", *chunk[5:11])
        ent[26:28] = b"\x00\x00"
        ent[28:32] = struct.pack("<2H", *chunk[11:13])
        entries.append(bytes(ent))
    return entries


class FAT16Image:
    def __init__(self, raw_bytes: bytearray, build_dt: datetime.datetime):
        self.img = raw_bytes
        mbr = self.img[:512]
        assert mbr[510:512] == b"\x55\xaa", "Invalid MBR signature"
        p1 = mbr[446:462]
        _, _, _, _, ptype, _, _, _, lba_start, lba_cnt = struct.unpack("<BBBBBBBBII", p1)
        assert ptype == 0x0E and lba_start == 3200, f"Unexpected P1: type=0x{ptype:x}, lba={lba_start}"
        self.part_off = lba_start * 512
        self.part_size = lba_cnt * 512

        bpb = self.img[self.part_off : self.part_off + 512]
        (
            self.bps,
            self.spc,
            self.rsvd,
            self.nfats,
            self.root_ents,
            tot16,
            self.media,
            self.spf,
            _,
            _,
            _,
            tot32,
        ) = struct.unpack("<HBHBHHBHHHII", bpb[11:36])
        self.tot_sectors = tot16 if tot16 else tot32
        self.vol_id = struct.unpack("<I", bpb[39:43])[0]
        self.vol_lbl = bpb[43:54]
        self.fs_type = bpb[54:62]
        assert self.bps == 512 and self.nfats == 2 and self.fs_type == b"FAT16   "
        assert self.vol_id == 0xDEADBEEF and self.vol_lbl == b"rescue     "

        self.cluster_size = self.bps * self.spc
        self.fat1_off = self.part_off + self.rsvd * self.bps
        self.fat2_off = self.fat1_off + self.spf * self.bps
        self.root_off = self.fat1_off + self.nfats * self.spf * self.bps
        self.root_size = self.root_ents * 32
        self.data_off = self.root_off + self.root_size
        self.max_cluster = 2 + (self.tot_sectors * self.bps - (self.data_off - self.part_off)) // self.cluster_size - 1

        fat_bytes = self.img[self.fat1_off : self.fat1_off + self.spf * self.bps]
        self.fat = list(struct.unpack(f"<{len(fat_bytes) // 2}H", fat_bytes))
        self.dos_time, self.dos_date = dos_datetime(build_dt)

    def cluster_offset(self, c: int) -> int:
        assert 2 <= c <= self.max_cluster, f"Invalid cluster {c}"
        return self.data_off + (c - 2) * self.cluster_size

    def get_chain(self, start_c: int) -> list:
        if start_c == 0:
            return []
        chain, seen, c = [], set(), start_c
        while 2 <= c < 0xFFF8:
            assert c not in seen, f"FAT cycle detected at cluster {c}"
            seen.add(c)
            chain.append(c)
            c = self.fat[c]
        return chain

    def free_chain(self, start_c: int):
        for c in self.get_chain(start_c):
            self.fat[c] = 0

    def alloc_clusters(self, count: int) -> list:
        if count == 0:
            return []
        out = []
        for c in range(2, self.max_cluster + 1):
            if self.fat[c] == 0:
                out.append(c)
                if len(out) == count:
                    break
        assert len(out) == count, f"Out of FAT16 space (needed {count} clusters)"
        for i, c in enumerate(out):
            self.fat[c] = out[i + 1] if i + 1 < count else 0xFFFF
            off = self.cluster_offset(c)
            self.img[off : off + self.cluster_size] = b"\x00" * self.cluster_size
        return out

    def write_data_to_new_chain(self, data: bytes) -> int:
        if len(data) == 0:
            return 0
        n_clus = (len(data) + self.cluster_size - 1) // self.cluster_size
        chain = self.alloc_clusters(n_clus)
        pos = 0
        for c in chain:
            off = self.cluster_offset(c)
            chunk = data[pos : pos + self.cluster_size]
            self.img[off : off + len(chunk)] = chunk
            if len(chunk) < self.cluster_size:
                self.img[off + len(chunk) : off + self.cluster_size] = b"\x00" * (self.cluster_size - len(chunk))
            pos += len(chunk)
        return chain[0]

    def read_dir_bytes(self, dir_cluster: int) -> tuple:
        if dir_cluster == 0:
            return bytes(self.img[self.root_off : self.root_off + self.root_size]), None
        chain = self.get_chain(dir_cluster)
        buf = bytearray()
        for c in chain:
            off = self.cluster_offset(c)
            buf.extend(self.img[off : off + self.cluster_size])
        return bytes(buf), chain

    def write_dir_bytes(self, dir_cluster: int, data: bytes, chain):
        if dir_cluster == 0:
            assert len(data) == self.root_size
            self.img[self.root_off : self.root_off + self.root_size] = data
            return
        needed = (len(data) + self.cluster_size - 1) // self.cluster_size
        if needed > len(chain):
            extra = self.alloc_clusters(needed - len(chain))
            self.fat[chain[-1]] = extra[0]
            chain = chain + extra
        assert len(data) == len(chain) * self.cluster_size
        for i, c in enumerate(chain):
            off = self.cluster_offset(c)
            self.img[off : off + self.cluster_size] = data[i * self.cluster_size : (i + 1) * self.cluster_size]

    def parse_dir_entries(self, raw: bytes) -> tuple:
        entries, existing_shorts = [], set()
        lfn_parts, lfn_chk = {}, None
        total_slots = len(raw) // 32
        end_slot = total_slots

        for idx in range(total_slots):
            ent = raw[idx * 32 : (idx + 1) * 32]
            first = ent[0]
            if first == 0x00:
                end_slot = idx
                break
            if first == 0xE5:
                lfn_parts, lfn_chk = {}, None
                continue
            attr = ent[11]
            if attr == 0x0F:
                seq, chk = ent[0] & 0x1F, ent[13]
                if ent[0] & 0x40:
                    lfn_parts, lfn_chk = {}, chk
                if chk == lfn_chk:
                    u16 = (
                        struct.unpack("<5H", ent[1:11])
                        + struct.unpack("<6H", ent[14:26])
                        + struct.unpack("<2H", ent[28:32])
                    )
                    chars = []
                    for code in u16:
                        if code in (0x0000, 0xFFFF):
                            break
                        chars.append(chr(code))
                    lfn_parts[seq] = "".join(chars)
                continue
            if attr & 0x08:
                lfn_parts, lfn_chk = {}, None
                continue

            short11 = ent[:11]
            existing_shorts.add(short11)
            ntres = ent[12]
            clus = struct.unpack_from("<H", ent, 26)[0]
            sz = struct.unpack_from("<I", ent, 28)[0]

            if lfn_parts and lfn_chk == lfn_checksum(short11):
                name = "".join(lfn_parts[k] for k in sorted(lfn_parts.keys()))
            else:
                base = short11[:8].decode("ascii", errors="replace").rstrip(" ")
                ext = short11[8:11].decode("ascii", errors="replace").rstrip(" ")
                if ntres & 0x08:
                    base = base.lower()
                if ntres & 0x10:
                    ext = ext.lower()
                name = f"{base}.{ext}" if ext else base

            entries.append({"name": name, "short11": short11, "attr": attr, "cluster": clus, "size": sz, "slot": idx})
            lfn_parts, lfn_chk = {}, None

        return entries, existing_shorts, end_slot

    def append_dir_record(self, dir_cluster: int, name: str, attr: int, first_cluster: int, size: int):
        raw, chain = self.read_dir_bytes(dir_cluster)
        _, existing_shorts, end_slot = self.parse_dir_entries(raw)

        needs_lfn, short11, ntres = classify_fat_name(name)
        if not needs_lfn and short11 in existing_shorts:
            needs_lfn, ntres = True, 0
        if needs_lfn:
            short11 = make_unique_short11(name, existing_shorts)
            lfn_ents = build_lfn_entries(name, short11)
        else:
            lfn_ents = []

        s_ent = bytearray(32)
        s_ent[0:11] = short11
        s_ent[11] = attr
        s_ent[12] = ntres
        struct.pack_into("<H", s_ent, 14, self.dos_time)
        struct.pack_into("<H", s_ent, 16, self.dos_date)
        struct.pack_into("<H", s_ent, 18, self.dos_date)
        struct.pack_into("<H", s_ent, 20, 0)
        struct.pack_into("<H", s_ent, 22, self.dos_time)
        struct.pack_into("<H", s_ent, 24, self.dos_date)
        struct.pack_into("<H", s_ent, 26, first_cluster)
        struct.pack_into("<I", s_ent, 28, size)

        new_recs = lfn_ents + [bytes(s_ent)]
        buf = bytearray(raw)
        needed_bytes = (end_slot + len(new_recs) + 1) * 32
        if needed_bytes > len(buf):
            if dir_cluster == 0:
                raise RuntimeError("FAT16 root directory full!")
            grow_clusters = ((needed_bytes - len(buf)) + self.cluster_size - 1) // self.cluster_size
            buf.extend(b"\x00" * (grow_clusters * self.cluster_size))

        for i, rec in enumerate(new_recs):
            off = (end_slot + i) * 32
            buf[off : off + 32] = rec

        self.write_dir_bytes(dir_cluster, bytes(buf), chain)

    def ensure_dir(self, path_parts: list) -> int:
        cur_c = 0
        for part in path_parts:
            raw, _ = self.read_dir_bytes(cur_c)
            entries, _, _ = self.parse_dir_entries(raw)
            found = next((e for e in entries if e["name"].lower() == part.lower()), None)
            if found is not None:
                assert found["attr"] & 0x10, f"Path component {part!r} exists as file!"
                cur_c = found["cluster"]
            else:
                new_c = self.alloc_clusters(1)[0]
                dot = bytearray(32)
                dot[0:11] = b".          "
                dot[11] = 0x10
                struct.pack_into("<HHHHH", dot, 14, self.dos_time, self.dos_date, self.dos_date, 0, self.dos_time)
                struct.pack_into("<HH", dot, 24, self.dos_date, new_c)

                dotdot = bytearray(32)
                dotdot[0:11] = b"..         "
                dotdot[11] = 0x10
                struct.pack_into("<HHHHH", dotdot, 14, self.dos_time, self.dos_date, self.dos_date, 0, self.dos_time)
                struct.pack_into("<HH", dotdot, 24, self.dos_date, cur_c)

                off = self.cluster_offset(new_c)
                self.img[off : off + 32] = dot
                self.img[off + 32 : off + 64] = dotdot

                self.append_dir_record(cur_c, part, 0x10, new_c, 0)
                cur_c = new_c
        return cur_c

    def put_file(self, rel_path: str, data: bytes):
        parts = [p for p in rel_path.replace("\\", "/").split("/") if p]
        dir_parts, fname = parts[:-1], parts[-1]
        dir_c = self.ensure_dir(dir_parts)
        raw, chain = self.read_dir_bytes(dir_c)
        entries, _, _ = self.parse_dir_entries(raw)
        existing = next((e for e in entries if e["name"].lower() == fname.lower()), None)

        if existing is not None:
            assert not (existing["attr"] & 0x10), f"Cannot overwrite directory {rel_path}"
            self.free_chain(existing["cluster"])
            new_first = self.write_data_to_new_chain(data)
            buf = bytearray(raw)
            off = existing["slot"] * 32
            struct.pack_into("<HH", buf, off + 22, self.dos_time, self.dos_date)
            struct.pack_into("<H", buf, off + 26, new_first)
            struct.pack_into("<I", buf, off + 28, len(data))
            self.write_dir_bytes(dir_c, bytes(buf), chain)
        else:
            new_first = self.write_data_to_new_chain(data)
            self.append_dir_record(dir_c, fname, 0x20, new_first, len(data))

    def flush_fats(self):
        fat_bytes = struct.pack(f"<{len(self.fat)}H", *self.fat)
        self.img[self.fat1_off : self.fat1_off + len(fat_bytes)] = fat_bytes
        self.img[self.fat2_off : self.fat2_off + len(fat_bytes)] = fat_bytes

    def audit_integrity(self):
        fat_len = self.spf * self.bps
        assert self.img[self.fat1_off : self.fat1_off + fat_len] == self.img[self.fat2_off : self.fat2_off + fat_len], "FAT1 != FAT2!"
        bpb = self.img[self.part_off : self.part_off + 512]
        assert struct.unpack("<I", bpb[39:43])[0] == 0xDEADBEEF, "UUID changed!"
        assert bpb[43:54] == b"rescue     ", "LABEL changed!"

        claimed = {}
        file_count = 0

        def walk(dir_c, prefix):
            nonlocal file_count
            if dir_c != 0:
                for c in self.get_chain(dir_c):
                    assert c not in claimed, f"Cross-linked dir cluster {c}"
                    claimed[c] = f"DIR:{prefix}"
            raw, _ = self.read_dir_bytes(dir_c)
            entries, shorts, _ = self.parse_dir_entries(raw)
            assert len(shorts) == len(entries), f"Duplicate 8.3 short name in {prefix}!"
            for e in entries:
                if e["name"] in (".", ".."):
                    continue
                full = f"{prefix}/{e['name']}" if prefix else e["name"]
                if e["attr"] & 0x10:
                    walk(e["cluster"], full)
                else:
                    file_count += 1
                    ch = self.get_chain(e["cluster"])
                    expected = (e["size"] + self.cluster_size - 1) // self.cluster_size if e["size"] else 0
                    assert len(ch) == expected, f"{full}: cluster count mismatch"
                    for c in ch:
                        assert c not in claimed, f"Cross-linked file cluster {c}"
                        claimed[c] = full

        walk(0, "")
        for c in range(2, self.max_cluster + 1):
            if self.fat[c] != 0:
                assert c in claimed, f"Orphan FAT cluster {c}!"

        used_mb = len(claimed) * self.cluster_size / (1024 * 1024)
        free_mb = (self.max_cluster - 1 - len(claimed)) * self.cluster_size / (1024 * 1024)
        print(f"  [FAT16 AUDIT PASSED] files={file_count}, clusters={len(claimed)} ({used_mb:.2f} MiB used, {free_mb:.2f} MiB free)")


def main():
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description="Build standalone D2421 OOWOW flashable USB .img.gz")
    ap.add_argument("--base", "-b", required=True, help="Path to official vim1-oowow-260522.000-sd.img.gz")
    ap.add_argument("--overlay", default=os.path.join(repo_root, "overlay"), help="Overlay directory (default: ./overlay)")
    ap.add_argument("--output", "-o", default=os.path.join(repo_root, "nebula-capsule2-d2421-oowow-260522-v12-usb.img.gz"), help="Output .img.gz path")
    ap.add_argument("--allow-custom-easy-wifi", action="store_true", help="Allow non-default SSID/PASS in easy_wifi.txt")
    args = ap.parse_args()

    build_dt = datetime.datetime(2026, 11, 27, 12, 0, 0)
    print(f"1. Reading base image: {args.base}")
    with gzip.open(args.base, "rb") as f:
        raw = bytearray(f.read())
    assert len(raw) == 67108864, f"Unexpected base image size: {len(raw)} (expected 67108864)"

    fat = FAT16Image(raw, build_dt)
    print("2. Auditing base FAT16 image...")
    fat.audit_integrity()

    injected = {}
    for root, dirs, files in os.walk(args.overlay):
        dirs.sort()
        for fn in sorted(files):
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, args.overlay).replace("\\", "/")
            if rel.lower() == "rescue/config/wifi":
                raise RuntimeError("SAFETY ABORT: Personal rescue/config/wifi found in overlay!")
            data = open(full, "rb").read()
            if rel.lower() == "rescue/config/easy_wifi.txt" and not args.allow_custom_easy_wifi:
                txt = data.decode("utf-8")
                assert "ENABLED=1" in txt and "SSID=oowow" in txt and "PASS=12345678" in txt, (
                    "SAFETY ABORT: easy_wifi.txt is not default! Pass --allow-custom-easy-wifi to override."
                )
            injected[rel] = data

    print(f"3. Injecting {len(injected)} overlay files...")
    for rel, data in sorted(injected.items()):
        fat.put_file(rel, data)

    fat.flush_fats()
    print("4. Auditing patched FAT16 image...")
    fat.audit_integrity()

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    inner_name = os.path.basename(args.output)
    if inner_name.endswith(".gz"):
        inner_name = inner_name[:-3]

    with open(args.output, "wb") as fout:
        with gzip.GzipFile(
            filename=inner_name,
            mode="wb",
            compresslevel=9,
            fileobj=fout,
            mtime=int(build_dt.timestamp()),
        ) as gz:
            gz.write(fat.img)

    gz_bytes = open(args.output, "rb").read()
    print(f"5. Output: {args.output} ({len(gz_bytes):,} B / {len(gz_bytes) / 1024 / 1024:.2f} MiB)")
    print(f"   SHA256 (.img.gz): {hashlib.sha256(gz_bytes).hexdigest()}")
    print(f"   SHA256 (.img)   : {hashlib.sha256(bytes(fat.img)).hexdigest()}")

    if shutil.which("7z"):
        print("6. Running 7-Zip exact-case & SHA-256 verification...")
        with tempfile.TemporaryDirectory() as td:
            decomp = os.path.join(td, "verify.img")
            with gzip.open(args.output, "rb") as fin, open(decomp, "wb") as fout:
                b = fin.read()
                fout.write(b)
            assert b == bytes(fat.img), "Gzip roundtrip mismatch!"
            subprocess.run(["7z", "t", decomp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            rl = subprocess.run(["7z", "l", "-slt", decomp], capture_output=True, text=True, check=True)
            assert "Label = rescue" in rl.stdout and "ID = 3735928559" in rl.stdout
            exact_paths = {ln[7:].replace("\\", "/") for ln in rl.stdout.splitlines() if ln.startswith("Path = ")}
            exdir = os.path.join(td, "ex")
            subprocess.run(["7z", "x", "-y", f"-o{exdir}", decomp], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
            for rel, expected in sorted(injected.items()):
                assert rel in exact_paths, f"Missing/case mismatch: {rel}"
                assert open(os.path.join(exdir, rel.replace("/", os.sep)), "rb").read() == expected
            print(f"   [7-ZIP VERIFICATION PASSED] All {len(injected)} overlay files exact-case + SHA-256 verified!")
    else:
        print("6. (7z not in PATH; skipped optional 7-Zip cross-check)")


if __name__ == "__main__":
    main()
