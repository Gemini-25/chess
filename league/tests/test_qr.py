"""Unit tests: the QR encoder (web/qr.py), without a decoder: the standard's
error correction example, the format and version information tables, the
capacities, the function patterns, the penalty rules and the drawings."""

import unittest

import common  # noqa: F401
from cec.web import qr

# ISO/IEC 18004 table C.1, level M, masks 0..7 (after the 0x5412 mask).
FORMAT_M = [
    "101010000010010", "101000100100101", "101111001111100", "101101101001011",
    "100010111111001", "100000011001110", "100111110010111", "100101010100000",
]
FORMAT_L0 = "111011111000100"
# Table D.1: version information of versions 7 to 10.
VERSION_INFO = {
    7: "000111110010010100",
    8: "001000010110111100",
    9: "001001101010011001",
    10: "001010010011010011",
}
BYTE_CAPACITY_M = [14, 26, 42, 62, 84, 106, 122, 152, 180, 213]
REMAINDER_BITS = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}
TOTAL_CODEWORDS = {1: 26, 2: 44, 3: 70, 4: 100, 5: 134, 6: 172, 7: 196, 8: 242, 9: 292, 10: 346}


def finder_ok(m, x0, y0):
    for dy in range(7):
        for dx in range(7):
            ring = max(abs(dx - 3), abs(dy - 3))
            if m[y0 + dy][x0 + dx] != (ring != 2):
                return False
    return True


class CodeTest(unittest.TestCase):
    def test_reed_solomon_example_of_the_standard(self):
        data = [0x10, 0x20, 0x0C, 0x56, 0x61, 0x80, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11]
        self.assertEqual(qr.rs_remainder(data, 10), [0xA5, 0x24, 0xD4, 0xC1, 0xED, 0x36, 0xC7, 0x87, 0x2C, 0x55])

    def test_gf_and_generator(self):
        self.assertEqual(qr.gf_mul(0x80, 2), 0x1D)  # x^8 = x^4 + x^3 + x^2 + 1
        # Degree 7 generator of the standard (annex A, exponents of alpha):
        # 87, 229, 146, 149, 238, 102, 21.
        self.assertEqual(qr.rs_generator(7), [qr._EXP[e] for e in (87, 229, 146, 149, 238, 102, 21)])

    def test_format_information(self):
        for mask, bits in enumerate(FORMAT_M):
            self.assertEqual(format(qr.format_bits(mask), "015b"), bits, mask)
        self.assertEqual(format(qr.format_bits(0, level_bits=0b01), "015b"), FORMAT_L0)

    def test_version_information(self):
        for version, bits in VERSION_INFO.items():
            self.assertEqual(format(qr.version_bits(version), "018b"), bits)

    def test_capacities_and_version_choice(self):
        self.assertEqual([qr.byte_capacity(v) for v in range(1, 11)], BYTE_CAPACITY_M)
        for version, total in TOTAL_CODEWORDS.items():
            ec, groups = qr.EC_M[version]
            self.assertEqual(qr.data_capacity(version) + ec * sum(n for n, _ in groups), total)
        self.assertEqual(qr.choose_version(14), 1)
        self.assertEqual(qr.choose_version(15), 2)
        self.assertEqual(qr.choose_version(len("http://192.168.100.200:8765/")), 3)
        self.assertEqual(qr.choose_version(213), 10)
        with self.assertRaises(qr.QrError):
            qr.choose_version(214)

    def test_data_codewords(self):
        words = qr.data_codewords(b"AB", 1)
        self.assertEqual(words[:4], [0x40, 0x24, 0x14, 0x20])  # 0100 00000010 01000001 01000010 0000
        self.assertEqual(words[4:8], [0xEC, 0x11, 0xEC, 0x11])
        self.assertEqual(len(words), 16)
        ten = qr.data_codewords(b"x", 10)
        self.assertEqual(ten[:3], [0x40, 0x00, 0x17])  # a 16-bit count from version 10

    def test_interleaving(self):
        data = list(range(qr.data_capacity(8)))
        seq = qr.codeword_sequence(data, 8)
        self.assertEqual(len(seq), TOTAL_CODEWORDS[8])
        # Blocks of 38, 38, 39, 39: the first column takes one from each.
        self.assertEqual(seq[:4], [0, 38, 76, 115])
        # Only the long blocks have a 39th data codeword.
        self.assertEqual(seq[4 * 38: 4 * 38 + 2], [114, 153])


