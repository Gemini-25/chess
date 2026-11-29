//! Parameters of the full evaluation: the player's personality, the group
//! multipliers, and the two abilities that shape the evaluation
//! ("positional sense" and "endgame knowledge").
//!
//! Everything is an integer and is fixed when the `EvalParams` value is
//! built, so `evaluate` itself has no state and no randomness.

use crate::profile::Profile;
use crate::types::Color;

use super::endgame;
use super::psqt;
use super::score::Score;

/// Personality axes in hundredths (-200..=200 corresponds to -2.0..=+2.0).
#[derive(Clone, Copy, PartialEq, Eq, Debug, Default)]
pub struct Personality {
    pub aggression: i32,
    pub materialism: i32,
    pub structure: i32,
    pub trade: i32,
    pub contempt: i32,
    pub budget_habit: i32,
}

/// Largest absolute value of a personality axis (2.00).
pub const AXIS_LIMIT: i32 = 200;

impl Personality {
    /// All axes at zero.
    pub const NEUTRAL: Personality = Personality {
        aggression: 0,
        materialism: 0,
        structure: 0,
        trade: 0,
        contempt: 0,
        budget_habit: 0,
    };

    /// The same personality with every axis clamped to -200..=200.
    pub fn clamped(&self) -> Personality {
        let c = |v: i32| v.clamp(-AXIS_LIMIT, AXIS_LIMIT);
        Personality {
            aggression: c(self.aggression),
            materialism: c(self.materialism),
            structure: c(self.structure),
            trade: c(self.trade),
            contempt: c(self.contempt),
            budget_habit: c(self.budget_habit),
        }
    }
}

/// The evaluation groups. Each group has one multiplier in `GroupWeights`
/// (the training phase adjusts these) and one line in the evaluation trace.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    /// Piece values, bishop pair, material imbalance corrections.
    Material = 0,
    /// Piece-square tables.
    PieceSquare = 1,
    /// Piece mobility.
    Mobility = 2,
    /// Safety of the own king: pawn shelter, pawn storm, open files.
    KingSafety = 3,
    /// Pressure of the own pieces on the enemy king.
    KingAttack = 4,
    /// Isolated, doubled, backward and connected pawns.
    PawnStructure = 5,
    /// Passed pawns and candidates.
    PassedPawns = 6,
    /// Rooks (and queens) on open files and on the seventh rank.
    Rooks = 7,
    /// Minor-piece quality: outposts, bad bishops, trapped bishops.
    Minors = 8,
    /// Space behind the own pawn centre.
    Space = 9,
    /// Hanging and attacked pieces, pawn threats.
    Threats = 10,
    /// The right to move.
    Tempo = 11,
}

pub const NUM_GROUPS: usize = 12;

impl Group {
    pub const ALL: [Group; NUM_GROUPS] = [
        Group::Material,
        Group::PieceSquare,
        Group::Mobility,
        Group::KingSafety,
        Group::KingAttack,
        Group::PawnStructure,
        Group::PassedPawns,
        Group::Rooks,
        Group::Minors,
        Group::Space,
        Group::Threats,
        Group::Tempo,
    ];

    #[inline(always)]
    pub const fn index(self) -> usize {
        self as usize
    }

    /// Name used in profiles (`eval_weights`) and in the evaluation trace.
    pub const fn name(self) -> &'static str {
        match self {
            Group::Material => "material",
            Group::PieceSquare => "piece_square",
            Group::Mobility => "mobility",
            Group::KingSafety => "king_safety",
            Group::KingAttack => "king_attack",
            Group::PawnStructure => "pawn_structure",
            Group::PassedPawns => "passed_pawns",
            Group::Rooks => "rooks",
            Group::Minors => "minors",
            Group::Space => "space",
            Group::Threats => "threats",
            Group::Tempo => "tempo",
        }
    }

    pub fn from_name(name: &str) -> Option<Group> {
        Group::ALL.iter().copied().find(|g| g.name() == name)
    }
}

/// Smallest and largest accepted group multiplier (permille).
pub const GROUP_PERMILLE_MIN: i32 = 0;
pub const GROUP_PERMILLE_MAX: i32 = 4000;

