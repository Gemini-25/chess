//! Engine profiles. A player in the league is a family plus a JSON profile.
//!
//! The profile document uses integers only:
//!
//! ```text
//! {"name": "...", "family": "alphabeta",
//!  "abilities":   {"calc", "vision", "focus", "mental", "opening", "endgame",
//!                  "positional", "memory", "diligence": 1..20, missing = 10},
//!  "personality": {"aggression", "materialism", "structure", "trade",
//!                  "contempt", "budget_habit": -200..200 (hundredths),
//!                  missing = 0},
//!  "talent":      {"stage": 0..3, "pack_level": 0..3,
//!                  "flaw": "none"|"glass_mental"|"endgame"|"budget_binge",
//!                  "style_window_cp": 20..50},
//!  "referee":     true|false (missing = false),
//!  "eval_weights": {"<group>": permille, ...} (missing = 1000 each)}
//! ```
//!
//! Loading never fails because of a value: unknown keys are ignored, values
//! out of range are clamped (integers too long for 64 bits included) and
//! values of the wrong type are replaced by their default. Every such repair is recorded in `Profile::notes`, which
//! the UCI layer prints as `info string` lines. Only a document that is not
//! a JSON object, or a `family` that is not a non-empty string, is an error.
//!
//! `Profile::effective` turns the stored values into the parameters a search
//! actually uses: an awakened talent (`talent.stage >= 1`) plays with every
//! ability at 20 except for its flaw, and the referee plays with every
//! ability at 20 and without a personality.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use crate::eval::params::{
    Group, GroupWeights, Personality, AXIS_LIMIT, FLAW_ENDGAME_LEVEL, GROUP_PERMILLE_MAX,
    GROUP_PERMILLE_MIN,
};
use crate::json::{self, Value};

/// Family used when the profile does not name one.
pub const DEFAULT_FAMILY: &str = "baseline";

/// Largest profile file the engine is willing to read.
pub const MAX_PROFILE_BYTES: u64 = 1 << 20;

pub const ABILITY_MIN: u8 = 1;
pub const ABILITY_MAX: u8 = 20;
pub const ABILITY_DEFAULT: u8 = 10;

pub const TALENT_STAGE_MAX: u8 = 3;
pub const PACK_LEVEL_MAX: u8 = 3;
pub const STYLE_WINDOW_MIN_CP: i32 = 20;
pub const STYLE_WINDOW_MAX_CP: i32 = 50;
/// Root style window (centipawns) of an ordinary player and of the three
/// awakening stages, used when the talent block does not give one.
pub const STYLE_WINDOW_BY_STAGE_CP: [i32; 4] = [20, 25, 30, 35];

/// Own score (centipawns) at or below which a player loses composure.
pub const TILT_THRESHOLD_CP: i32 = -150;
/// The same threshold for an awakened talent with the flaw `glass_mental`.
pub const GLASS_TILT_THRESHOLD_CP: i32 = -30;
/// Mental level of an awakened talent with the flaw `glass_mental`.
pub const FLAW_MENTAL_LEVEL: u8 = 3;
/// Budget habit (hundredths) of an awakened talent with `budget_binge`.
pub const FLAW_BUDGET_HABIT: i32 = -200;

/// The nine abilities of a player, each 1..=20.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Abilities {
    /// Node-budget multiplier. Owned by the match runner; the engine never
    /// uses it.
    pub calc: u8,
    pub vision: u8,
    pub focus: u8,
    pub mental: u8,
    pub opening: u8,
    pub endgame: u8,
    pub positional: u8,
    pub memory: u8,
    /// Training diligence (phase 2); display only for the engine.
    pub diligence: u8,
}

impl Abilities {
    pub const NAMES: [&'static str; 9] = [
        "calc",
        "vision",
        "focus",
        "mental",
        "opening",
        "endgame",
        "positional",
        "memory",
        "diligence",
    ];

    /// Every ability at `level` (clamped to 1..=20).
    pub const fn uniform(level: u8) -> Abilities {
        let l = if level < ABILITY_MIN {
            ABILITY_MIN
        } else if level > ABILITY_MAX {
            ABILITY_MAX
        } else {
            level
        };
        Abilities {
            calc: l,
            vision: l,
            focus: l,
            mental: l,
            opening: l,
            endgame: l,
            positional: l,
            memory: l,
            diligence: l,
        }
    }