class MatrixTest(unittest.TestCase):
    def test_structure_of_every_version(self):
        for version in range(1, 11):
            text = "h" * qr.byte_capacity(version)
            for mask in (0, 5):
                m = qr.encode(text, mask=mask, version=version)
                size = 17 + 4 * version
                self.assertEqual(len(m), size)
                self.assertTrue(finder_ok(m, 0, 0) and finder_ok(m, size - 7, 0) and finder_ok(m, 0, size - 7))
                for i in range(8, size - 8):
                    self.assertEqual(m[6][i], i % 2 == 0)
                    self.assertEqual(m[i][6], i % 2 == 0)
                self.assertTrue(m[size - 8][8])  # the dark module
                got_mask, level, bits = qr.chosen_mask(m)
                self.assertEqual((got_mask, level), (mask, 0))
                self.assertEqual(bits, qr.format_bits(mask))
                # Second copy of the format information.
                # Second copy: bits 0-7 along row 8 from the right edge,
                # bits 8-14 down column 8 at the bottom.
                second = sum(int(m[8][size - 1 - i]) << i for i in range(8))
                second |= sum(int(m[size - 15 + i][8]) << i for i in range(8, 15))
                self.assertEqual(second, bits)
                if version >= 7:
                    info = qr.version_bits(version)
                    for i in range(18):
                        a, b = size - 11 + i % 3, i // 3
                        self.assertEqual(m[b][a], bool((info >> i) & 1))
                        self.assertEqual(m[a][b], bool((info >> i) & 1))

    def test_alignment_patterns(self):
        m = qr.encode("x" * 100, mask=2, version=7)
        for cy in (6, 22, 38):
            for cx in (6, 22, 38):
                if (cx, cy) in ((6, 6), (38, 6), (6, 38)):
                    continue
                self.assertTrue(m[cy][cx])
                self.assertFalse(m[cy][cx + 1])
                self.assertTrue(m[cy][cx + 2])

    def test_every_data_bit_is_placed(self):
        for version in range(1, 11):
            matrix = qr._Matrix(version)
            matrix.draw_function_patterns()
            free = sum(1 for row in matrix.function for f in row if not f)
            self.assertEqual(free, TOTAL_CODEWORDS[version] * 8 + REMAINDER_BITS[version], version)
            placed = matrix.place([0xFF] * TOTAL_CODEWORDS[version])
            self.assertEqual(placed, TOTAL_CODEWORDS[version] * 8)

    def test_mask_formulas(self):
        self.assertTrue(qr.mask_bit(0, 0, 0))
        self.assertFalse(qr.mask_bit(0, 1, 0))
        self.assertTrue(qr.mask_bit(1, 5, 2))
        self.assertTrue(qr.mask_bit(2, 3, 1))
        self.assertTrue(qr.mask_bit(4, 2, 1))
        self.assertFalse(qr.mask_bit(4, 3, 0))
        self.assertTrue(qr.mask_bit(5, 6, 0))
        self.assertTrue(qr.mask_bit(7, 0, 0))

    def test_penalty_rules_by_hand(self):
        # Rule 1: a run of 7 counts 3 + 2 (the columns of a single row are
        # runs of one); a 5 x 5 block of one colour counts 3 per line.
        self.assertEqual(qr.penalty_runs([[True] * 7]), 5)
        self.assertEqual(qr.penalty_runs([[False] * 5] * 5), 30)
        self.assertEqual(qr.penalty_runs([[True, False] * 4] * 1), 0)
        # Rule 2: a 3 x 3 dark square has four 2 x 2 blocks.
        self.assertEqual(qr.penalty_blocks([[True] * 3] * 3), 12)
        # Rule 3: 1011101 with four light modules on one side.
        line = [True, False, True, True, True, False, True, False, False, False, False]
        self.assertEqual(qr.penalty_finders([line] + [[False] * 11] * 10), 40 + 40)
        # Rule 4: all dark is 10 x 9; half dark is 0; 55 % is 0, 56 % is 10.
        self.assertEqual(qr.penalty_balance([[True] * 10] * 10), 90)
        half = [[(x + y) % 2 == 0 for x in range(10)] for y in range(10)]
        self.assertEqual(qr.penalty_balance(half), 0)
        rows = [[i < 56 for i in range(r * 10, r * 10 + 10)] for r in range(10)]
        self.assertEqual(qr.penalty_balance(rows), 10)

    def test_automatic_mask_has_the_lowest_penalty(self):
        for text in ("http://192.168.0.12:8765/", "http://10.0.0.7:8800/", "x" * 150):
            chosen = qr.encode(text)
            scores = [qr.penalty(qr.encode(text, mask=mask)) for mask in range(8)]
            mask = qr.chosen_mask(chosen)[0]
            self.assertEqual(scores[mask], min(scores))
            self.assertEqual(scores.index(min(scores)), mask)

    def test_same_text_same_matrix(self):
        self.assertEqual(qr.encode("http://192.168.0.12:8765/"), qr.encode(b"http://192.168.0.12:8765/"))


class DrawingTest(unittest.TestCase):
    def test_svg(self):
        m = qr.encode("http://192.168.0.12:8765/")
        svg = qr.svg(m)
        self.assertEqual(len(m), 25)  # 25 bytes: version 2
        self.assertTrue(svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 33 33"'))
        self.assertIn('fill="#fff"', svg)  # white ground even in dark mode
        self.assertIn('fill="#000"', svg)
        dark = sum(1 for row in m for c in row if c)
        runs = svg.count("M")
        self.assertLess(runs, dark)  # runs are merged

    def test_terminal(self):
        m = qr.encode("http://192.168.0.12:8765/")
        vt = qr.terminal(m, vt=True)
        self.assertEqual(len(vt), len(m) + 8)  # the standard quiet zone: 4 modules
        self.assertNotIn("\x1b[40m", vt[3])
        self.assertIn("\x1b[40m", vt[4])
        self.assertTrue(all(line.endswith("\x1b[0m") for line in vt))
        plain = qr.terminal(m, vt=False)
        self.assertEqual(len(plain[0]), 2 * (len(m) + 8))
        self.assertEqual(set("".join(plain)), {"#", " "})
        # Light text on a dark console: the light modules are the "#" ones.
        self.assertEqual(plain[0], "#" * len(plain[0]))
        self.assertEqual(plain[4][8:10], "  ")  # the finder pattern's dark corner
        for ch in "▀▄█":
            self.assertNotIn(ch, "".join(vt + plain))


if __name__ == "__main__":
    unittest.main()
