"""Short algebraic notation for principal variations (docs/m5-spectator.md 8.3).

A pv and the referee's best move are stored in UCI notation. The screens
show them in a short algebraic form: the piece letter, `x` for a capture,
the target square, `=Q` for a promotion and `O-O` / `O-O-O` for castling.
The origin square of an ambiguous move and the check marks are left out
(the screen calls this "간략 기보"). The moves are played on the board
without any legality check: pieces move, castling moves the rook, an en
passant capture removes the pawn, a promotion changes the piece. The moves
actually played keep their stored SAN.

No chess rules are computed in the pages; this module is the server's.
"""

FILES = "abcdefgh"


def parse_fen(fen):
    """({square: piece letter}, side to move) of a FEN."""
    parts = (fen or "").split()
    board = {}
    ranks = parts[0].split("/") if parts else []
    for r, row in enumerate(ranks[:8]):
        file = 0
        for ch in row:
            if ch.isdigit():
                file += int(ch)
            else:
                if file < 8:
                    board[FILES[file] + str(8 - r)] = ch
                file += 1
    side = parts[1] if len(parts) > 1 and parts[1] in ("w", "b") else "w"
    return board, side


def _valid(uci):
    return (
        isinstance(uci, str)
        and 4 <= len(uci) <= 5
        and uci[0] in FILES
        and uci[2] in FILES
        and uci[1] in "12345678"
        and uci[3] in "12345678"
    )


def short_move(board, uci):
    """The short notation of `uci` on `board` (not changed)."""
    if not _valid(uci):
        return uci
    src, dst = uci[:2], uci[2:4]
    piece = board.get(src)
    if piece is None:
        return uci
    kind = piece.lower()
    target = board.get(dst)
    if kind == "k" and src[0] == "e" and dst[0] in "cg" and src[1] == dst[1]:
        return "O-O" if dst[0] == "g" else "O-O-O"
    if kind == "p":
        capture = src[0] != dst[0]
        text = (src[0] + "x" + dst) if capture else dst
        if len(uci) == 5:
            text += "=" + uci[4].upper()
        return text
    return kind.upper() + ("x" if target is not None else "") + dst


def play(board, uci):
    """Plays `uci` on `board` (in place), without checking it."""
    if not _valid(uci):
        return
    src, dst = uci[:2], uci[2:4]
    piece = board.pop(src, None)
    if piece is None:
        return
    kind = piece.lower()
    if kind == "p" and src[0] != dst[0] and dst not in board:
        # En passant: the captured pawn stands beside the target square.
        board.pop(dst[0] + src[1], None)
    if kind == "k" and src[0] == "e" and dst[0] in "cg" and src[1] == dst[1]:
        rank = src[1]
        if dst[0] == "g":
            rook = board.pop("h" + rank, None)
            if rook is not None:
                board["f" + rank] = rook
        else:
            rook = board.pop("a" + rank, None)
            if rook is not None:
                board["d" + rank] = rook
    if kind == "p" and len(uci) == 5:
        promo = uci[4].lower()
        piece = promo.upper() if piece.isupper() else promo
    board[dst] = piece


def short_pv(fen, pv, limit=16):
    """The moves of a pv (space-separated UCI) in short notation, from the
    position `fen`. At most `limit` moves."""
    board, _side = parse_fen(fen)
    out = []
    for uci in (pv or "").split()[:limit]:
        out.append(short_move(board, uci))
        play(board, uci)
    return out


def short_pv_text(fen, pv, limit=16):
    """short_pv as one string ("Nf3 d5 c4"), or None without a pv."""
    if not pv:
        return None
    return " ".join(short_pv(fen, pv, limit))