    /// The standard player: everything at 10.
    pub const STANDARD: Abilities = Abilities::uniform(ABILITY_DEFAULT);
    /// The perfect ordinary player: everything at 20.
    pub const FULL: Abilities = Abilities::uniform(ABILITY_MAX);

    fn slot(&mut self, name: &str) -> Option<&mut u8> {
        Some(match name {
            "calc" => &mut self.calc,
            "vision" => &mut self.vision,
            "focus" => &mut self.focus,
            "mental" => &mut self.mental,
            "opening" => &mut self.opening,
            "endgame" => &mut self.endgame,
            "positional" => &mut self.positional,
            "memory" => &mut self.memory,
            "diligence" => &mut self.diligence,
            _ => return None,
        })
    }
}

impl Default for Abilities {
    fn default() -> Abilities {
        Abilities::STANDARD
    }
}

/// The inborn weakness of a talent. It only acts while the talent is
/// awakened (`stage >= 1`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum Flaw {
    #[default]
    None,
    /// Mental pinned at 3 and shaken as soon as the own score is -30 cp.
    GlassMental,
    /// Endgame knowledge pinned at 3.
    Endgame,
    /// Budget habit pinned at -2.00.
    BudgetBinge,
}

impl Flaw {
    pub const fn name(self) -> &'static str {
        match self {
            Flaw::None => "none",
            Flaw::GlassMental => "glass_mental",
            Flaw::Endgame => "endgame",
            Flaw::BudgetBinge => "budget_binge",
        }
    }

    pub fn from_name(name: &str) -> Option<Flaw> {
        Some(match name {
            "none" => Flaw::None,
            "glass_mental" => Flaw::GlassMental,
            "endgame" => Flaw::Endgame,
            "budget_binge" => Flaw::BudgetBinge,
            _ => return None,
        })
    }
}

/// The talent block of a profile.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct Talent {
    /// Awakening stage 0..=3 (0 = an ordinary player).
    pub stage: u8,
    /// Strength of the family pack, 0..=3 (0 = off).
    pub pack_level: u8,
    pub flaw: Flaw,
    /// Root style window in centipawns (20..=50) when the profile gives
    /// one; otherwise the stage decides (`STYLE_WINDOW_BY_STAGE_CP`).
    pub style_window_cp: Option<i32>,
}

/// The parameters a search really uses, after the talent and referee rules
/// have been applied to the stored profile.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Effective {
    pub referee: bool,
    /// `talent.stage >= 1` (never set for the referee).
    pub awakened: bool,
    pub vision: u8,
    pub focus: u8,
    pub mental: u8,
    pub opening: u8,
    pub endgame: u8,
    pub positional: u8,
    pub memory: u8,
    /// All six axes in hundredths; neutral for the referee.
    pub personality: Personality,
    /// Training multipliers of the evaluation groups; neutral for the
    /// referee.
    pub eval_weights: GroupWeights,
    /// Own score (centipawns) at or below which the mental drop sets in.
    pub tilt_threshold_cp: i32,
    /// Strength of the family pack, 0..=3.
    pub pack_level: u8,
    /// Width of the root style window in centipawns.
    pub style_window_cp: i32,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Profile {
    /// Family name (`"baseline"` when the profile does not name one).
    pub family: String,
    /// The complete profile document (an empty object by default).
    pub root: Value,
    /// `name`, or an empty string.
    pub name: String,
    /// Stored abilities (before the talent and referee rules).
    pub abilities: Abilities,
    /// Stored personality axes in hundredths.
    pub personality: Personality,
    /// The talent block (all zero when the profile has none).
    pub talent: Talent,
    pub referee: bool,
    /// Stored multipliers of the evaluation groups in permille.
    pub eval_weights: GroupWeights,
    /// What had to be repaired while reading the document (values clamped
    /// or replaced by their default). Empty for a clean profile.
    pub notes: Vec<String>,
}

