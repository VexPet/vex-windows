"""Tiny QR encoder (byte mode, ECC L, versions 1-5). Stdlib only."""
from __future__ import annotations

# GF(256) for Reed-Solomon, primitive 0x11d.
_EXP = [0] * 512
_LOG = [0] * 256
x = 1
for i in range(255):
    _EXP[i] = x
    _LOG[x] = i
    x <<= 1
    if x & 0x100:
        x ^= 0x11D
for i in range(255, 512):
    _EXP[i] = _EXP[i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(nsym: int) -> list[int]:
    g = [1]
    for i in range(nsym):
        g = _rs_mul(g, [1, _EXP[i]])
    return g


def _rs_mul(p: list[int], q: list[int]) -> list[int]:
    r = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        for j, b in enumerate(q):
            r[i + j] ^= _gf_mul(a, b)
    return r


def _rs_encode(data: list[int], nsym: int) -> list[int]:
    gen = _rs_generator(nsym)
    ecc = [0] * nsym
    for byte in data:
        coef = byte ^ ecc[0]
        ecc = ecc[1:] + [0]
        if coef:
            for i in range(nsym):
                ecc[i] ^= _gf_mul(gen[i + 1], coef)
    return ecc


# Version -> (size, data_bytes, ecc_bytes, alignment_centers)
# ECC L, single block for versions 1-5.
_VERSIONS = {
    1: (21, 19, 7, ()),
    2: (25, 34, 10, (18,)),
    3: (29, 55, 15, (22,)),
    4: (33, 80, 20, (26,)),
    5: (37, 108, 26, (30,)),
    6: (41, 136, 18, (34,)),  # 2 blocks of 68 data + 18 ecc
}

# version -> (block_count, data_per_block, ecc_per_block)
_BLOCKS = {
    1: (1, 19, 7),
    2: (1, 34, 10),
    3: (1, 55, 15),
    4: (1, 80, 20),
    5: (1, 108, 26),
    6: (2, 68, 18),
}


def _bits_to_bytes(bits: list[int]) -> list[int]:
    while len(bits) % 8:
        bits.append(0)
    out = []
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        out.append(v)
    return out


def _data_codewords(payload: bytes, version: int) -> list[int]:
    size, data_len, _ecc, _al = _VERSIONS[version]
    bits: list[int] = []
    # byte mode
    bits.extend([0, 1, 0, 0])
    length_bits = 8 if version < 10 else 16
    n = len(payload)
    for i in range(length_bits - 1, -1, -1):
        bits.append((n >> i) & 1)
    for byte in payload:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    # terminator
    bits.extend([0] * min(4, data_len * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    words = _bits_to_bytes(bits)
    pad = (0xEC, 0x11)
    i = 0
    while len(words) < data_len:
        words.append(pad[i % 2])
        i += 1
    return words[:data_len]


def _finder(mod: list[list[int]], r: int, c: int) -> None:
    for y in range(-1, 8):
        for x in range(-1, 8):
            rr, cc = r + y, c + x
            if 0 <= rr < len(mod) and 0 <= cc < len(mod):
                if 0 <= y <= 6 and 0 <= x <= 6:
                    edge = y in (0, 6) or x in (0, 6)
                    core = 2 <= y <= 4 and 2 <= x <= 4
                    mod[rr][cc] = 1 if (edge or core) else 0
                else:
                    mod[rr][cc] = 0  # separator


def _alignment(mod: list[list[int]], r: int, c: int) -> None:
    for y in range(-2, 3):
        for x in range(-2, 3):
            mod[r + y][c + x] = 1 if (y in (-2, 2) or x in (-2, 2) or (x == 0 and y == 0)) else 0


def _reserved(size: int, alignments: tuple[int, ...]) -> list[list[bool]]:
    res = [[False] * size for _ in range(size)]

    def mark(r: int, c: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            res[r][c] = True

    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for y in range(-1, 8):
            for x in range(-1, 8):
                mark(r0 + y, c0 + x)
    for a in alignments:
        for y in range(-2, 3):
            for x in range(-2, 3):
                mark(a + y, a + x) if False else mark(6 + 0, 0)  # dummy
        for y in range(-2, 3):
            for x in range(-2, 3):
                mark(a + y, a + x)
    for i in range(size):
        mark(6, i)
        mark(i, 6)
    # format info
    for i in range(9):
        mark(8, i)
        mark(i, 8)
    for i in range(8):
        mark(8, size - 1 - i)
        mark(size - 1 - i, 8)
    mark(8, size - 8)  # dark module is later; still reserved via timing/format
    return res


def _place_timing(mod: list[list[int]]) -> None:
    size = len(mod)
    for i in range(size):
        if mod[6][i] == -1:
            mod[6][i] = 1 if i % 2 == 0 else 0
        if mod[i][6] == -1:
            mod[i][6] = 1 if i % 2 == 0 else 0


def _bch_format(ecc_l_mask: int) -> int:
    # 5-bit data: ecc(2)=01 for L, mask(3)
    data = ecc_l_mask << 10
    rem = data
    for i in range(14, 9, -1):
        if rem & (1 << i):
            rem ^= 0x537 << (i - 10)
    return (ecc_l_mask << 10 | rem) ^ 0x5412


def _place_format(mod: list[list[int]], mask: int) -> None:
    bits = _bch_format((0b01 << 3) | mask)
    size = len(mod)
    # walk the 15 bits, MSB first
    coords_a = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
    coords_b = [(size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
                (size - 5, 8), (size - 6, 8), (size - 7, 8),
                (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
                (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1)]
    for i, (r, c) in enumerate(coords_a):
        mod[r][c] = (bits >> (14 - i)) & 1
    for i, (r, c) in enumerate(coords_b):
        mod[r][c] = (bits >> (14 - i)) & 1


def _mask_fn(mask: int):
    fns = [
        lambda r, c: (r + c) % 2 == 0,
        lambda r, c: r % 2 == 0,
        lambda r, c: c % 3 == 0,
        lambda r, c: (r + c) % 3 == 0,
        lambda r, c: (r // 2 + c // 3) % 2 == 0,
        lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
        lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
        lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
    ]
    return fns[mask]


def _place_data(mod: list[list[int]], reserved: list[list[bool]], data: list[int], mask: int) -> None:
    size = len(mod)
    bits: list[int] = []
    for b in data:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)
    idx = 0
    apply = _mask_fn(mask)
    upward = True
    c = size - 1
    while c > 0:
        if c == 6:
            c -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                cc = c + dc
                if reserved[r][cc] or mod[r][cc] != -1:
                    continue
                bit = bits[idx] if idx < len(bits) else 0
                idx += 1
                if apply(r, cc):
                    bit ^= 1
                mod[r][cc] = bit
        upward = not upward
        c -= 2


def encode_matrix(text: str, mask: int = 0) -> list[list[int]]:
    payload = text.encode("utf-8")
    version = None
    for v, (_s, data_len, _e, _a) in _VERSIONS.items():
        # 4 mode + 8 length + 4 terminator overhead, payload*8
        if data_len * 8 >= 4 + 8 + len(payload) * 8 + 4:
            version = v
            break
    if version is None:
        raise ValueError("text too long for this QR encoder")
    size, _dl, ecc_len, aligns = _VERSIONS[version]
    words = _data_codewords(payload, version)
    n_blocks, data_per, ecc_per = _BLOCKS[version]
    blocks = []
    for i in range(n_blocks):
        chunk = words[i * data_per:(i + 1) * data_per]
        blocks.append((chunk, _rs_encode(chunk, ecc_per)))
    stream = []
    for i in range(data_per):
        for chunk, _ecc in blocks:
            stream.append(chunk[i])
    for i in range(ecc_per):
        for _chunk, ecc in blocks:
            stream.append(ecc[i])
    reserved = _reserved(size, aligns)
    # Fix alignment reservation: don't reserve the actual (6,6) finder overlap wrongly.
    # Recompute reserved properly below by painting function patterns first.
    mod = [[-1] * size for _ in range(size)]
    _finder(mod, 0, 0)
    _finder(mod, 0, size - 7)
    _finder(mod, size - 7, 0)
    for a in aligns:
        # skip if overlaps finder
        if a <= 8:
            continue
        _alignment(mod, a, a)
    _place_timing(mod)
    mod[size - 8][8] = 1  # dark module
    # reserved = any cell already set
    reserved = [[mod[r][c] != -1 for c in range(size)] for r in range(size)]
    # also reserve format
    for i in range(9):
        reserved[8][i] = True
        reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True
    reserved[8][size - 8] = True
    _place_data(mod, reserved, stream, mask)
    _place_format(mod, mask)
    # fill any leftovers as 0
    for r in range(size):
        for c in range(size):
            if mod[r][c] == -1:
                mod[r][c] = 0
    return mod


def matrix_to_ascii(mod: list[list[int]], quiet: int = 2) -> str:
    size = len(mod)
    n = size + 2 * quiet
    lines = []
    for r in range(n):
        row = []
        for c in range(n):
            rr, cc = r - quiet, c - quiet
            on = 0 <= rr < size and 0 <= cc < size and mod[rr][cc]
            row.append("██" if on else "  ")
        lines.append("".join(row))
    return "\n".join(lines)
