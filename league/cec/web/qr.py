"""A QR code encoder: model 2, byte mode, error correction level M,
versions 1 to 10 (up to 213 bytes). Standard library only, written for the
spectator's access notice (docs/m5-spectator.md 9.7). A phone address such
as http://192.168.100.200:8765/ (28 bytes) fits version 3 (29 x 29).

    matrix = encode("http://192.168.0.12:8765/")   # list of rows of bools
    svg(matrix)                                     # black on white, 4-module border
    terminal(matrix, vt=True)                       # ANSI background colours

Steps (ISO/IEC 18004): data bits (mode 0100, length, bytes, terminator, pad
to a byte, pad bytes EC 11), Reed-Solomon over GF(256) with the primitive
polynomial 0x11D per block, interleaving, function patterns (finders,
separators, timing, alignment, dark module), zig-zag placement, the eight
masks scored with the four penalty rules, format information (BCH 0x537,
mask 0x5412) and, from version 7, version information (BCH 0x1F25).

QR Code is a registered trademark of DENSO WAVE INCORPORATED.
"""

# Level M: (EC codewords per block, [(blocks, data codewords per block), ...]).
EC_M = {
    1: (10, [(1, 16)]),
    2: (16, [(1, 28)]),
    3: (26, [(1, 44)]),
    4: (18, [(2, 32)]),
    5: (24, [(2, 43)]),
    6: (16, [(4, 27)]),
    7: (18, [(4, 31)]),
    8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
ALIGNMENT = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}
MAX_VERSION = 10
LEVEL_M_BITS = 0b00
FORMAT_GENERATOR = 0x537
FORMAT_MASK = 0x5412
VERSION_GENERATOR = 0x1F25


class QrError(ValueError):
    """The text does not fit version 10 at level M."""


# -- GF(256) and Reed-Solomon ----------------------------------------------------------------

_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _EXP[_LOG[a] + _LOG[b]]


def rs_generator(degree):
    """Coefficients (highest power first, leading 1 dropped) of
    prod_{i < degree} (x - alpha^i)."""
    poly = [1]
    for i in range(degree):
        out = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            out[j] ^= coef
            out[j + 1] ^= gf_mul(coef, _EXP[i])
        poly = out
    return poly[1:]


def rs_remainder(data, degree):
    """The `degree` error correction codewords of `data`."""
    generator = rs_generator(degree)
    rem = [0] * degree
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        for i, coef in enumerate(generator):
            rem[i] ^= gf_mul(coef, factor)
    return rem


# -- BCH codes of the format and version information ---------------------------------------------


def format_bits(mask, level_bits=LEVEL_M_BITS):
    """The 15-bit format information (after the 0x5412 mask)."""
    data = (level_bits << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * FORMAT_GENERATOR)
    return ((data << 10) | (rem & 0x3FF)) ^ FORMAT_MASK


def version_bits(version):
    """The 18-bit version information (versions 7 and up)."""
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * VERSION_GENERATOR)
    return (version << 12) | (rem & 0xFFF)


# -- data codewords -------------------------------------------------------------------------------


def data_capacity(version):
    """Data codewords of a version at level M."""
    _ec, groups = EC_M[version]
    return sum(count * size for count, size in groups)


def byte_capacity(version):
    """Bytes that fit a version at level M in byte mode."""
    count_bits = 8 if version < 10 else 16
    return (data_capacity(version) * 8 - 4 - count_bits) // 8


def choose_version(length):
    for version in range(1, MAX_VERSION + 1):
        if length <= byte_capacity(version):
            return version
    raise QrError(f"{length} bytes do not fit a version {MAX_VERSION} QR code at level M")