impl Default for Profile {
    fn default() -> Profile {
        Profile {
            family: DEFAULT_FAMILY.to_string(),
            root: Value::Object(Vec::new()),
            name: String::new(),
            abilities: Abilities::STANDARD,
            personality: Personality::NEUTRAL,
            talent: Talent::default(),
            referee: false,
            eval_weights: GroupWeights::NEUTRAL,
            notes: Vec::new(),
        }
    }
}

/// At most this many repair notes are kept per profile.
const MAX_NOTES: usize = 64;

/// Shortens arbitrary profile text for a note.
fn brief(v: &Value) -> String {
    let text = v.to_json();
    if text.chars().count() > 24 {
        let head: String = text.chars().take(24).collect();
        format!("{head}...")
    } else {
        text
    }
}

struct Reader<'a> {
    root: &'a Value,
    notes: Vec<String>,
}

impl<'a> Reader<'a> {
    fn note(&mut self, text: String) {
        if self.notes.len() < MAX_NOTES {
            self.notes.push(text);
        }
    }

    /// The object member `name` of the document; a member of another type
    /// is reported and treated as missing.
    fn block(&mut self, name: &str) -> Option<&'a Value> {
        match self.root.get(name) {
            None => None,
            Some(v) if v.as_object().is_some() => Some(v),
            Some(v) => {
                self.note(format!("{name} is not an object ({}); using defaults", brief(v)));
                None
            }
        }
    }

    /// Integer `key` of `block`, clamped to `min..=max`.
    fn int(
        &mut self,
        block: Option<&'a Value>,
        block_name: &str,
        key: &str,
        default: i64,
        min: i64,
        max: i64,
    ) -> i64 {
        let Some(v) = block.and_then(|b| b.get(key)) else {
            return default;
        };
        match v.as_i64() {
            Some(n) => {
                let clamped = n.clamp(min, max);
                if clamped != n {
                    self.note(format!("{block_name}.{key} {n} clamped to {clamped}"));
                }
                clamped
            }
            None => match oversized_integer(v) {
                // An integer too long for 64 bits is still out of range,
                // not of the wrong type: it is clamped like any other.
                Some(negative) => {
                    let clamped = if negative { min } else { max };
                    self.note(format!("{block_name}.{key} {} clamped to {clamped}", brief(v)));
                    clamped
                }
                None => {
                    self.note(format!(
                        "{block_name}.{key} is not an integer ({}); using {default}",
                        brief(v)
                    ));
                    default
                }
            },
        }
    }
}

/// `Some(is_negative)` when `v` is a JSON integer (digits only, no fraction
/// and no exponent) that does not fit into an `i64`.
fn oversized_integer(v: &Value) -> Option<bool> {
    let Value::Number(raw) = v else {
        return None;
    };
    let negative = raw.starts_with('-');
    let digits = raw.strip_prefix('-').unwrap_or(raw);
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    // `as_i64` already failed, so the value is beyond the 64-bit range.
    Some(negative)
}

impl Profile {
    /// Builds a profile from JSON text. The document must be an object;
    /// `family`, when present, must be a non-empty string. Everything else
    /// is repaired (see the module documentation) and never an error.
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

        let mut r = Reader { root: &root, notes: Vec::new() };

        let name = match root.get("name") {
            None => String::new(),
            Some(v) => match v.as_str() {
                Some(s) => s.to_string(),
                None => {
                    r.note(format!("name is not a string ({}); ignored", brief(v)));
                    String::new()
                }
            },
        };

        let block = r.block("abilities");
        let mut abilities = Abilities::STANDARD;
        for key in Abilities::NAMES {
            let v = r.int(
                block,
                "abilities",
                key,
                ABILITY_DEFAULT as i64,
                ABILITY_MIN as i64,
                ABILITY_MAX as i64,
            );
            if let Some(slot) = abilities.slot(key) {
                *slot = v as u8;
            }
        }

