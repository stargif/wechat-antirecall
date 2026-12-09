#!/usr/bin/env python3
"""生成 revoke-keeptip-content 的补丁字节。

用法：python3 gen_patch.py <构建号> <未打补丁的 arm64 切片> <输出 entries.json>

桩的布局（与 runtime/wxar_tip.cpp 的 kStub* 常量一致）：
    CAVE+0x00  桩 1：取值 → br；为 0 就跳回解析函数
    CAVE+0x20  桩 2：取值 → br；为 0 就重放原指令再跳回终结器
    CAVE+0x30  桩 2 里的「原始入口」（kFinalizeOrig）
"""
import json
import struct
import sys

BUILDS = {
    # 270416：4.2.0 App Store
    "270416": dict(
        branch=0x4666e98, newmsgid=0x4667638,
        parse_call=0x4666ba4, parse_orig=0x4666c28, finalize=0x4612e90,
        cave=0x16e00, slot_parse=0x9e27f00, slot_finalize=0x9e27f08,
        text_end=0x17000,
    ),
    # 270627：4.2.1 App Store
    "270627": dict(
        branch=0x4132260, newmsgid=0x4132638,
        parse_call=0x4132040, parse_orig=0x41320a8, finalize=0x40deefc,
        cave=0x14000, slot_parse=0x8a3b000, slot_finalize=0x8a3b008,
        text_end=0x15000,
    ),
}


def adrp(rd, pc, t):
    imm = ((t >> 12) - (pc >> 12)) & 0x1FFFFF
    return 0x90000000 | ((imm & 3) << 29) | ((imm >> 2) << 5) | rd


def ldr(rt, rn, off):
    return 0xF9400000 | ((off // 8) << 10) | (rn << 5) | rt


def cbz(rt, off):
    return 0xB4000000 | (((off // 4) & 0x7FFFF) << 5) | rt


def br(rn):
    return 0xD61F0000 | (rn << 5)


def b(pc, t, op=0x14000000):
    o = t - pc
    assert abs(o) < (1 << 27), hex(o)
    return op | ((o >> 2) & 0x3FFFFFF)


def stub(pc, slot, tail):
    w = [adrp(16, pc, slot), ldr(16, 16, slot & 0xFFF), cbz(16, 8), br(16)]
    return w + tail(pc + 16)


def main():
    build, path, out = sys.argv[1], sys.argv[2], sys.argv[3]
    p = BUILDS[build]
    d = open(path, "rb").read()
    cave, slot_parse, slot_finalize = p["cave"], p["slot_parse"], p["slot_finalize"]

    s1 = stub(cave, slot_parse, lambda pc: [b(pc, p["parse_orig"])])
    orig_fin = struct.unpack_from("<I", d, p["finalize"])[0]
    s2 = stub(cave + 0x20, slot_finalize,
              lambda pc: [orig_fin, b(pc + 4, p["finalize"] + 4)])
    assert len(s1) <= 8 and len(s2) == 6
    blob = struct.pack("<8I", *(s1 + [0xD503201F] * (8 - len(s1))))
    blob += struct.pack("<%dI" % len(s2), *s2)

    assert not any(d[cave:cave + len(blob)]), "桩位不是空的"
    name = b"@loader_path/libwxar_tip.dylib\0"
    size = (24 + len(name) + 7) & ~7
    lc = struct.pack("<6I", 0x80000018, size, 24, 2, 0x10000, 0x10000) + name
    lc = lc.ljust(size, b"\0")
    ncmds, szc = struct.unpack_from("<2I", d, 0x10)
    end = 0x20 + szc
    assert not any(d[end:p["text_end"]]), "load command 后面的空白区不干净"
    hdr = struct.pack("<2I", ncmds + 1, szc + size)

    e = []

    def add(a, new, old=None):
        old = old or d[a:a + len(new)]
        e.append(dict(arch="arm64", addr=hex(a), expected=[old.hex()], asm=new.hex()))

    # keeptip：分支保持 cbz（原字节写回），newmsgid 清零
    assert struct.unpack_from("<I", d, p["branch"])[0] & 0x7F000000 == 0x34000000, "分支不是 cbz"
    assert d[p["newmsgid"]:p["newmsgid"] + 4] == bytes.fromhex("60e600f9"), "newmsgid 写入点不符"
    add(p["branch"], d[p["branch"]:p["branch"] + 4])
    add(p["newmsgid"], bytes.fromhex("7fe600f9"))
    # 写入顺序：桩 → load command → 头 → 跳转，中途中断也不会留下畸形头
    add(cave, blob)
    add(end, lc)
    add(0x10, hdr)
    add(p["parse_call"], struct.pack("<I", b(p["parse_call"], cave, 0x94000000)))
    add(p["finalize"], struct.pack("<I", b(p["finalize"], cave + 0x20)))

    json.dump(e, open(out, "w"), indent=1)
    for x in e:
        print(x["addr"], x["expected"][0][:32], "->", x["asm"][:64])


if __name__ == "__main__":
    main()