/// One multiplier per evaluation group, in permille (1000 = unchanged).
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct GroupWeights {
    pub permille: [i32; NUM_GROUPS],
}

impl GroupWeights {
    /// Every group at 1000 permille.
    pub const NEUTRAL: GroupWeights = GroupWeights { permille: [1000; NUM_GROUPS] };

    pub fn get(&self, g: Group) -> i32 {
        self.permille[g.index()]
    }

    pub fn set(&mut self, g: Group, permille: i32) {
        self.permille[g.index()] = permille;
    }

    /// The same weights with every value clamped to the accepted range.
    pub fn clamped(&self) -> GroupWeights {
        let mut out = *self;
        for v in out.permille.iter_mut() {
            *v = (*v).clamp(GROUP_PERMILLE_MIN, GROUP_PERMILLE_MAX);
        }
        out
    }
}

impl Default for GroupWeights {
    fn default() -> GroupWeights {
        GroupWeights::NEUTRAL
    }
}

/// Step of the knowledge ladder (`Knowledge::for_level`) that the ability
/// "positional sense" (1..=20) turns into.
///
/// The first steps of the ladder carry too much strength: positional sense
/// 20 against a player on step 1 measured +288..+325 Elo, against a ceiling
/// of 250 for one ability. Abilities 1..=10 therefore use ladder steps 6..=10,
/// two abilities per step (1-2: 6, 3-4: 7, 5-6: 8, 7-8: 9, 9-10: 10), and
/// abilities 10..=20 use steps 10..=20 one to one. The standard player (10)
/// and the full evaluation (20) keep their knowledge.
pub const fn ladder_step(positional: u8) -> u8 {
    let p = if positional < 1 {
        1
    } else if positional > 20 {
        20
    } else {
        positional
    };
    if p >= 10 {
        p
    } else {
        6 + (p - 1) / 2
    }
}

/// Which evaluation knowledge is switched on, and how precise it is.
///
/// This is what the ability "positional sense" (1..=20) turns into. Level 1
/// knows material and coarse piece-square tables only; every further level
/// adds one item or refines one, never removes anything:
///
/// | level | added or refined |
/// |------:|------------------|
/// |  1 | material (flat values) and coarse piece-square tables |
/// |  2 | bishop pair; the right to move (tempo) |
/// |  3 | passed pawns: bonus by rank at 60 % |
/// |  4 | mobility of knights and bishops (linear count) |
/// |  5 | king safety: pawn shelter in front of the king or where it can still castle |
/// |  6 | pawn structure: doubled and isolated pawns |
/// |  7 | rooks on open and half-open files; mobility of rooks and queens |
/// |  8 | piece-square tables and piece values half way to the refined set |
/// |  9 | attack on the enemy king: number and kind of attackers |
/// | 10 | passed pawns at full weight, blockaded or free to advance |
/// | 11 | mobility counted on safe squares with non-linear tables |
/// | 12 | pawn structure: backward and connected pawns, blocked centre pawns |
/// | 13 | king safety: enemy pawn storm, less weight once the enemy queen is gone; rook on the 7th |
/// | 14 | fully refined piece-square tables and piece values |
/// | 15 | threats: hanging pieces and pawn attacks on pieces |
/// | 16 | minor pieces: outposts and bad bishops |
/// | 17 | attack on the enemy king: pressure on the ring, weak squares, safe checks |
/// | 18 | passed pawns: king distances, protected and candidate passers, free path; space |
/// | 19 | threats by minor pieces and rooks, pawn-push threats; trapped bishop, minor behind pawn |
/// | 20 | material imbalance; queen on the 7th, doubled rooks, trapped rook |
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Knowledge {
    /// Piece-square quality: 0 coarse, 1 half refined, 2 refined.
    pub pst: u8,
    pub bishop_pair: bool,
    pub tempo: bool,
    /// 0 off, 1 rank bonus at 60 %, 2 full weight + blockade,
    /// 3 + king distances, protected, candidates, free path.
    pub passed: u8,
    /// 0 off, 1 minors (linear), 2 all pieces (linear),
    /// 3 safe squares with non-linear tables.
    pub mobility: u8,
    /// 0 off, 1 pawn shelter (also at the castling squares), 2 + pawn storm
    /// and half weight without the enemy queen.
    pub shelter: u8,
    /// 0 off, 1 doubled + isolated, 2 + backward, connected, blocked centre.
    pub pawns: u8,
    /// 0 off, 1 open files, 2 + seventh rank, 3 + queen on the seventh,
    /// doubled rooks, trapped rook.
    pub rooks: u8,
    /// 0 off, 1 attackers by number and kind, 2 + ring pressure, weak
    /// squares, safe checks.
    pub attack: u8,
    /// 0 off, 1 hanging pieces + pawn threats, 2 + minor/rook threats and
    /// pawn-push threats.
    pub threats: u8,
    /// 0 off, 1 outposts + bad bishop, 2 + trapped bishop, minor behind pawn.
    pub minors: u8,
    pub space: bool,
    pub imbalance: bool,
}