        let block = r.block("personality");
        let mut axis =
            |key: &str| r.int(block, "personality", key, 0, -(AXIS_LIMIT as i64), AXIS_LIMIT as i64) as i32;
        let personality = Personality {
            aggression: axis("aggression"),
            materialism: axis("materialism"),
            structure: axis("structure"),
            trade: axis("trade"),
            contempt: axis("contempt"),
            budget_habit: axis("budget_habit"),
        };

        let block = r.block("talent");
        let stage = r.int(block, "talent", "stage", 0, 0, TALENT_STAGE_MAX as i64) as u8;
        let pack_level = r.int(block, "talent", "pack_level", 0, 0, PACK_LEVEL_MAX as i64) as u8;
        let flaw = match block.and_then(|b| b.get("flaw")) {
            None => Flaw::None,
            Some(v) => match v.as_str().and_then(Flaw::from_name) {
                Some(f) => f,
                None => {
                    r.note(format!("talent.flaw {} is unknown; using none", brief(v)));
                    Flaw::None
                }
            },
        };
        let style_window_cp = if block.and_then(|b| b.get("style_window_cp")).is_some() {
            let default = STYLE_WINDOW_BY_STAGE_CP[stage.min(TALENT_STAGE_MAX) as usize] as i64;
            Some(r.int(
                block,
                "talent",
                "style_window_cp",
                default,
                STYLE_WINDOW_MIN_CP as i64,
                STYLE_WINDOW_MAX_CP as i64,
            ) as i32)
        } else {
            None
        };
        let talent = Talent { stage, pack_level, flaw, style_window_cp };

        let referee = match root.get("referee") {
            None => false,
            Some(v) => match v.as_bool() {
                Some(b) => b,
                None => {
                    r.note(format!("referee is not true or false ({}); using false", brief(v)));
                    false
                }
            },
        };

        let block = r.block("eval_weights");
        let mut eval_weights = GroupWeights::NEUTRAL;
        for g in Group::ALL {
            let v = r.int(
                block,
                "eval_weights",
                g.name(),
                1000,
                GROUP_PERMILLE_MIN as i64,
                GROUP_PERMILLE_MAX as i64,
            );
            eval_weights.set(g, v as i32);
        }

        let notes = r.notes;
        Ok(Profile {
            family,
            root,
            name,
            abilities,
            personality,
            talent,
            referee,
            eval_weights,
            notes,
        })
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

