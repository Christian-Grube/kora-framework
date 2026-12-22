"""A QR code for a short text, as rows of 0 and 1. Byte mode, error correction level M, versions 1 to 12.

KORA draws one thing with it: the setup link for an authenticator app (accounts.py). The dashboard loads
nothing from other origins, so the picture is made here and not by a service on the internet, which would
also get to see the secret.
"""
from __future__ import annotations

# version -> (error correction codewords per block, [(blocks, data codewords per block), ...]), level M
BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
          6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
          10: (26, [(4, 43), (1, 44)]), 11: (30, [(1, 50), (4, 51)]), 12: (22, [(6, 36), (2, 37)])}
ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
         9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58]}
MASKS = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0, lambda x, y: (x + y) % 3 == 0,
         lambda x, y: (x // 3 + y // 2) % 2 == 0, lambda x, y: x * y % 2 + x * y % 3 == 0,
         lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0, lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]


def _mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _divisor(degree: int) -> list[int]:
    out, root = [0] * (degree - 1) + [1], 1
    for _ in range(degree):
        for j in range(degree):
            out[j] = _mul(out[j], root)
            if j + 1 < degree:
                out[j] ^= out[j + 1]
        root = _mul(root, 2)
    return out


def _remainder(data: list[int], divisor: list[int]) -> list[int]:
    out = [0] * len(divisor)
    for b in data:
        factor = b ^ out.pop(0)
        out.append(0)
        for i, c in enumerate(divisor):
            out[i] ^= _mul(c, factor)
    return out


def _codewords(data: bytes, version: int) -> list[int]:
    ec, groups = BLOCKS[version]
    capacity = sum(n * size for n, size in groups)
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range(15 if version > 9 else 7, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, capacity * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(capacity - len(words))]
    divisor, blocks, at = _divisor(ec), [], 0
    for n, size in groups:
        for _ in range(n):
            part = words[at:at + size]
            at += size
            blocks.append((part, _remainder(part, divisor)))
    out = []
    for i in range(max(len(d) for d, _ in blocks)):
        out += [d[i] for d, _ in blocks if i < len(d)]
    for i in range(ec):
        out += [e[i] for _, e in blocks]
    return out


def _penalty(m: list[list[bool]]) -> int:
    size, total = len(m), 0
    for rows in (m, [list(c) for c in zip(*m)]):
        for row in rows:
            run, text = 1, "".join("1" if v else "0" for v in row)
            for i in range(1, size):
                run = run + 1 if row[i] == row[i - 1] else 1
                total += 3 if run == 5 else 1 if run > 5 else 0
            total += 40 * (text.count("10111010000") + text.count("00001011101"))
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                total += 3
    dark = sum(map(sum, m))
    return total + 10 * (abs(dark * 20 - size * size * 10) // (size * size))


def matrix(text: str) -> list[str]:
    """The code as rows of '0' and '1' (1 is dark), without the quiet zone. ValueError when the text is too long."""
    data = text.encode()
    version = next((v for v, (_, g) in BLOCKS.items() if len(data) <= sum(n * s for n, s in g) - (3 if v > 9 else 2)), None)
    if version is None:
        raise ValueError("the text is too long for a QR code of this size")
    size = version * 4 + 17
    m = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(x: int, y: int, dark: bool):
        m[y][x], fixed[y][x] = dark, True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    pos = ALIGN[version]
    for i, cx in enumerate(pos):
        for j, cy in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def fmt(mask: int):
        rem = mask                                   # level M has the format bits 00
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((mask << 10) | rem) ^ 0x5412
        bit = lambda i: bool((bits >> i) & 1)        # noqa: E731
        for i in range(6):
            put(8, i, bit(i))
        put(8, 7, bit(6)); put(8, 8, bit(7)); put(7, 8, bit(8))
        for i in range(9, 15):
            put(14 - i, 8, bit(i))
        for i in range(8):
            put(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            put(8, size - 15 + i, bit(i))
        put(8, size - 8, True)

    fmt(0)                                           # reserves the places; the real bits follow with the mask
    if version >= 7:
        rem = version
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (version << 12) | rem
        for i in range(18):
            a, b, dark = size - 11 + i % 3, i // 3, bool((bits >> i) & 1)
            put(a, b, dark)
            put(b, a, dark)
    words, i = _codewords(data, version), 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fixed[y][x] and i < len(words) * 8:
                    m[y][x] = bool((words[i >> 3] >> (7 - (i & 7))) & 1)
                    i += 1
        right -= 2
    best = None
    for mask, rule in enumerate(MASKS):
        for y in range(size):
            for x in range(size):
                if not fixed[y][x] and rule(x, y):
                    m[y][x] = not m[y][x]
        fmt(mask)
        score = _penalty(m)
        if best is None or score < best[0]:
            best = (score, ["".join("1" if v else "0" for v in row) for row in m])
        for y in range(size):                        # take the mask off again for the next one
            for x in range(size):
                if not fixed[y][x] and rule(x, y):
                    m[y][x] = not m[y][x]
    return best[1]