impl Knowledge {
    /// Level 1: material and coarse piece-square tables only.
    pub const MINIMAL: Knowledge = Knowledge {
        pst: 0,
        bishop_pair: false,
        tempo: false,
        passed: 0,
        mobility: 0,
        shelter: 0,
        pawns: 0,
        rooks: 0,
        attack: 0,
        threats: 0,
        minors: 0,
        space: false,
        imbalance: false,
    };

    /// The knowledge of positional-sense `level` (clamped to 1..=20).
    pub fn for_level(level: u8) -> Knowledge {
        let level = level.clamp(1, 20);
        let mut k = Knowledge::MINIMAL;
        for step in 2..=level {
            match step {
                2 => {
                    k.bishop_pair = true;
                    k.tempo = true;
                }
                3 => k.passed = 1,
                4 => k.mobility = 1,
                5 => k.shelter = 1,
                6 => k.pawns = 1,
                7 => {
                    k.rooks = 1;
                    k.mobility = 2;
                }
                8 => k.pst = 1,
                9 => k.attack = 1,
                10 => k.passed = 2,
                11 => k.mobility = 3,
                12 => k.pawns = 2,
                13 => {
                    k.shelter = 2;
                    k.rooks = 2;
                }
                14 => k.pst = 2,
                15 => k.threats = 1,
                16 => k.minors = 1,
                17 => k.attack = 2,
                18 => {
                    k.passed = 3;
                    k.space = true;
                }
                19 => {
                    k.threats = 2;
                    k.minors = 2;
                }
                _ => {
                    k.imbalance = true;
                    k.rooks = 3;
                }
            }
        }
        k
    }

    /// True when the evaluation has to build the attack maps of all pieces.
    #[inline(always)]
    pub const fn needs_attacks(&self) -> bool {
        self.mobility > 0 || self.attack > 0 || self.threats > 0 || self.passed >= 2
    }
}

/// How strongly one personality axis moves one group: permille of weight
/// per 1.00 of axis value. 250 gives the full 0.5x..1.5x range at -2/+2.
struct AxisEffect {
    group: Group,
    per_unit: i32,
}

/// Aggression acts on the two king groups, and differently on the player's
/// own terms and on the opponent's (spec: "-2: values the safety of its own
/// king; +2: a high weight on the attack on the enemy king, accepts
/// sacrifices"):
///
/// | term                                   | +2.00 | -2.00 |
/// |----------------------------------------|-------|-------|
/// | own attack on the enemy king           | 1.5x  | 0.5x  |
/// | enemy attack on the own king           | 0.5x  | 1.5x  |
/// | shelter of the own king                | 0.5x  | 1.5x  |
/// | shelter of the enemy king              | 1.5x  | 0.5x  |
///
/// An attacker overrates its own attack and shrugs off the one against it;
/// a cautious player does the reverse. `AGGRESSION_OWN` is applied to the
/// terms of the player's own colour, `AGGRESSION_OPPONENT` to the terms of
/// the other colour.
const AGGRESSION_OWN: [AxisEffect; 2] = [
    AxisEffect { group: Group::KingAttack, per_unit: 250 },
    AxisEffect { group: Group::KingSafety, per_unit: -250 },
];
const AGGRESSION_OPPONENT: [AxisEffect; 2] = [
    AxisEffect { group: Group::KingAttack, per_unit: -250 },
    AxisEffect { group: Group::KingSafety, per_unit: 250 },
];