def data_codewords(data, version):
    capacity = data_capacity(version)
    bits = []

    def put(value, width):
        for i in range(width - 1, -1, -1):
            bits.append((value >> i) & 1)

    put(0b0100, 4)
    put(len(data), 8 if version < 10 else 16)
    for byte in data:
        put(byte, 8)
    put(0, min(4, capacity * 8 - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    out = [int("".join(map(str, bits[i : i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    index = 0
    while len(out) < capacity:
        out.append(pad[index % 2])
        index += 1
    return out


def codeword_sequence(data, version):
    """Data codewords split into blocks with their EC codewords, interleaved."""
    ec, groups = EC_M[version]
    blocks = []
    position = 0
    for count, size in groups:
        for _ in range(count):
            block = data[position : position + size]
            position += size
            blocks.append((block, rs_remainder(block, ec)))
    out = []
    longest = max(len(block) for block, _ in blocks)
    for i in range(longest):
        for block, _ in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ec):
        for _, ecc in blocks:
            out.append(ecc[i])
    return out


# -- the matrix -------------------------------------------------------------------------------------


class _Matrix:
    def __init__(self, version):
        self.version = version
        self.size = 17 + 4 * version
        self.dark = [[False] * self.size for _ in range(self.size)]
        self.function = [[False] * self.size for _ in range(self.size)]

    def set_function(self, x, y, dark):
        self.dark[y][x] = bool(dark)
        self.function[y][x] = True

    def draw_function_patterns(self):
        size = self.size
        for i in range(size):
            self.set_function(6, i, i % 2 == 0)
            self.set_function(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < size and 0 <= y < size:
                        dist = max(abs(dx), abs(dy))
                        self.set_function(x, y, dist not in (2, 4))
        positions = ALIGNMENT[self.version]
        last = len(positions) - 1
        for i, cy in enumerate(positions):
            for j, cx in enumerate(positions):
                if (i == 0 and j == 0) or (i == 0 and j == last) or (i == last and j == 0):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.set_function(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
        # Reserve the format areas (filled per mask) and draw the version.
        self.draw_format(0)
        if self.version >= 7:
            bits = version_bits(self.version)
            for i in range(18):
                bit = (bits >> i) & 1
                a = size - 11 + i % 3
                b = i // 3
                self.set_function(a, b, bit)
                self.set_function(b, a, bit)

    def draw_format(self, mask):
        size = self.size
        bits = format_bits(mask)

        def bit(i):
            return (bits >> i) & 1

        for i in range(6):
            self.set_function(8, i, bit(i))
        self.set_function(8, 7, bit(6))
        self.set_function(8, 8, bit(7))
        self.set_function(7, 8, bit(8))
        for i in range(9, 15):
            self.set_function(14 - i, 8, bit(i))
        for i in range(8):
            self.set_function(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.set_function(8, size - 15 + i, bit(i))
        self.set_function(8, size - 8, True)  # the dark module

    def place(self, codewords):
        size = self.size
        total = len(codewords) * 8
        i = 0
        right = size - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(size):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = size - 1 - vert if upward else vert
                    if not self.function[y][x] and i < total:
                        self.dark[y][x] = bool((codewords[i >> 3] >> (7 - (i & 7))) & 1)
                        i += 1
            right -= 2
        return i

    def apply_mask(self, mask):
        for y in range(self.size):
            for x in range(self.size):
                if not self.function[y][x] and mask_bit(mask, x, y):
                    self.dark[y][x] = not self.dark[y][x]


def mask_bit(mask, x, y):
    """Whether mask `mask` flips the module at column x, row y."""
    if mask == 0:
        return (x + y) % 2 == 0
    if mask == 1:
        return y % 2 == 0
    if mask == 2:
        return x % 3 == 0
    if mask == 3:
        return (x + y) % 3 == 0
    if mask == 4:
        return (x // 3 + y // 2) % 2 == 0
    if mask == 5:
        return (x * y) % 2 + (x * y) % 3 == 0
    if mask == 6:
        return ((x * y) % 2 + (x * y) % 3) % 2 == 0
    if mask == 7:
        return ((x + y) % 2 + (x * y) % 3) % 2 == 0
    raise ValueError(f"mask {mask}")


# -- penalty rules -------------------------------------------------------------------------------

FINDER_LIKE = ((1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0), (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1))


def _lines(grid):
    size = len(grid)
    for y in range(size):
        yield grid[y]
    for x in range(size):
        yield [grid[y][x] for y in range(size)]


def penalty_runs(grid):
    """Rule 1: 3 + (n - 5) for every run of n >= 5 same-coloured modules
    in a row or column."""
    score = 0
    for line in _lines(grid):
        run = 1
        for i in range(1, len(line) + 1):
            if i < len(line) and line[i] == line[i - 1]:
                run += 1
                continue
            if run >= 5:
                score += 3 + (run - 5)
            run = 1
    return score


def penalty_blocks(grid):
    """Rule 2: 3 for every 2 x 2 block of one colour."""
    size = len(grid)
    score = 0
    for y in range(size - 1):
        for x in range(size - 1):
            c = grid[y][x]
            if c == grid[y][x + 1] == grid[y + 1][x] == grid[y + 1][x + 1]:
                score += 3
    return score


def penalty_finders(grid):
    """Rule 3: 40 for every 1:1:3:1:1 pattern with four light modules on
    one side, in rows and columns (the quiet zone counts as light)."""
    score = 0
    for line in _lines(grid):
        padded = [0] * 4 + [1 if c else 0 for c in line] + [0] * 4
        for i in range(len(padded) - 10):
            window = tuple(padded[i : i + 11])
            if window in FINDER_LIKE:
                score += 40
    return score


def penalty_balance(grid):
    """Rule 4: 10 for every 5 % the dark share is away from 50 %."""
    size = len(grid)
    total = size * size
    dark = sum(1 for row in grid for c in row if c)
    k = (abs(dark * 20 - total * 10) + total - 1) // total - 1
    return 10 * max(0, k)


def penalty(grid):
    return penalty_runs(grid) + penalty_blocks(grid) + penalty_finders(grid) + penalty_balance(grid)


# -- encoding -------------------------------------------------------------------------------------


def encode(text, mask=None, version=None):
    """The QR matrix of `text` (str or bytes): a list of rows of bools,
    without the quiet zone. `mask`/`version` force a choice (tests)."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    needed = choose_version(len(data))
    version = needed if version is None else max(int(version), needed)
    if version > MAX_VERSION:
        raise QrError("version too high")
    codewords = codeword_sequence(data_codewords(data, version), version)
    base = _Matrix(version)
    base.draw_function_patterns()
    base.place(codewords)
    best = None
    for candidate in range(8) if mask is None else (mask,):
        m = _Matrix(version)
        m.dark = [row[:] for row in base.dark]
        m.function = base.function
        m.apply_mask(candidate)
        m.draw_format(candidate)
        score = penalty(m.dark)
        if best is None or score < best[0]:
            best = (score, candidate, m)
    return [row[:] for row in best[2].dark]


def chosen_mask(matrix):
    """The mask written in a matrix's format information (first copy)."""
    size = len(matrix)
    bits = 0
    for i in range(6):
        bits |= int(matrix[i][8]) << i
    bits |= int(matrix[7][8]) << 6
    bits |= int(matrix[8][8]) << 7
    bits |= int(matrix[8][7]) << 8
    for i in range(9, 15):
        bits |= int(matrix[8][14 - i]) << i
    del size
    raw = bits ^ FORMAT_MASK
    return raw >> 10 & 0b111, raw >> 13, bits


# -- drawing ----------------------------------------------------------------------------------------


def svg(matrix, border=4, module=8):
    """Black modules on white (also in dark mode: inverted codes fail on
    many phones), each row's runs merged into one rect."""
    size = len(matrix) + 2 * border
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'width="{size * module}" height="{size * module}" shape-rendering="crispEdges">',
        f'<rect width="{size}" height="{size}" fill="#fff"/>',
        '<path fill="#000" d="',
    ]
    path = []
    for y, row in enumerate(matrix):
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                path.append(f"M{start + border} {y + border}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    parts.append("".join(path))
    parts.append('"/></svg>')
    return "".join(parts)


def terminal(matrix, vt=True, border=4):
    """Lines of text: every module is two spaces with an ANSI black or white
    background (no block characters: they are "ambiguous width" and the
    Korean Windows console draws them two cells wide), with the standard
    quiet zone of four modules. Without VT (an old console, light text on a
    dark background): "##" for the light modules and two spaces for the dark
    ones, so the code is not drawn inverted."""
    size = len(matrix)
    rows = []
    full = [[False] * (size + 2 * border) for _ in range(border)]
    for row in full + [[False] * border + list(r) + [False] * border for r in matrix] + full:
        if vt:
            out = []
            current = None
            for dark in row:
                if dark != current:
                    out.append("\x1b[40m" if dark else "\x1b[47m")
                    current = dark
                out.append("  ")
            out.append("\x1b[0m")
            rows.append("".join(out))
        else:
            rows.append("".join("  " if dark else "##" for dark in row))
    return rows
