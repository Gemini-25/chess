//! Colour flip of a FEN: the board is mirrored top to bottom and every
//! piece changes colour, as do the side to move, the castling rights and
//! the en-passant square. The two counters are kept. A correct evaluation
//! gives the same value for the side to move in both positions.

#![allow(dead_code)]

pub fn mirror_fen(fen: &str) -> String {
    let fields: Vec<&str> = fen.split_whitespace().collect();
    let swap_case = |c: char| {
        if c.is_ascii_uppercase() {
            c.to_ascii_lowercase()
        } else {
            c.to_ascii_uppercase()
        }
    };
    let board: Vec<String> = fields
        .first()
        .copied()
        .unwrap_or("")
        .split('/')
        .rev()
        .map(|rank| rank.chars().map(swap_case).collect())
        .collect();
    let side = if fields.get(1).copied() == Some("w") { "b" } else { "w" };
    let rights = fields.get(2).copied().unwrap_or("-");
    let mut castling = String::new();
    // Keep the conventional order KQkq after swapping the colours.
    for (from, to) in [('k', 'K'), ('q', 'Q'), ('K', 'k'), ('Q', 'q')] {
        if rights.contains(from) {
            castling.push(to);
        }
    }
    if castling.is_empty() {
        castling.push('-');
    }
    let ep = match fields.get(3).copied().unwrap_or("-").as_bytes() {
        [file, rank] if rank.is_ascii_digit() => {
            let flipped = b'1' + (b'8' - *rank);
            format!("{}{}", *file as char, flipped as char)
        }
        _ => "-".to_string(),
    };
    format!(
        "{} {} {} {} {} {}",
        board.join("/"),
        side,
        castling,
        ep,
        fields.get(4).copied().unwrap_or("0"),
        fields.get(5).copied().unwrap_or("1")
    )
}
