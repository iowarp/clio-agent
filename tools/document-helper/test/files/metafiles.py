"""Small EMFs, each with one picture that is transparent outside a red disc, over nothing."""

import io
import struct

from PIL import Image, ImageDraw

W, H = 200, 120


def rec(t, b=b""):
    b += b"\0" * (-len(b) % 4)
    return struct.pack("<II", t, 8 + len(b)) + b


def emf(records):
    body = b"".join(records) + rec(14, struct.pack("<III", 0, 16, 20))
    size = 108 + len(body)
    n = len(records) + 2
    hdr = struct.pack(
        "<II4i4iIIIIHHIIIiiii",
        1,
        108,
        0,
        0,
        W - 1,
        H - 1,
        0,
        0,
        int(W * 26.458),
        int(H * 26.458),
        0x464D4520,
        0x10000,
        size,
        n,
        4,
        0,
        0,
        0,
        0,
        1920,
        1080,
        508,
        286,
    )
    hdr += struct.pack("<III", 0, 0, 0) + struct.pack("<II", 508000, 286000)
    assert len(hdr) == 108, len(hdr)
    return hdr + body


disc = Image.new("L", (W, H), 0)
ImageDraw.Draw(disc).ellipse((20, 10, 120, 110), fill=255)


def bgra(pre, alpha=True):
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.paste((200, 40, 40, 255), mask=disc)
    d = im.transpose(Image.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
    return d


def bih(bpp, size, clr=0):
    return struct.pack("<IiiHHIIiiII", 40, W, H, 1, bpp, 0, size, 0, 0, clr, 0)


def bitblt(rop, hdr, bits):
    # EMR_STRETCHBLT 77: bounds,xDest..,rop,xSrc,ySrc,xform,bkcolor,usage,offBmi,cbBmi,offBits,cbBits,cxSrc,cySrc
    off = 8 + 16 + 16 + 4 + 8 + 24 + 4 + 4 + 16 + 8
    b = struct.pack(
        "<4i4iIii6fII4I2i",
        0,
        0,
        W - 1,
        H - 1,
        0,
        0,
        W,
        H,
        rop,
        0,
        0,
        1,
        0,
        0,
        1,
        0,
        0,
        0xFFFFFF,
        0,
        off,
        len(hdr),
        off + len(hdr),
        len(bits),
        W,
        H,
    )
    assert len(b) == off - 8, (len(b), off - 8)
    return rec(77, b + hdr + bits)


def stretchdi(rop, hdr, bits):
    off = 80
    b = struct.pack(
        "<4i6iIIIIII2i",
        0,
        0,
        W - 1,
        H - 1,
        0,
        0,
        0,
        0,
        W,
        H,
        off,
        len(hdr),
        off + len(hdr),
        len(bits),
        0,
        rop,
        W,
        H,
    )
    assert len(b) == off - 8, len(b)
    return rec(81, b + hdr + bits)


def alphablend(hdr, bits):
    off = 8 + 16 + 16 + 4 + 8 + 24 + 4 + 4 + 16 + 8
    b = struct.pack(
        "<4i4iIii6fII4I2i",
        0,
        0,
        W - 1,
        H - 1,
        0,
        0,
        W,
        H,
        0x01FF0000,
        0,
        0,
        1,
        0,
        0,
        1,
        0,
        0,
        0xFFFFFF,
        0,
        off,
        len(hdr),
        off + len(hdr),
        len(bits),
        W,
        H,
    )
    return rec(114, b + hdr + bits)


def transparentblt(color, hdr, bits):
    off = 8 + 16 + 16 + 4 + 8 + 24 + 4 + 4 + 16 + 8
    b = struct.pack(
        "<4i4iIii6fII4I2i",
        0,
        0,
        W - 1,
        H - 1,
        0,
        0,
        W,
        H,
        color,
        0,
        0,
        1,
        0,
        0,
        1,
        0,
        0,
        0xFFFFFF,
        0,
        off,
        len(hdr),
        off + len(hdr),
        len(bits),
        W,
        H,
    )
    return rec(116, b + hdr + bits)


def mask1():
    # white(1) outside, black(0) in disc: for SRCAND keeps background outside
    m = disc.point(lambda v: 0 if v else 255).convert("1").transpose(Image.FLIP_TOP_BOTTOM)
    row = (W + 31) // 32 * 4
    raw = m.tobytes()
    s = (W + 7) // 8
    bits = b"".join(raw[i * s : (i + 1) * s].ljust(row, b"\0") for i in range(H))
    return struct.pack(
        "<IiiHHIIiiII", 40, W, H, 1, 1, 0, len(bits), 0, 0, 2, 0
    ) + b"\0\0\0\0\xff\xff\xff\0", bits


def rgb24():
    im = Image.new("RGB", (W, H), (0, 0, 0))
    im.paste((200, 40, 40), mask=disc)
    bits = im.transpose(Image.FLIP_TOP_BOTTOM).tobytes("raw", "BGR", (W * 3 + 3) // 4 * 4)
    return bih(24, len(bits)), bits


def plus(png=False, pre=False):
    # EMF+ only: header, object(image bitmap), DrawImage, EOF
    def pr(t, f, d=b""):
        d += b"\0" * (-len(d) % 4)
        return struct.pack("<HHII", t, f, 12 + len(d), len(d)) + d

    if png:
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        im.paste((200, 40, 40, 255), mask=disc)
        o = io.BytesIO()
        im.save(o, "PNG")
        data = o.getvalue()
        bmp = struct.pack("<iiiII", 0, 0, 0, 0, 1) + data
    else:
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        im.paste((200, 40, 40, 255), mask=disc)
        data = im.tobytes("raw", "BGRA")
        bmp = struct.pack("<iiiII", W, H, W * 4, 0x000E200B if pre else 0x0026200A, 0) + data
    img = struct.pack("<II", 0xDBC01002, 1) + bmp
    recs = pr(0x4001, 1, struct.pack("<IIII", 0xDBC01002, 1, 96, 96))
    recs += pr(0x4008, 0x0500, img)
    # DrawImage: attrs id, srcunit, srcrect 4f, rect (compressed flag 0x4000 -> 4 shorts)
    recs += pr(0x401A, 0x4000, struct.pack("<Ii4f4h", 0xFFFFFFFF, 2, 0, 0, W, H, 0, 0, W, H))
    recs += pr(0x4002, 0)
    return rec(70, struct.pack("<I", 4 + len(recs)) + b"EMF+" + recs)


m = mask1()
c = rgb24()
a = bgra(True)
CASES = {
    "maskblt": emf([bitblt(0x8800C6, *m), bitblt(0xEE0086, *c)]),
    "maskdib": emf([stretchdi(0x8800C6, *m), stretchdi(0xEE0086, *c)]),
    "maskinvert": emf([stretchdi(0x660046, *c), stretchdi(0x8800C6, *m), stretchdi(0x660046, *c)]),
    "alphablend": emf([alphablend(bih(32, len(a)), a)]),
    "transparent": emf([transparentblt(0, *c)]),
    "dib32": emf([stretchdi(0xCC0020, bih(32, len(a)), a)]),
    "plusargb": emf([plus()]),
    "pluspargb": emf([plus(pre=True)]),
    "pluspng": emf([plus(png=True)]),
}