    /// The parameters a search uses for this profile.
    ///
    /// * referee: every ability 20, no personality, neutral group weights;
    ///   only `talent.pack_level` is taken from the profile;
    /// * awakened talent (`talent.stage >= 1`): every ability 20, except
    ///   that `glass_mental` pins mental at 3 (and moves the tilt threshold
    ///   to -30 cp), `endgame` pins endgame knowledge at 3 and
    ///   `budget_binge` pins the budget habit at -2.00;
    /// * everybody else: the stored values (a flaw does nothing at stage 0).
    pub fn effective(&self) -> Effective {
        let pack_level = self.talent.pack_level.min(PACK_LEVEL_MAX);
        if self.referee {
            return Effective {
                referee: true,
                awakened: false,
                vision: ABILITY_MAX,
                focus: ABILITY_MAX,
                mental: ABILITY_MAX,
                opening: ABILITY_MAX,
                endgame: ABILITY_MAX,
                positional: ABILITY_MAX,
                memory: ABILITY_MAX,
                personality: Personality::NEUTRAL,
                eval_weights: GroupWeights::NEUTRAL,
                tilt_threshold_cp: TILT_THRESHOLD_CP,
                pack_level,
                style_window_cp: STYLE_WINDOW_BY_STAGE_CP[0],
            };
        }
        let stage = self.talent.stage.min(TALENT_STAGE_MAX);
        let awakened = stage >= 1;
        let a = if awakened { Abilities::FULL } else { self.abilities };
        let mut e = Effective {
            referee: false,
            awakened,
            vision: a.vision,
            focus: a.focus,
            mental: a.mental,
            opening: a.opening,
            endgame: a.endgame,
            positional: a.positional,
            memory: a.memory,
            personality: self.personality.clamped(),
            eval_weights: self.eval_weights.clamped(),
            tilt_threshold_cp: TILT_THRESHOLD_CP,
            pack_level,
            style_window_cp: self
                .talent
                .style_window_cp
                .unwrap_or(STYLE_WINDOW_BY_STAGE_CP[stage as usize])
                .clamp(STYLE_WINDOW_MIN_CP, STYLE_WINDOW_MAX_CP),
        };
        if awakened {
            match self.talent.flaw {
                Flaw::None => {}
                Flaw::GlassMental => {
                    e.mental = FLAW_MENTAL_LEVEL;
                    e.tilt_threshold_cp = GLASS_TILT_THRESHOLD_CP;
                }
                Flaw::Endgame => e.endgame = FLAW_ENDGAME_LEVEL,
                Flaw::BudgetBinge => e.personality.budget_habit = FLAW_BUDGET_HABIT,
            }
        }
        e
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
        assert_eq!(Profile::load("{}").unwrap(), p);
        assert_eq!(p.abilities, Abilities::STANDARD);
        assert_eq!(p.personality, Personality::NEUTRAL);
        assert_eq!(p.talent, Talent::default());
        assert!(!p.referee && p.notes.is_empty());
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
        assert_eq!(p.name, "x");
        // Unknown keys are ignored without a note.
        assert!(p.notes.is_empty());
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

    #[test]
    fn typed_fields_are_read() {
        let p = Profile::from_json(
            r#"{"name": "Tester", "family": "alphabeta",
                "abilities": {"calc": 3, "vision": 4, "focus": 5, "mental": 6, "opening": 7,
                              "endgame": 8, "positional": 9, "memory": 11, "diligence": 12},
                "personality": {"aggression": 150, "materialism": -120, "structure": 5,
                                "trade": -200, "contempt": 200, "budget_habit": 77},
                "talent": {"stage": 2, "pack_level": 2, "flaw": "endgame", "style_window_cp": 30},
                "referee": false,
                "eval_weights": {"mobility": 1100, "tempo": 0, "no_such_group": 5}}"#,
        )
        .unwrap();
        assert_eq!(p.name, "Tester");
        assert_eq!(p.family, "alphabeta");
        assert_eq!(
            p.abilities,
            Abilities {
                calc: 3,
                vision: 4,
                focus: 5,
                mental: 6,
                opening: 7,
                endgame: 8,
                positional: 9,
                memory: 11,
                diligence: 12
            }
        );
        assert_eq!(
            p.personality,
            Personality {
                aggression: 150,
                materialism: -120,
                structure: 5,
                trade: -200,
                contempt: 200,
                budget_habit: 77
            }
        );
        assert_eq!(
            p.talent,
            Talent { stage: 2, pack_level: 2, flaw: Flaw::Endgame, style_window_cp: Some(30) }
        );
        assert_eq!(p.eval_weights.get(Group::Mobility), 1100);
        assert_eq!(p.eval_weights.get(Group::Tempo), 0);
        assert_eq!(p.eval_weights.get(Group::Rooks), 1000);
        assert!(p.notes.is_empty(), "{:?}", p.notes);
    }

