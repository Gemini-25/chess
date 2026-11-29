//! The `info string` vocabulary of all families.
//!
//! The match runner merges the `key=value` tokens of every `info string`
//! line of one move into a single dictionary, so no key may appear twice in
//! a move, whatever line it is on. The lines come in a fixed order:
//!
//! ```text
//! family -> tilt -> stop -> style -> (family lines) -> book | (qnodes -> stylenodes)
//! ```
//!
//! `LINES` lists every line by its first key, in that order, with the keys
//! that may follow on the same line. `check` verifies the lines of one move
//! against it (the tests run it on every kind of move).

/// First keys of the lines `play_move` writes itself.
pub const FAMILY: &str = "family";
pub const TILT: &str = "tilt";
pub const STOP: &str = "stop";
pub const STYLE: &str = "style";
pub const BOOK: &str = "book";
pub const QNODES: &str = "qnodes";
pub const STYLENODES: &str = "stylenodes";

/// One kind of `info string` line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LineSpec {
    /// The key the line starts with.
    pub first: &'static str,
    /// Further keys allowed on the line.
    pub more: &'static [&'static str],
    /// The family that writes it (`None`: every family).
    pub family: Option<&'static str>,
}

const fn spec(first: &'static str, more: &'static [&'static str], family: Option<&'static str>) -> LineSpec {
    LineSpec { first, more, family }
}

/// Every line, in output order.
pub const LINES: &[LineSpec] = &[
    spec(FAMILY, &[], None),
    spec(TILT, &[], None),
    spec(STOP, &[], None),
    spec(STYLE, &["window", "candidates", "depth", "best", "bestcp", "reason"], None),
    spec("hsel", &["hroot"], Some("human")),
    spec("hcheck", &["hchecknodes", "hfrom", "hcheckdepth"], Some("human")),
    spec("evalnodes", &[], Some("knowledge")),
    spec("playouts", &["treenodes", "walknodes", "treebytes", "treefull"], Some("mcts")),
    spec("verifynodes", &["rootverify"], Some("mcts")),
    spec("plan", &["plantarget", "planage", "planchange", "planfit"], Some("planner")),
    spec("plancheck", &["oppplan"], Some("planner")),
    spec(BOOK, &["realnodes"], None),
    spec(QNODES, &[], None),
    spec(STYLENODES, &[], None),
];

/// Lines a family writes only on ordinary moves (never on book moves and
/// never for the referee): the pack lines.
pub const PACK_LINES: &[&str] = &["hcheck", "verifynodes", "plancheck"];

/// True for the characters a value may consist of.
fn value_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, '_' | ':' | '+' | '-' | '/' | '.')
}

/// Checks the info strings of one move (as `(key, value)` pairs, each
/// printed as `info string key=value`): known lines in the order of
/// `LINES`, each line at most once, only its own keys, no key twice in the
/// move, plain values, `book` and `qnodes` never together, and no pack line
/// on a book move.
pub fn check(extras: &[(String, String)]) -> Result<(), String> {
    let mut seen_keys: Vec<String> = Vec::new();
    let mut last_index: Option<usize> = None;
    let mut book = false;
    let mut counted = false;
    let mut pack = false;
    for (key, value) in extras {
        let Some(index) = LINES.iter().position(|l| l.first == key) else {
            return Err(format!("unknown line {key}={value}"));
        };
        if last_index.is_some_and(|i| i >= index) {
            return Err(format!("line {key} out of order"));
        }
        last_index = Some(index);
        let spec = &LINES[index];
        let text = format!("{key}={value}");
        for (n, token) in text.split(' ').enumerate() {
            let Some((k, v)) = token.split_once('=') else {
                return Err(format!("token '{token}' of line {key} is not key=value"));
            };
            let foreign = if n == 0 { k != spec.first } else { !spec.more.contains(&k) };
            if foreign {
                return Err(format!("key {k} does not belong to line {key}"));
            }
            if v.is_empty() || !v.chars().all(value_char) {
                return Err(format!("value '{v}' of {k} has other characters"));
            }
            if seen_keys.iter().any(|s| s == k) {
                return Err(format!("key {k} appears twice"));
            }
            seen_keys.push(k.to_string());
        }
        book |= key == BOOK;
        counted |= key == QNODES || key == STYLENODES;
        pack |= PACK_LINES.contains(&key.as_str());
    }
    if book && pack {
        return Err("a pack line on a book move".to_string());
    }
    if book && counted {
        return Err("book and qnodes/stylenodes in one move".to_string());
    }
    if extras.first().map(|(k, _)| k.as_str()) != Some(FAMILY) {
        return Err("the family line is not first".to_string());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(pairs: &[(&str, &str)]) -> Vec<(String, String)> {
        pairs.iter().map(|&(k, v)| (k.to_string(), v.to_string())).collect()
    }

    #[test]
    fn the_table_has_no_key_twice() {
        let mut all: Vec<&str> = Vec::new();
        for l in LINES {
            all.push(l.first);
            all.extend_from_slice(l.more);
        }
        let mut sorted = all.clone();
        sorted.sort_unstable();
        sorted.dedup();
        assert_eq!(sorted.len(), all.len());
        for p in PACK_LINES {
            assert!(LINES.iter().any(|l| l.first == *p && l.family.is_some()));
        }
    }

    #[test]
    fn check_accepts_alpha_beta_moves_and_rejects_bad_ones() {
        let normal = lines(&[
            ("family", "alphabeta"),
            ("tilt", "score+budget"),
            ("stop", "nodes"),
            ("style", "pick window=20 candidates=2 depth=5 best=g1f3 bestcp=34"),
            ("qnodes", "7312"),
            ("stylenodes", "1630"),
        ]);
        assert_eq!(check(&normal), Ok(()));
        let book = lines(&[
            ("family", "alphabeta"),
            ("stop", "nodes"),
            ("style", "off reason=depth"),
            ("book", "1 realnodes=160000"),
        ]);
        assert_eq!(check(&book), Ok(()));
        let referee = lines(&[("family", "alphabeta"), ("stop", "depth"), ("qnodes", "0")]);
        assert_eq!(check(&referee), Ok(()));
        assert_eq!(check(&lines(&[("family", "alphabeta")])), Ok(()));

        let bad: [&[(&str, &str)]; 8] = [
            &[("stop", "nodes"), ("family", "alphabeta")],
            &[("family", "alphabeta"), ("qnodes", "1"), ("stop", "nodes")],
            &[("family", "alphabeta"), ("stop", "nodes"), ("stop", "depth")],
            &[("family", "alphabeta"), ("style", "best window=20 depth=5 depth=6")],
            &[("family", "alphabeta"), ("style", "best qnodes=5"), ("qnodes", "5")],
            &[("family", "alphabeta"), ("book", "1 realnodes=5"), ("qnodes", "5")],
            &[("family", "human"), ("hcheck", "ok"), ("book", "1 realnodes=5")],
            &[("family", "alphabeta"), ("nonsense", "1")],
        ];
        for b in bad {
            assert!(check(&lines(b)).is_err(), "{b:?}");
        }
        assert!(check(&lines(&[("family", "alpha beta")])).is_err());
        assert!(check(&lines(&[("family", "alphabeta"), ("stop", "")])).is_err());
    }
}
