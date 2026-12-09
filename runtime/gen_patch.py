#!/usr/bin/env python3
"""生成 revoke-keeptip-content 的补丁字节。

用法：python3 gen_patch.py <构建号> <wechat.dylib 的 arm64 切片> <输出 entries.json> [主程序的 arm64 切片]
（切片都要取自未打补丁的官方原版；lc_host 为 main 的构建必须给主程序切片）

加载模块的 load command 挂在哪里（lc_host）：
    dylib  挂在 wechat.dylib 上（4.2.0）
    main   挂在主程序 Contents/MacOS/WeChat 上（4.2.1 起）。4.2.1 的 libwxld 会先自己核对
           wechat.dylib 的依赖，不认识的库直接判失败（上报 error_code -700「dependency closure
           failed」），微信随即退出 255；主程序由 dyld 直接加载，不过这道检查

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
        text_end=0x15000, lc_host="main", branch_silent="33000014",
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


MAIN_BINARY = "Contents/MacOS/WeChat"


def weak_dylib_lc(name):
    name = name.encode() + b"\0"
    size = (24 + len(name) + 7) & ~7
    lc = struct.pack("<6I", 0x80000018, size, 24, 2, 0x10000, 0x10000) + name
    return lc.ljust(size, b"\0")


def first_section_offset(d):
    """所有 section 里最小的非零文件偏移：load command 只能长到这里。"""
    ncmds = struct.unpack_from("<I", d, 0x10)[0]
    p, m = 0x20, None
    for _ in range(ncmds):
        cmd, cs = struct.unpack_from("<2I", d, p)
        if cmd == 0x19:
            for k in range(struct.unpack_from("<I", d, p + 64)[0]):
                off = struct.unpack_from("<I", d, p + 72 + k * 80 + 48)[0]
                if off and (m is None or off < m):
                    m = off
        p += cs
    return m


def text_vmaddr(d):
    ncmds = struct.unpack_from("<I", d, 0x10)[0]
    p = 0x20
    for _ in range(ncmds):
        cmd, cs = struct.unpack_from("<2I", d, p)
        if cmd == 0x19 and d[p + 8:p + 24].rstrip(b"\0") == b"__TEXT":
            return struct.unpack_from("<Q", d, p + 24)[0]
        p += cs
    raise SystemExit("找不到 __TEXT")


def main():
    build, path, out = sys.argv[1], sys.argv[2], sys.argv[3]
    p = BUILDS[build]
    d = open(path, "rb").read()
    host = p.get("lc_host", "dylib")
    if host == "main":
        if len(sys.argv) < 5:
            raise SystemExit(f"{build} 的 load command 挂在主程序上，要给主程序的 arm64 切片")
        m = open(sys.argv[4], "rb").read()
    cave, slot_parse, slot_finalize = p["cave"], p["slot_parse"], p["slot_finalize"]

    s1 = stub(cave, slot_parse, lambda pc: [b(pc, p["parse_orig"])])
    orig_fin = struct.unpack_from("<I", d, p["finalize"])[0]
    s2 = stub(cave + 0x20, slot_finalize,
              lambda pc: [orig_fin, b(pc + 4, p["finalize"] + 4)])
    assert len(s1) <= 8 and len(s2) == 6
    blob = struct.pack("<8I", *(s1 + [0xD503201F] * (8 - len(s1))))
    blob += struct.pack("<%dI" % len(s2), *s2)

    assert cave + len(blob) <= p["text_end"], "桩位越过空白区"
    assert not any(d[cave:cave + len(blob)]), "桩位不是空的"

    if host == "main":
        # 主程序里模块在 Resources 下，按 @executable_path 找
        lc = weak_dylib_lc("@executable_path/../Resources/libwxar_tip.dylib")
        hd, base, limit = m, text_vmaddr(m), first_section_offset(m)
    else:
        lc = weak_dylib_lc("@loader_path/libwxar_tip.dylib")
        hd, base, limit = d, 0, p["text_end"]
    ncmds, szc = struct.unpack_from("<2I", hd, 0x10)
    end = 0x20 + szc
    assert end + len(lc) <= limit, "load command 放不下"
    assert not any(hd[end:limit]), "load command 后面的空白区不干净"
    hdr = struct.pack("<2I", ncmds + 1, szc + len(lc))

    e = []

    def add(a, new, old=None):
        old = old or d[a:a + len(new)]
        e.append(dict(arch="arm64", addr=hex(a), expected=[old.hex()], asm=new.hex()))

    def add_lc(off, new):
        x = dict(arch="arm64", addr=hex(base + off), expected=[hd[off:off + len(new)].hex()], asm=new.hex())
        if host == "main":
            x["binary"] = MAIN_BINARY
        e.append(x)

    # keeptip：分支保持 cbz（原字节写回），newmsgid 清零
    assert struct.unpack_from("<I", d, p["branch"])[0] & 0x7F000000 == 0x34000000, "分支不是 cbz"
    assert d[p["newmsgid"]:p["newmsgid"] + 4] == bytes.fromhex("60e600f9"), "newmsgid 写入点不符"
    # 分支点也接受 silent 改过的字节，这样从 silent 换过来时会被写回 cbz（与 revoke-keeptip 一致）
    e.append(dict(arch="arm64", addr=hex(p["branch"]),
                  expected=[d[p["branch"]:p["branch"] + 4].hex()] + ([p["branch_silent"]] if "branch_silent" in p else []),
                  asm=d[p["branch"]:p["branch"] + 4].hex()))
    add(p["newmsgid"], bytes.fromhex("7fe600f9"))
    # 条目顺序：桩 → load command → 头 → 跳转。apply 按文件分组写，同一文件内保持这个顺序
    #（load command 总在头之前，中途中断不会留下畸形头）；任何一步失败都会整体回滚
    add(cave, blob)
    add_lc(end, lc)
    add_lc(0x10, hdr)
    add(p["parse_call"], struct.pack("<I", b(p["parse_call"], cave, 0x94000000)))
    add(p["finalize"], struct.pack("<I", b(p["finalize"], cave + 0x20)))

    json.dump(e, open(out, "w"), indent=1)
    for x in e:
        print(x.get("binary", "wechat.dylib"), x["addr"], x["expected"][0][:32], "->", x["asm"][:64])


if __name__ == "__main__":
    main()