    #[test]
    fn out_of_range_values_are_clamped_with_a_note() {
        let p = Profile::from_json(
            r#"{"abilities": {"vision": 0, "focus": 21, "mental": -5, "memory": 99999999999},
                "personality": {"aggression": 201, "trade": -1000},
                "talent": {"stage": 9, "pack_level": -1, "style_window_cp": 10},
                "eval_weights": {"space": -3, "rooks": 5000}}"#,
        )
        .unwrap();
        assert_eq!((p.abilities.vision, p.abilities.focus), (1, 20));
        assert_eq!((p.abilities.mental, p.abilities.memory), (1, 20));
        assert_eq!((p.personality.aggression, p.personality.trade), (200, -200));
        assert_eq!((p.talent.stage, p.talent.pack_level), (3, 0));
        assert_eq!(p.talent.style_window_cp, Some(20));
        assert_eq!(p.eval_weights.get(Group::Space), 0);
        assert_eq!(p.eval_weights.get(Group::Rooks), GROUP_PERMILLE_MAX);
        assert_eq!(p.notes.len(), 11, "{:?}", p.notes);
        assert!(p.notes.contains(&"abilities.vision 0 clamped to 1".to_string()));
        assert!(p.notes.contains(&"talent.style_window_cp 10 clamped to 20".to_string()));
    }

    #[test]
    fn integers_beyond_64_bits_are_clamped_not_replaced() {
        // Regression (milestone 2 verification): a value such as 2^63 used
        // to count as "not an integer" and fell back to the default.
        let p = Profile::from_json(
            r#"{"abilities": {"vision": 99999999999, "focus": 99999999999999999999,
                              "memory": -99999999999999999999, "mental": 9223372036854775807},
                "personality": {"aggression": 9223372036854775808,
                                "trade": -9223372036854775809},
                "talent": {"stage": 18446744073709551616, "pack_level": -18446744073709551616,
                           "style_window_cp": 100000000000000000000000000000000000000},
                "eval_weights": {"space": 340282366920938463463374607431768211456}}"#,
        )
        .unwrap();
        assert_eq!((p.abilities.vision, p.abilities.focus), (20, 20));
        assert_eq!((p.abilities.memory, p.abilities.mental), (1, 20));
        assert_eq!((p.personality.aggression, p.personality.trade), (200, -200));
        assert_eq!((p.talent.stage, p.talent.pack_level), (3, 0));
        assert_eq!(p.talent.style_window_cp, Some(STYLE_WINDOW_MAX_CP));
        assert_eq!(p.eval_weights.get(Group::Space), GROUP_PERMILLE_MAX);
        assert_eq!(p.notes.len(), 10, "{:?}", p.notes);
        assert!(p.notes.iter().all(|n| n.contains("clamped to")), "{:?}", p.notes);
        assert!(p
            .notes
            .contains(&"abilities.focus 99999999999999999999 clamped to 20".to_string()));
        // Fractions and exponents stay "not an integer", however large.
        let p = Profile::from_json(
            r#"{"abilities": {"vision": 1e30, "focus": 99999999999999999999.5, "mental": -1E400}}"#,
        )
        .unwrap();
        assert_eq!(p.abilities, Abilities::STANDARD);
        assert!(p.notes.iter().all(|n| n.contains("is not an integer")), "{:?}", p.notes);
    }

    #[test]
    fn wrong_types_fall_back_to_defaults_with_a_note() {
        let p = Profile::from_json(
            r#"{"name": 5, "abilities": {"vision": "high", "focus": 3.5, "mental": null,
                                           "memory": [1], "opening": 1e1, "calc": true},
                "personality": 7, "talent": {"stage": "2", "flaw": "lazy", "pack_level": {}},
                "referee": "yes", "eval_weights": []}"#,
        )
        .unwrap();
        assert_eq!(p.abilities, Abilities::STANDARD);
        assert_eq!(p.personality, Personality::NEUTRAL);
        assert_eq!(p.talent, Talent::default());
        assert!(!p.referee);
        assert_eq!(p.eval_weights, GroupWeights::NEUTRAL);
        assert_eq!(p.name, "");
        // name, six abilities, personality, three talent members, referee,
        // eval_weights.
        assert_eq!(p.notes.len(), 13, "{:?}", p.notes);
        // A flaw of the wrong type is unknown, too.
        let p = Profile::from_json(r#"{"talent": {"flaw": 3}}"#).unwrap();
        assert_eq!(p.talent.flaw, Flaw::None);
        assert_eq!(p.notes.len(), 1);
        // The number of notes is bounded.
        let mut text = String::from("{\"abilities\": {");
        for i in 0..500 {
            text.push_str(&format!("\"vision\": {}, ", 100 + i));
        }
        text.push_str("\"focus\": 1}}");
        let p = Profile::from_json(&text).unwrap();
        assert!(p.notes.len() <= MAX_NOTES);
    }

    #[test]
    fn effective_parameters_of_an_ordinary_player() {
        let p = Profile::from_json(
            r#"{"abilities": {"vision": 4, "focus": 5, "mental": 6, "opening": 7, "endgame": 8,
                              "positional": 9, "memory": 11},
                "personality": {"contempt": 100, "budget_habit": 50}}"#,
        )
        .unwrap();
        let e = p.effective();
        assert!(!e.referee && !e.awakened);
        assert_eq!((e.vision, e.focus, e.mental, e.opening), (4, 5, 6, 7));
        assert_eq!((e.endgame, e.positional, e.memory), (8, 9, 11));
        assert_eq!(e.personality.contempt, 100);
        assert_eq!(e.personality.budget_habit, 50);
        assert_eq!(e.tilt_threshold_cp, TILT_THRESHOLD_CP);
        assert_eq!((e.pack_level, e.style_window_cp), (0, 20));

        // A dormant talent (stage 0) is an ordinary player, flaw included.
        let dormant = Profile::from_json(
            r#"{"abilities": {"vision": 4, "focus": 5, "mental": 6, "opening": 7, "endgame": 8,
                              "positional": 9, "memory": 11},
                "personality": {"contempt": 100, "budget_habit": 50},
                "talent": {"stage": 0, "flaw": "glass_mental"}}"#,
        )
        .unwrap();
        assert_eq!(dormant.effective(), e);
    }

    #[test]
    fn effective_parameters_of_talents() {
        let load = |talent: &str| {
            Profile::from_json(&format!(
                r#"{{"abilities": {{"vision": 2, "focus": 2, "mental": 2, "opening": 2,
                                  "endgame": 2, "positional": 2, "memory": 2}},
                    "personality": {{"aggression": 120, "budget_habit": 100}},
                    "talent": {talent}}}"#
            ))
            .unwrap()
            .effective()
        };
        let e = load(r#"{"stage": 1}"#);
        assert!(e.awakened);
        assert_eq!((e.vision, e.focus, e.mental, e.opening), (20, 20, 20, 20));
        assert_eq!((e.endgame, e.positional, e.memory), (20, 20, 20));
        assert_eq!(e.personality.aggression, 120);
        assert_eq!(e.personality.budget_habit, 100);
        assert_eq!((e.pack_level, e.style_window_cp), (0, 25));
        assert_eq!(load(r#"{"stage": 2}"#).style_window_cp, 30);
        assert_eq!(load(r#"{"stage": 3, "pack_level": 3}"#).style_window_cp, 35);
        assert_eq!(load(r#"{"stage": 3, "pack_level": 3}"#).pack_level, 3);
        assert_eq!(load(r#"{"stage": 3, "style_window_cp": 44}"#).style_window_cp, 44);

        let e = load(r#"{"stage": 2, "flaw": "glass_mental"}"#);
        assert_eq!((e.mental, e.focus), (FLAW_MENTAL_LEVEL, 20));
        assert_eq!(e.tilt_threshold_cp, GLASS_TILT_THRESHOLD_CP);
        let e = load(r#"{"stage": 1, "flaw": "endgame"}"#);
        assert_eq!((e.endgame, e.mental), (FLAW_ENDGAME_LEVEL, 20));
        assert_eq!(e.tilt_threshold_cp, TILT_THRESHOLD_CP);
        let e = load(r#"{"stage": 3, "flaw": "budget_binge"}"#);
        assert_eq!(e.personality.budget_habit, FLAW_BUDGET_HABIT);
        assert_eq!(e.personality.aggression, 120);
    }

    #[test]
    fn effective_parameters_of_the_referee() {
        let p = Profile::from_json(
            r#"{"family": "alphabeta", "referee": true,
                "abilities": {"vision": 2, "focus": 2, "mental": 2},
                "personality": {"aggression": 200, "contempt": 200, "budget_habit": -200},
                "talent": {"stage": 2, "pack_level": 2, "flaw": "glass_mental"},
                "eval_weights": {"mobility": 2000}}"#,
        )
        .unwrap();
        let e = p.effective();
        assert!(e.referee && !e.awakened);
        assert_eq!((e.vision, e.focus, e.mental, e.memory), (20, 20, 20, 20));
        assert_eq!(e.personality, Personality::NEUTRAL);
        assert_eq!(e.eval_weights, GroupWeights::NEUTRAL);
        assert_eq!(e.pack_level, 2);
        assert_eq!(e.tilt_threshold_cp, TILT_THRESHOLD_CP);
    }
}