/// Materialism: the positional groups lose weight against material. Piece
/// values themselves move by 5 % per unit (10 % at the ends of the axis).
///
/// The positional effects are half of what the other axes use (0.75x for
/// mobility, minors and rooks at +2, 0.88x for the other five groups): with
/// the full 0.5x a materialist lost about 90 Elo to a neutral player by the
/// evaluation alone, far beyond the 50 Elo a personality may cost
/// (`reports/m2-alphabeta.md`).
const MATERIALISM: [AxisEffect; 9] = [
    AxisEffect { group: Group::Material, per_unit: 50 },
    AxisEffect { group: Group::Mobility, per_unit: -125 },
    AxisEffect { group: Group::Minors, per_unit: -125 },
    AxisEffect { group: Group::Rooks, per_unit: -125 },
    AxisEffect { group: Group::PieceSquare, per_unit: -60 },
    AxisEffect { group: Group::KingAttack, per_unit: -60 },
    AxisEffect { group: Group::PassedPawns, per_unit: -60 },
    AxisEffect { group: Group::PawnStructure, per_unit: -60 },
    AxisEffect { group: Group::Space, per_unit: -60 },
];

/// Structure: pawn structure and space gain weight against open-line
/// activity (rooks on files, mobility).
const STRUCTURE: [AxisEffect; 4] = [
    AxisEffect { group: Group::PawnStructure, per_unit: 250 },
    AxisEffect { group: Group::Space, per_unit: 250 },
    AxisEffect { group: Group::Rooks, per_unit: -250 },
    AxisEffect { group: Group::Mobility, per_unit: -125 },
];

/// Bounds of the personality factor of a group (permille).
pub const PERSONALITY_FACTOR_MIN: i32 = 500;
pub const PERSONALITY_FACTOR_MAX: i32 = 1500;
/// Bounds of the personality factor of the material group (piece values
/// never move by more than 10 %).
pub const MATERIAL_FACTOR_MIN: i32 = 900;
pub const MATERIAL_FACTOR_MAX: i32 = 1100;

/// Personality factor of every group in permille, for the terms of the
/// player's own colour. The effects of the axes on one group add up and the
/// sum is clamped, so no combination of axes leaves the 0.5x..1.5x range
/// (0.9x..1.1x for material). `trade`, `contempt` and `budget_habit` do not
/// touch the evaluation.
pub fn personality_factors(p: &Personality) -> [i32; NUM_GROUPS] {
    factors_for(p, true)
}

/// The same for the terms of the opponent's colour. Only aggression makes a
/// difference between the two: every other axis weighs both colours alike.
pub fn opponent_factors(p: &Personality) -> [i32; NUM_GROUPS] {
    factors_for(p, false)
}

fn factors_for(p: &Personality, own: bool) -> [i32; NUM_GROUPS] {
    let p = p.clamped();
    let mut f = [1000i32; NUM_GROUPS];
    let mut apply = |axis: i32, effects: &[AxisEffect]| {
        for e in effects {
            f[e.group.index()] += e.per_unit * axis / 100;
        }
    };
    apply(p.aggression, if own { &AGGRESSION_OWN } else { &AGGRESSION_OPPONENT });
    apply(p.materialism, &MATERIALISM);
    apply(p.structure, &STRUCTURE);
    for (i, v) in f.iter_mut().enumerate() {
        *v = if i == Group::Material.index() {
            (*v).clamp(MATERIAL_FACTOR_MIN, MATERIAL_FACTOR_MAX)
        } else {
            (*v).clamp(PERSONALITY_FACTOR_MIN, PERSONALITY_FACTOR_MAX)
        };
    }
    f
}

/// Endgame knowledge of an awakened talent with the flaw `"endgame"`.
pub const FLAW_ENDGAME_LEVEL: u8 = 3;

