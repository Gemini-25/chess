//! Engine profiles. A player in the league is a family plus a JSON profile.
//!
//! Milestone 1 only reads the `family` member; the whole document is kept in
//! `Profile::root` so that later milestones can read their parameters with
//! the typed accessors below without changing this module's interface.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use crate::json::{self, Value};

/// Family used when the profile does not name one.
pub const DEFAULT_FAMILY: &str = "baseline";

/// Largest profile file the engine is willing to read.
pub const MAX_PROFILE_BYTES: u64 = 1 << 20;

#[derive(Clone, Debug, PartialEq)]
pub struct Profile {
    /// Family name (`"baseline"` when the profile does not name one).
    pub family: String,
    /// The complete profile document (an empty object by default).
    pub root: Value,
}

impl Default for Profile {
    fn default() -> Profile {
        Profile {
            family: DEFAULT_FAMILY.to_string(),
            root: Value::Object(Vec::new()),
        }
    }
}

impl Profile {
    /// Builds a profile from JSON text. The document must be an object;
    /// `family`, when present, must be a string.
    pub fn from_json(text: &str) -> Result<Profile, String> {
        let root = json::parse(text).map_err(|e| format!("invalid JSON: {e}"))?;
        if root.as_object().is_none() {
            return Err("profile must be a JSON object".to_string());
        }
        let family = match root.get("family") {
            None => DEFAULT_FAMILY.to_string(),
            Some(v) => match v.as_str() {
                Some(s) if !s.is_empty() => s.to_string(),
                _ => return Err("\"family\" must be a non-empty string".to_string()),
            },
        };
        Ok(Profile { family, root })
    }

    /// Loads a profile from the value of the UCI `Profile` option: inline
    /// JSON when it starts with `{`, otherwise a path to a JSON file. An
    /// empty value (or `<empty>`) gives the default profile.
    pub fn load(spec: &str) -> Result<Profile, String> {
        let spec = spec.trim();
        if spec.is_empty() || spec == "<empty>" {
            return Ok(Profile::default());
        }
        if spec.starts_with('{') {
            return Profile::from_json(spec);
        }
        let path = Path::new(spec);
        let meta = std::fs::metadata(path).map_err(|e| format!("cannot read {spec}: {e}"))?;
        if !meta.is_file() {
            return Err(format!("cannot read {spec}: not a regular file"));
        }
        if meta.len() > MAX_PROFILE_BYTES {
            return Err(format!("cannot read {spec}: file too large"));
        }
        let file = File::open(path).map_err(|e| format!("cannot read {spec}: {e}"))?;
        let mut bytes = Vec::new();
        file.take(MAX_PROFILE_BYTES + 1)
            .read_to_end(&mut bytes)
            .map_err(|e| format!("cannot read {spec}: {e}"))?;
        if bytes.len() as u64 > MAX_PROFILE_BYTES {
            return Err(format!("cannot read {spec}: file too large"));
        }
        let text = String::from_utf8(bytes).map_err(|_| format!("{spec} is not valid UTF-8"))?;
        // Tolerate a UTF-8 byte order mark (common on Windows).
        let text = text.strip_prefix('\u{feff}').unwrap_or(&text);
        Profile::from_json(text)
    }

    /// Integer parameter at `path`, or `default` when absent or not an
    /// exact integer.
    pub fn int(&self, path: &[&str], default: i64) -> i64 {
        self.root
            .get_path(path)
            .and_then(Value::as_i64)
            .unwrap_or(default)
    }

    pub fn boolean(&self, path: &[&str], default: bool) -> bool {
        self.root
            .get_path(path)
            .and_then(Value::as_bool)
            .unwrap_or(default)
    }

    pub fn string<'a>(&'a self, path: &[&str], default: &'a str) -> &'a str {
        self.root
            .get_path(path)
            .and_then(Value::as_str)
            .unwrap_or(default)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_profile() {
        let p = Profile::default();
        assert_eq!(p.family, "baseline");
        assert_eq!(Profile::load("").unwrap(), p);
        assert_eq!(Profile::load("  <empty> ").unwrap(), p);
        assert_eq!(Profile::load("{}").unwrap().family, "baseline");
    }

    #[test]
    fn inline_json() {
        let p = Profile::load(r#"{"family": "baseline", "search": {"depth_bonus": 2, "lmr": true}, "name": "x"}"#)
            .unwrap();
        assert_eq!(p.family, "baseline");
        assert_eq!(p.int(&["search", "depth_bonus"], 0), 2);
        assert_eq!(p.int(&["search", "missing"], 7), 7);
        assert!(p.boolean(&["search", "lmr"], false));
        assert_eq!(p.string(&["name"], "?"), "x");
    }

    #[test]
    fn errors_are_reported_not_panicked() {
        assert!(Profile::load("{").is_err());
        assert!(Profile::load("{\"family\": 3}").is_err());
        assert!(Profile::load("{\"family\": \"\"}").is_err());
        assert!(Profile::load("/definitely/not/a/file.json").is_err());
        assert!(Profile::load("[1,2]").is_err()); // treated as a path
        assert!(Profile::from_json("[1,2]").is_err());
    }

    #[test]
    fn file_profile() {
        let dir = std::env::temp_dir();
        let path = dir.join(format!("cec-profile-test-{}.json", std::process::id()));
        std::fs::write(&path, "\u{feff}{\"family\": \"baseline\", \"x\": 5}").unwrap();
        let p = Profile::load(path.to_str().unwrap()).unwrap();
        assert_eq!(p.family, "baseline");
        assert_eq!(p.int(&["x"], 0), 5);
        let _ = std::fs::remove_file(&path);
    }
}