/// Everything `evaluate` needs besides the position.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct EvalParams {
    positional: u8,
    endgame: u8,
    personality: Personality,
    group_permille: GroupWeights,
    pub(crate) know: Knowledge,
    /// Final multiplier of every group in permille for the terms of the
    /// player's own colour: training multiplier times personality factor.
    pub(crate) weight: [i32; NUM_GROUPS],
    /// The same for the terms of the opponent's colour (different from
    /// `weight` only in the two king groups, and only with aggression).
    pub(crate) weight_opponent: [i32; NUM_GROUPS],
    /// The colour the personality belongs to. `None`: the side to move of
    /// whatever position is evaluated (a static evaluation "as the side to
    /// move sees it"). A search fixes the colour with `for_player`, so that
    /// every position of its tree is judged by the same player.
    player: Option<Color>,
    /// Bit `i` set = endgame rule `i` (see `endgame::Rule`) is known.
    pub(crate) rules: u32,
    /// Share of the endgame half of the evaluation the player uses, in
    /// 64ths (`endgame::endgame_grasp` of the endgame level).
    pub(crate) grasp: i32,
    pub(crate) material: [Score; 6],
    /// `[piece type][square]`, White's point of view, `a1 = 0`.
    pub(crate) pst: [[Score; 64]; 6],
}

impl EvalParams {
    /// Builds the parameters of a player.
    ///
    /// * `positional` (1..=20): how much evaluation knowledge is switched on
    ///   (step `ladder_step(positional)` of `Knowledge::for_level`);
    /// * `endgame` (1..=20): how many of the 20 endgame rules are known (see
    ///   `endgame::Rule`); level 1 knows none, level 20 all. Below level 10
    ///   it also limits how much of the endgame half of the evaluation is
    ///   used (`endgame::endgame_grasp`);
    /// * `personality`: moves group weights between 0.5x and 1.5x;
    /// * `group_permille`: one multiplier per group (training).
    ///
    /// Out-of-range arguments are clamped. The personality is the one of
    /// the side to move until `for_player` names a colour.
    pub fn new(
        positional: u8,
        endgame: u8,
        personality: &Personality,
        group_permille: &GroupWeights,
    ) -> EvalParams {
        let positional = positional.clamp(1, 20);
        let endgame = endgame.clamp(1, 20);
        let personality = personality.clamped();
        let group_permille = group_permille.clamped();
        let know = Knowledge::for_level(ladder_step(positional));
        let own = personality_factors(&personality);
        let opponent = opponent_factors(&personality);
        let mut weight = [0i32; NUM_GROUPS];
        let mut weight_opponent = [0i32; NUM_GROUPS];
        for i in 0..NUM_GROUPS {
            weight[i] = group_permille.permille[i] * own[i] / 1000;
            weight_opponent[i] = group_permille.permille[i] * opponent[i] / 1000;
        }
        EvalParams {
            positional,
            endgame,
            personality,
            group_permille,
            know,
            weight,
            weight_opponent,
            player: None,
            rules: endgame::rules_for_level(endgame),
            grasp: endgame::endgame_grasp(endgame),
            material: psqt::build_material(know.pst),
            pst: psqt::build_pst(know.pst),
        }
    }

    /// The regular part of the evaluation of a knowledge-family player
    /// (docs/m3-families.md 6.2): like `new`, but the knowledge is step
    /// `min(20, ladder_step(positional) + heavy::KN_LADDER_SHIFT)` of the
    /// ladder. The extra terms of that family are `heavy::HeavyKnowledge`
    /// (`evaluate_with`).
    pub fn knowledge_player(
        positional: u8,
        endgame: u8,
        personality: &Personality,
        group_permille: &GroupWeights,
    ) -> EvalParams {
        let p = EvalParams::new(positional, endgame, personality, group_permille);
        let step = (ladder_step(p.positional) + super::heavy::KN_LADDER_SHIFT).min(20);
        p.with_knowledge(Knowledge::for_level(step))
    }

    /// The standard player: positional sense 10, endgame knowledge 10,
    /// neutral personality and weights.
    pub fn standard() -> EvalParams {
        EvalParams::new(10, 10, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
    }

    /// The full evaluation: positional sense 20, endgame knowledge 20,
    /// neutral personality and weights (what the referee uses).
    pub fn full() -> EvalParams {
        EvalParams::new(20, 20, &Personality::NEUTRAL, &GroupWeights::NEUTRAL)
    }

    /// The evaluation parameters a profile asks for (integers only), after
    /// the talent and referee rules of `Profile::effective`:
    ///
    /// * `abilities.positional`, `abilities.endgame`: 1..=20, missing = 10;
    /// * `personality.*`: -200..=200 hundredths, missing = 0;
    /// * `eval_weights.<group>`: permille, missing = 1000;
    /// * `talent.stage >= 1`: both abilities behave as 20, except that the
    ///   flaw `"endgame"` pins the endgame knowledge at 3;
    /// * `referee: true`: both abilities 20, a neutral personality and
    ///   neutral group weights.
    ///
    /// Out-of-range values were clamped when the profile was loaded (see
    /// `Profile::notes`).
    pub fn from_profile(profile: &Profile) -> EvalParams {
        let e = profile.effective();
        EvalParams::new(e.positional, e.endgame, &e.personality, &e.eval_weights)
    }

    pub fn positional(&self) -> u8 {
        self.positional
    }

    pub fn endgame(&self) -> u8 {
        self.endgame
    }

    pub fn personality(&self) -> &Personality {
        &self.personality
    }

    pub fn group_permille(&self) -> &GroupWeights {
        &self.group_permille
    }

    pub fn knowledge(&self) -> &Knowledge {
        &self.know
    }

    /// Final multiplier of group `g` in permille for the terms of the
    /// player's own colour.
    pub fn group_weight(&self, g: Group) -> i32 {
        self.weight[g.index()]
    }

    /// Final multiplier of group `g` in permille for the terms of the
    /// opponent's colour.
    pub fn opponent_group_weight(&self, g: Group) -> i32 {
        self.weight_opponent[g.index()]
    }

    /// The same parameters as the evaluation of the player of colour
    /// `player`: every position is then judged from that player's
    /// personality, whoever is to move. Without aggression the colour makes
    /// no difference.
    pub fn for_player(mut self, player: Color) -> EvalParams {
        self.player = Some(player);
        self
    }

    /// The colour the personality belongs to, if one was fixed.
    pub fn player(&self) -> Option<Color> {
        self.player
    }

    /// Group multipliers (permille) for White's and for Black's terms when
    /// a position with `side_to_move` to move is evaluated.
    #[inline]
    pub(crate) fn side_weights(&self, side_to_move: Color) -> (&[i32; NUM_GROUPS], &[i32; NUM_GROUPS]) {
        match self.player.unwrap_or(side_to_move) {
            Color::White => (&self.weight, &self.weight_opponent),
            Color::Black => (&self.weight_opponent, &self.weight),
        }
    }

    /// Bit mask of the endgame rules that are switched on.
    pub fn endgame_rules(&self) -> u32 {
        self.rules
    }

    /// Share of the endgame half of the evaluation in use, in 64ths.
    pub fn endgame_grasp(&self) -> i32 {
        self.grasp
    }

    /// The same parameters with a hand-made set of evaluation knowledge
    /// instead of the one given by the positional-sense level. League play
    /// never uses this; it exists to measure single evaluation terms.
    pub fn with_knowledge(mut self, know: Knowledge) -> EvalParams {
        let mut know = know;
        know.pst = know.pst.min(psqt::PST_QUALITY_MAX);
        self.material = psqt::build_material(know.pst);
        self.pst = psqt::build_pst(know.pst);
        self.know = know;
        self
    }

    /// The same parameters with an explicit set of endgame rules. League
    /// play always uses the prefix given by the endgame level; this exists
    /// so that every rule can be switched and measured on its own.
    pub fn with_endgame_rules(mut self, mask: u32) -> EvalParams {
        self.rules = mask & endgame::ALL_RULES;
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn levels_are_monotone() {
        // Every level differs from the one below and nothing ever shrinks.
        let mut prev = Knowledge::for_level(1);
        assert_eq!(prev, Knowledge::MINIMAL);
        for level in 2..=20u8 {
            let k = Knowledge::for_level(level);
            assert_ne!(k, prev, "level {level} adds nothing");
            assert!(k.pst >= prev.pst);
            assert!(k.bishop_pair >= prev.bishop_pair);
            assert!(k.tempo >= prev.tempo);
            assert!(k.passed >= prev.passed);
            assert!(k.mobility >= prev.mobility);
            assert!(k.shelter >= prev.shelter);
            assert!(k.pawns >= prev.pawns);
            assert!(k.rooks >= prev.rooks);
            assert!(k.attack >= prev.attack);
            assert!(k.threats >= prev.threats);
            assert!(k.minors >= prev.minors);
            assert!(k.space >= prev.space);
            assert!(k.imbalance >= prev.imbalance);
            prev = k;
        }
        let full = Knowledge::for_level(20);
        assert_eq!(
            full,
            Knowledge {
                pst: 2,
                bishop_pair: true,
                tempo: true,
                passed: 3,
                mobility: 3,
                shelter: 2,
                pawns: 2,
                rooks: 3,
                attack: 2,
                threats: 2,
                minors: 2,
                space: true,
                imbalance: true,
            }
        );
        assert_eq!(Knowledge::for_level(0), Knowledge::for_level(1));
        assert_eq!(Knowledge::for_level(99), full);
    }

    #[test]
    fn personality_range() {
        let neutral = personality_factors(&Personality::NEUTRAL);
        assert_eq!(neutral, [1000; NUM_GROUPS]);

        let attacker = Personality { aggression: 200, ..Personality::NEUTRAL };
        let f = personality_factors(&attacker);
        assert_eq!(f[Group::KingAttack.index()], 1500);
        assert_eq!(f[Group::KingSafety.index()], 500);
        let timid = Personality { aggression: -200, ..Personality::NEUTRAL };
        let f = personality_factors(&timid);
        assert_eq!(f[Group::KingAttack.index()], 500);
        assert_eq!(f[Group::KingSafety.index()], 1500);
        // The opponent's king terms move the other way: an attacker plays
        // down the attack on its own king, a cautious player fears it.
        let f = opponent_factors(&attacker);
        assert_eq!(f[Group::KingAttack.index()], 500);
        assert_eq!(f[Group::KingSafety.index()], 1500);
        let f = opponent_factors(&timid);
        assert_eq!(f[Group::KingAttack.index()], 1500);
        assert_eq!(f[Group::KingSafety.index()], 500);

        let greedy = Personality { materialism: 200, ..Personality::NEUTRAL };
        let f = personality_factors(&greedy);
        assert_eq!(f[Group::Material.index()], 1100);
        assert_eq!(f[Group::Mobility.index()], 750);
        assert_eq!(f[Group::Rooks.index()], 750);
        assert_eq!(f[Group::PieceSquare.index()], 880);
        let generous = Personality { materialism: -200, ..Personality::NEUTRAL };
        let f = personality_factors(&generous);
        assert_eq!(f[Group::Material.index()], 900);
        assert_eq!(f[Group::Mobility.index()], 1250);
        assert_eq!(f[Group::PieceSquare.index()], 1120);

        let closed = Personality { structure: 200, ..Personality::NEUTRAL };
        let f = personality_factors(&closed);
        assert_eq!(f[Group::PawnStructure.index()], 1500);
        assert_eq!(f[Group::Space.index()], 1500);
        assert_eq!(f[Group::Rooks.index()], 500);
        assert_eq!(f[Group::Mobility.index()], 750);
        // Every axis but aggression weighs both colours alike.
        for p in [greedy, generous, closed] {
            assert_eq!(personality_factors(&p), opponent_factors(&p));
        }

        // Axes that must not touch the evaluation.
        let other = Personality { trade: 200, contempt: -200, budget_habit: 200, ..Personality::NEUTRAL };
        assert_eq!(personality_factors(&other), [1000; NUM_GROUPS]);
    }

    #[test]
    fn personality_factors_stay_in_bounds_for_every_corner() {
        // All 27 sign combinations of the three axes that act on the
        // evaluation, far outside the legal range to exercise the clamps.
        for a in [-1000, 0, 1000] {
            for m in [-1000, 0, 1000] {
                for st in [-1000, 0, 1000] {
                    let p = Personality { aggression: a, materialism: m, structure: st, ..Personality::NEUTRAL };
                    for f in [personality_factors(&p), opponent_factors(&p)] {
                        for g in Group::ALL {
                            let v = f[g.index()];
                            if g == Group::Material {
                                assert!((900..=1100).contains(&v));
                            } else {
                                assert!((500..=1500).contains(&v), "{g:?} {v}");
                            }
                        }
                        assert_eq!(f[Group::Tempo.index()], 1000);
                        assert_eq!(f[Group::Threats.index()], 1000);
                    }
                }
            }
        }
    }

    #[test]
    fn constructors_clamp() {
        let wild = Personality { aggression: 9999, materialism: -9999, ..Personality::NEUTRAL };
        let mut gw = GroupWeights::NEUTRAL;
        gw.set(Group::Mobility, 99_999);
        gw.set(Group::Space, -5);
        let p = EvalParams::new(0, 200, &wild, &gw);
        assert_eq!(p.positional(), 1);
        assert_eq!(p.endgame(), 20);
        assert_eq!(p.personality().aggression, 200);
        assert_eq!(p.personality().materialism, -200);
        assert_eq!(p.group_permille().get(Group::Mobility), GROUP_PERMILLE_MAX);
        assert_eq!(p.group_permille().get(Group::Space), 0);
        assert_eq!(p.group_weight(Group::Space), 0);
        // Materialism -2.00 raises the mobility weight to 1.25x.
        assert_eq!(p.group_weight(Group::Mobility), GROUP_PERMILLE_MAX * 1250 / 1000);

        let std = EvalParams::standard();
        assert_eq!((std.positional(), std.endgame()), (10, 10));
        assert_eq!(std.group_weight(Group::Material), 1000);
        let full = EvalParams::full();
        assert_eq!((full.positional(), full.endgame()), (20, 20));
        assert_eq!(full.endgame_rules(), endgame::ALL_RULES);
        assert_eq!(full.clone().with_endgame_rules(0b101).endgame_rules(), 0b101);
    }

    #[test]
    fn profile_mapping() {
        let load = |text: &str| EvalParams::from_profile(&Profile::from_json(text).unwrap());
        // Missing members: the standard player.
        assert_eq!(load("{}"), EvalParams::standard());
        assert_eq!(load(r#"{"family":"alphabeta","abilities":{"calc":3}}"#), EvalParams::standard());
        // Abilities, personality and weights are read and clamped.
        let p = load(
            r#"{"abilities":{"positional":17,"endgame":99},
                "personality":{"aggression":150,"materialism":-999,"trade":50},
                "eval_weights":{"mobility":1200,"space":-3,"nonsense":7}}"#,
        );
        assert_eq!((p.positional(), p.endgame()), (17, 20));
        assert_eq!(p.personality().aggression, 150);
        assert_eq!(p.personality().materialism, -200);
        assert_eq!(p.personality().trade, 50);
        assert_eq!(p.group_permille().get(Group::Mobility), 1200);
        assert_eq!(p.group_permille().get(Group::Space), 0);
        assert_eq!(p.group_permille().get(Group::Rooks), 1000);
        // An awakened talent plays with full knowledge ...
        let t = load(r#"{"abilities":{"positional":4,"endgame":4},"talent":{"stage":1}}"#);
        assert_eq!((t.positional(), t.endgame()), (20, 20));
        // ... except for the endgame flaw.
        let t = load(
            r#"{"abilities":{"positional":4,"endgame":15},"talent":{"stage":2,"flaw":"endgame"}}"#,
        );
        assert_eq!((t.positional(), t.endgame()), (20, FLAW_ENDGAME_LEVEL));
        // A dormant talent (stage 0) is an ordinary player.
        let t = load(
            r#"{"abilities":{"positional":4,"endgame":15},"talent":{"stage":0,"flaw":"endgame"}}"#,
        );
        assert_eq!((t.positional(), t.endgame()), (4, 15));
        // The referee: everything at 20, no personality.
        let r = load(
            r#"{"referee":true,"abilities":{"positional":2},"personality":{"aggression":200}}"#,
        );
        assert_eq!(r, EvalParams::full());
    }

    #[test]
    fn group_names_round_trip() {
        for g in Group::ALL {
            assert_eq!(Group::from_name(g.name()), Some(g));
            assert_eq!(Group::ALL[g.index()], g);
        }
        assert_eq!(Group::from_name("nonsense"), None);
    }
}
