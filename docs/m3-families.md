# 마일스톤 3 가문 설계: 인간형, 지식형, MCTS, 계획형

- 기준 날짜: 2026-11-29
- 상태: 설계, 적대적 검토 1회 반영. 1단계(공통 부품 떼어 내기)는 구현 작업본입니다(3.14절). 2단계(인간형)의 구현 기록은 5.11절, 3단계(지식형)는 6.10절, 4단계(MCTS)는 7.18절, 5단계(계획형)는 8.12절입니다. 구현자는 이 문서를 계약으로 따릅니다. 구현하면서 바꾼 점은 이 문서와 `docs/engine-interface.md`를 함께 고칩니다. 검토 지적을 어떻게 처리했는지는 16절에 있습니다.
- 상위 문서: `docs/spec-v2.md`(명세서 사본)와 `docs/engine-interface.md`(실행기 계약). 이 문서가 두 문서와 어긋나면 두 문서가 맞습니다. 명세 문장을 바꾸자는 제안은 15절에 모았습니다.
- 바탕 빌드: 마일스톤 2 v0.2.1(커밋 `7a6027b`). 알파베타 가문(`engine/src/family/alphabeta/`), 평가 함수(`engine/src/eval/`), 프로필(`engine/src/profile.rs`), 실행기(`league/cec/`), 측정 도구(`tools/m2_*.py`). 알파베타 동일성 관문의 기준은 이 커밋이 아니라 그때그때의 병합 기준점입니다(3.13절).
- 가문 이름: `human`(선택 탐색 인간형), `knowledge`(지식형), `mcts`(MCTS 직관파), `planner`(계획형). `config/league.toml`의 환율 키와 같습니다. 심판은 모든 판에서 알파베타 심판 프로필입니다.
- 상수 값은 모두 초기값입니다. 측정으로 바꾸면 이 문서의 표도 고칩니다. 상수 이름은 코드에 그대로 씁니다.

## 1. 요약

- **공통 부품을 먼저 떼어 냅니다.** 프로필에서 실제 값 만들기, 수당 허용량(k = 30 + 7.5 × 예산 습관), 잡음, 멘탈 흔들림, 근소한 후보 가운데 성향으로 고르기, 오프닝 지식 수와 심판 탐색, `info string` 어휘, 한 수의 처리 순서를 `engine/src/family/common/`으로 옮깁니다. 알파베타 탐색기(`Searcher`)는 트리 정책을 타입 매개변수로 받게 바꿉니다(`Searcher<T: TreePolicy>`, 알파베타는 `AlphaBetaTree`). 알파베타의 코드에는 노드마다 도는 분기가 하나도 늘지 않습니다. 평가 함수도 같은 방식으로 덧붙일 항목을 타입으로 받습니다(`evaluate_with<X: EvalExtra>`).
- **알파베타 동일성 관문.** 알파베타 출력은 바탕 빌드와 바이트 단위로 같아야 합니다. 병합 기준점으로 만든 기준 실행 파일과 줄 단위로 대조하는 관문을 1단계 끝에 전체로, 2~6단계 끝과 커밋 직전마다 빠른 묶음으로, 마지막에 다시 전체로 돌립니다(3.13절, 13절).
- **인간형**은 섀넌 B형 선택 탐색입니다. 수를 두지 않고 매기는 싼 점수로 조용한 수 K개(시야 1에서 2개, 10에서 5개, 20에서 8개)를 고르고, 잡는 수·퀸 승급과 체크 최대 3개는 개수와 상관없이 더합니다. 고르지 않은 수는 보지 않습니다. 정지 탐색과 평가 함수는 알파베타의 것을 그대로 씁니다.
- **지식형**은 평가 항목을 12개 더한 무거운 평가와, 단계를 나눈 수 정렬(전치표 수, 손해 없는 잡는 수, 그래도 자르지 못하면 남은 수를 자식 포지션에 들어가 평가한 순서)을 쓰는 얕은 탐색입니다. 정렬을 위해 들어간 포지션도 노드로 셉니다. 깊이는 반복 심화가 예산 안에서 닿는 곳까지입니다.
- **MCTS**는 정수만 쓰는 PUCT 몬테카를로 트리 탐색입니다. 잎은 정지 탐색 뒤 평가하고, 센티폰을 승률 꼴 정수(Q, ±1,000,000)로 바꿉니다. 이 눈금은 평가 범위 전체에서 순증가합니다(±1,000센티폰까지 로지스틱, 그 바깥은 직선). 값을 올려 보낼 때 평균과 최선값을 가문 고정 비율(평균 몫 초기값 50%, 하한 30%)로 섞습니다. 시야는 점진적 확장의 폭을 정합니다. 트리 메모리는 `Hash`와 기억력에서 나온 개수 한도 안에 둡니다. 플레이아웃 하나는 노드를 적어도 하나 씁니다.
- **계획형**은 계획 8개 가운데 하나를 4수마다 고르고(계획이 성립하지 않으면 바로), 계획의 진척을 평가 항목으로 더하고, 계획에 맞는 수를 수 정렬과 루트 점수에서 우대하는 알파베타입니다. 보고하는 점수에는 루트 가산점이 들어 있습니다(계획형의 주관입니다). 지금 계획을 `info string plan=...` 한 줄로 내보냅니다.
- **모든 가문**은 노드 정의, 노드 한도, 수당 허용량(보통 수는 끝까지 씀), 잡음, 멘탈, 근소한 후보 고르기, 오프닝 지식 수, 재능 규칙(각성, 약점, 후보 폭, 팩 세기)을 같은 코드로 씁니다. 오프닝 지식 수와 심판 탐색은 가문과 무관하게 같은 알파베타 탐색입니다. 성향 선택 뒤에 수를 바꾸는 팩(인간형 검산, 계획형 계획 검사)은 드라이버의 마무리 갈고리(`finish`)에서 돌고, 바꾼 사실을 자기 줄로 알립니다.
- **측정은 이 단계의 일이 아닙니다.** 환율 곡선, 가문 균형, 시험 리그, 가문 구별, 성향 검증과 손실, 민감도 표, 재능 검증을 위한 도구를 만들고 아주 작은 예산과 판 수로만 돌려 봅니다(12절). 예외는 지식형과 MCTS를 만든 직후의 작은 판정 대국(각 80판)입니다(13절).
- **가장 큰 위험**은 MCTS와 지식형의 강도입니다. 신경망 없이 평균을 쓰는 MCTS는 같은 노드의 알파베타보다 수백 Elo 약할 수 있고, 지식형은 정렬 비용 때문에 2~3수 얕게 읽을 수 있습니다. 환율 상한 4배로 메우지 못하면 명세대로 탐색 설계를 고쳐야 합니다(14절). MCTS의 노드 세는 법은 환율 곡선을 재기 전에 사용자가 정해야 합니다(15절 질문 7).

## 2. 마일스톤 2에서 이어받는 것

| 부품 | 지금 위치 | 마일스톤 3에서 |
|---|---|---|
| 평가 함수 12묶음, 지식 단계표, 종반 규칙 20개, 성향 가중치 | `engine/src/eval/` | 모든 가문이 씁니다. 지식형은 항목을 더하고(6.2절), 계획형은 계획 항목을 더합니다(8.4절). 둘 다 `evaluate_with<X: EvalExtra>`의 덧붙임 타입으로 넣고, `EvalParams`와 `evaluate`는 바꾸지 않습니다(3.11절 5) |
| 실제 값(`Profile::effective`) | `engine/src/profile.rs` | 그대로. 각성, 약점, 심판 규칙이 모든 가문에 같습니다 |
| 알파베타 탐색, 정지 탐색, 전치표, 수 정렬, 가문 팩 | `engine/src/family/alphabeta/` | 인간형·지식형·계획형의 트리 함수와 MCTS의 잎 계산이 이 탐색기의 부품을 씁니다(3.11절) |
| 성향 적합도(`style_affinity`), 교환 계산(`see`) | `engine/src/eval/style.rs`, `see.rs` | 그대로 |
| 실행기, 판정, 예산, 저장 | `league/cec/` | 가문 목록, 계획 표시, 도구 몇 개를 더합니다(12절) |

## 3. 공통 부품

### 3.1 배치

```
engine/src/family/
  mod.rs              Family 트레이트, 등록, FAMILY_NAMES (+ human, knowledge, mcts, planner)
  common/
    mod.rs
    setup.rs          PlayerSetup: 실제 값 -> 잡음 폭, 무승부 가치, 표 크기, 후보 폭, 팩 세기
    game.rs           GameState: 판의 기본분, 직전 자기 평가, 흔들림(Pressure)
    budget.rs         수당 허용량과 Budget (alphabeta/time.rs에서 옮김)
    noise.rs          잡음 (alphabeta/noise.rs에서 옮김)
    tt.rs             전치표 (alphabeta/tt.rs에서 옮김)
    style.rs          근소한 후보의 자료형, 후보 지우기, 성향으로 고르기 (alphabeta/style.rs와 search.rs 일부)
    book.rs           오프닝 지식 수 판단, 오프닝 지식 탐색, 심판 탐색 (alphabeta/mod.rs 일부)
    report.rs         info string 키 목록과 줄 순서
    driver.rs         한 수의 처리 순서 (FamilyCore 트레이트, play_move, finish 갈고리)
    track.rs          판 이어짐 확인: 직전에 탐색한 포지션을 새 포지션이 잇는지 (8.7절, 7.17절)
    scale.rs          센티폰 <-> Q 표, 고정소수점 제곱근 (MCTS와 보고용)
  alphabeta/          가문 자체. search.rs의 Searcher를 TreePolicy로 일반화합니다 (3.11절)
  human/              mod.rs, select.rs, search.rs, pack.rs
  knowledge/          mod.rs, search.rs, pack.rs        (+ engine/src/eval/heavy.rs)
  mcts/               mod.rs, tree.rs, select.rs, prior.rs, leaf.rs, pack.rs
  planner/            mod.rs, state.rs, search.rs, pack.rs  (+ engine/src/eval/plan.rs)
```

- `alphabeta`에서 옮긴 모듈은 옛 경로에서 `pub use crate::family::common::noise;`처럼 다시 내보내, 기존 테스트와 예제(`examples/abmatch.rs`)가 고치지 않아도 빌드되게 합니다.
- `common::book`은 알파베타 탐색을 부릅니다(오프닝 지식과 심판은 알파베타입니다). 그래서 `common`이 `alphabeta::search`에 기대는 방향이 하나 생깁니다. 다른 의존은 `alphabeta -> common`입니다.

### 3.2 옮기는 것과 새로 만드는 것

| 부품 | 내용 | 알파베타 출력이 그대로인 이유 |
|---|---|---|
| `common::setup` | `SearchParams::for_player`, `for_referee`에서 가문과 무관한 부분: 잡음 폭(`DEFICIT_PERMILLE`), `contempt_shift`, `table_entries`, `referee_table_entries`, `history_slots`, `book_moves`, 상수 | 식과 상수를 옮길 뿐입니다. `SearchParams`는 `PlayerSetup`에 시야 한도, 킬러 수, 팩 기능표를 붙여 만듭니다 |
| `common::game` | `AlphaBeta`의 `game_base`, `last_score`와 흔들림 판단 | 조건, 순서, 갱신 시점이 같습니다(3.4절) |
| `common::budget` | `move_allowance`, `Budget::{fixed, plan, UNLIMITED}` | 파일 이동 |
| `common::noise`, `common::tt` | 그대로 | 파일 이동 |
| `common::style` | `StyleCandidate`, `StyleOff`, `StyleOutcome`, `StylePass`, `style_outcome`의 지우기 규칙(순수 함수로), `choose`, `preferred` | 후보 탐색(`style_pass`) 자체는 `Searcher`에 남습니다. 지우기 규칙은 입력(후보, 루트 수의 점수와 깊이, 최종 최선)만 받는 함수로 바뀝니다 |
| `common::book` | `book_moves`, 오프닝 지식 수 판단, 심판 설정 탐색(표 맞추기·비우기 포함) | `AlphaBeta`는 지금처럼 자기 `Tables`를 넘깁니다(3.8절) |
| `common::report` | 키 목록, 줄 순서 | 알파베타의 줄 순서를 기준으로 정했습니다(3.9절) |
| `common::driver` | `AlphaBeta::search`의 뼈대 | 같은 순서로 같은 함수를 부릅니다. 알파베타의 `finish`는 기본 구현(아무것도 하지 않음)입니다(3.10절) |
| `common::track` | 새로 만듭니다 | 알파베타는 쓰지 않습니다(알파베타의 판 사이 상태는 지금처럼 `ucinewgame`과 옵션 변경으로만 지웁니다) |
| `common::scale` | 새로 만듭니다 | 알파베타는 쓰지 않습니다 |

### 3.3 `PlayerSetup`: 프로필에서 실제 값으로

```rust
pub struct PlayerSetup {
    pub referee: bool,
    pub eval_noise_cp: i32,   // 평가값 잡음 폭
    pub root_noise_cp: i32,   // 루트 점수 잡음 폭
    pub draw_score: i32,      // 자기 쪽에서 본 무승부 가치
    pub tt_entries: usize,
    pub history_slots: usize,
    pub pack_level: u8,
    pub style_window_cp: i32,
}
impl PlayerSetup {
    pub fn for_player(e: &Effective, o: &EngineOptions, under_pressure: bool) -> PlayerSetup;
    pub fn for_referee(e: &Effective, o: &EngineOptions, node_cap: Option<u64>) -> PlayerSetup;
}
```

식은 마일스톤 2와 같습니다.

```
deficit(level, max)  = DEFICIT_PERMILLE[level - 1] * max / 1000         (level 1..20)
eval_noise_cp        = deficit(focus, 20) + (흔들림 ? deficit(mental, 30)  : 0)
root_noise_cp        = deficit(focus, 42) + (흔들림 ? deficit(mental, 100) : 0)
draw_score           = DrawScore - contempt * 15 / 100                   (심판은 0)
tt_entries           = table_entries(memory, B, Hash)                    (심판: referee_table_entries(노드 한도))
history_slots        = clamp(tt_entries / 8, 32, 8192)
```

- 심판이면 잡음 폭과 무승부 가치가 0입니다.
- 집중력과 멘탈은 모든 가문에서 이 두 잡음 폭으로만 작용합니다. 그래서 "잡음을 끈 선수"는 집중력 20, 멘탈 20인 선수와 같습니다(가문 구별 검증에서 씁니다, 12.4절).

### 3.4 `GameState`와 멘탈

```rust
pub struct GameState { game_base: Option<i64>, last_score: Option<i32> }
pub struct Pressure  { pub score: bool, pub budget: bool }
```

- `observe(e, limits)`: 노드 시계의 남은 예산을 돌려줍니다. 심판이 아니고 `game_base`가 비어 있으면 그 값을 판의 기본분으로 삼습니다(`ucinewgame` 뒤 첫 노드 시계 `go`).
- `pressure(e, remaining)`: `score = last_score <= e.tilt_threshold_cp`(보통 −150, 유리 멘탈 −60), `budget = remaining * 5 < game_base`.
- 흔들림은 `e.mental < 20 && (score || budget)`입니다. 흔들리면 `info string tilt=score|budget|score+budget`을 냅니다.
- `record(e, score)`: 심판이 아니면 그 수의 최종 점수를 `last_score`로 둡니다. 최종 점수는 마지막 `info` 줄에 보고하는 점수와 같습니다: 성향 선택 뒤의 점수이고, 마무리 갈고리가 수를 바꿨으면 바꾼 수의 점수입니다(3.10절). 오프닝 지식 수도 포함합니다. MCTS는 보고하는 센티폰 값(7.8절)이고, 계획형은 루트 가산점이 든 값입니다(8.5절).
- `clear()`: `ucinewgame`과 옵션·프로필 변경 때.

### 3.5 수당 허용량과 예산

- 허용량은 모든 가문이 같습니다: `allowance = min(remaining, remaining * 40 / (1200 + 3 * habit) + max(0, increment))`. `habit`은 실제 예산 습관(예산 폭식이면 −200)입니다. 새 가문의 `Family::node_allowance`는 `common::budget::move_allowance`를 부릅니다.
- `Budget::plan(limits, single_reply)`도 같습니다. 노드 시계에서 합법수가 하나면 상한을 허용량의 1/4로, "새로 시작하지 않는 선"을 1/16로 둡니다. 알파베타 계열 가문(알파베타, 인간형, 지식형, 계획형)은 새 반복을, MCTS는 새 플레이아웃을 그 선 뒤에 시작하지 않습니다.
- 보통 수는 허용량을 끝까지 씁니다. 가문 팩이 한 수를 여러 단계로 나누는 경우(인간형 검산 5.8절, 계획형 계획 검사 8.8절, MCTS 루트 미리 검증 7.14절)에도 앞 단계만 몫으로 묶고, **마지막 단계가 남은 노드를 모두 씁니다.** 계획형은 검사를 하지 않는 수에서 계획 탐색이 마지막 단계이므로 상한에 닿은 뒤 남은 노드까지 이어 씁니다(8.8절). 그래서 노드를 남기는 경우는 계약의 두 예외(합법수 하나, 트리가 허용량보다 작음)뿐이고, 11.1절 1번과 11번(`= N`)이 모든 가문과 팩 단계에 그대로 걸립니다.
- 후보 탐색을 하는 구간(예산의 앞쪽 1/4)은 언제나 **그 수의 허용량 전체**의 1/4입니다. 팩이 앞 단계의 상한을 줄여도 이 선은 줄지 않습니다(`TreePolicy::style_node_cap`, 3.11절).

### 3.6 잡음

`Noise`는 바뀌지 않습니다. 잡음은 (시드, 선수의 색, 포지션 해시)의 함수이고 삼각 분포이며, 루트 잡음은 열여섯 수에 하나꼴로 두 배가 됩니다. 메이트 점수에는 붙지 않습니다. 가문마다 붙는 자리는 다음과 같습니다.

| 가문 | 평가값 잡음 | 루트 잡음 |
|---|---|---|
| 알파베타, 인간형, 지식형, 계획형 | 탐색이 쓰는 모든 정적 평가 | 루트 수의 점수(그 수를 둔 뒤 포지션의 해시) |
| MCTS | 잎의 정지 탐색 안의 모든 정적 평가 | 마지막 수 고르기와 후보 점수(7.8절) |
| 계획형만 | 계획 적합도(8.3절)에도 `noise.eval(key ^ PLAN_SALT ^ id)`의 2배 | |

### 3.7 근소한 후보 가운데 성향으로 고르기

명세의 둘째 겹(루트에서 최선과 후보 폭 이내인 후보 가운데 성향에 가장 맞는 수)은 모든 가문이 같은 자료형과 같은 고르기 함수를 씁니다.

- 알파베타 계열 네 가문은 알파베타의 후보 탐색(`style_pass`)을 그대로 씁니다. 반복이 끝날 때마다, 예산의 앞쪽 1/4(허용량 전체의 1/4, 3.5절) 안에서, "최선 − 후보 폭"을 아래 끝으로 하는 창으로 루트 수를 다시 탐색합니다. 그 뒤의 반복은 후보를 지우는 데만 씁니다. 인간형은 루트 후보로 고른 수만 루트 수이므로 그 안에서만 후보가 나옵니다.
- 후보와 최선의 점수는 같은 눈금이어야 합니다. 계획형은 루트 가산점이 든 점수로 후보 탐색, 고르기, 보고를 모두 합니다(8.5절). 그래서 계약의 규칙(둔 수의 점수가 `bestcp − window` 이상 `bestcp` 이하)이 모든 가문에 그대로 걸립니다. 예외는 마무리 갈고리가 수를 바꿔 `hcheck=demoted`나 `plancheck=overruled` 줄을 낸 수뿐입니다(3.10절).
- MCTS는 반복 심화가 없어서 방문 수로 후보를 정합니다(7.9절). 따로 탐색하지 않으므로 후보에 드는 노드가 없습니다. 성향이 0인 선수도 같은 탐색을 하므로 비용은 모두에게 같습니다.
- 끄는 조건은 모두 같습니다: 자기 평가의 절댓값이 200센티폰 초과, 메이트가 보임, 합법수 하나, 후보를 견주지 못함(`depth`).
- 고르기는 `style_affinity`가 가장 높은 수이고, 같으면 탐색 순서가 앞인 수이며, 최선 수가 맨 앞입니다. 무승부 회피와 예산 습관은 쓰지 않습니다.

### 3.8 오프닝 지식 수와 심판

- **오프닝 지식 수는 가문과 무관합니다.** 자기 차례 번호(기보 길이 ÷ 2)가 `book_moves(opening)`보다 작으면, 어느 가문이든 같은 탐색을 합니다: 알파베타 심판 설정(`PlayerSetup::for_referee`, 알파베타 `PackFeatures::for_level(선수의 pack_level)`), `EvalParams::full()`, 잡음 없음, 8 × `BaseBudget` 노드, 후보 탐색과 성향 선택 켬. 시작 전과 끝난 뒤에 표를 비웁니다. 마지막 `info` 줄은 `nodes 0`이고 바로 앞 줄이 `info string book=1 realnodes=<n>`입니다.
- 같은 (포지션과 기보, 성향, 후보 폭, `pack_level`, `BaseBudget`)이면 다섯 가문의 출력은 `family` 줄과 계획형의 `plan` 줄만 다릅니다. 이것을 테스트로 확인합니다(11.1절).
- **심판 탐색도 가문과 무관합니다.** 프로필이 `"referee": true`이면 `family`가 무엇이든 알파베타 심판 탐색을 합니다. 출력은 `family` 줄만 다릅니다. 실행기는 지금처럼 심판에 `"family": "alphabeta"`를 보냅니다.
- **표:** 알파베타는 지금처럼 자기 `Tables`를 오프닝 지식 탐색에 함께 씁니다(표 크기를 바꾸고 비우는 순서까지 같게 하려는 것입니다). 다른 가문은 `book_tables: alphabeta::Tables`를 따로 두고, 처음 쓸 때 크기를 정하며, `ucinewgame`에 비웁니다.
- **가문 상태는 건드리지 않습니다.** 알파베타가 아닌 가문은 오프닝 지식 수와 심판 탐색에서 `book_tables`만 씁니다. 가문의 전치표와 히스토리, 지식형의 평가 캐시, MCTS의 잎 캐시와 검증 표, 계획형의 두 표는 그 수 앞뒤로 같습니다. 바뀌는 것은 계획형의 계획 상태(계획 고르기)와 판 이어짐 기록(`GameTrack`)뿐입니다. 심판 탐색은 판 이어짐 기록도 바꾸지 않습니다. 테스트로 확인합니다(11.1절 15번).
- **팩 줄은 없습니다.** 오프닝 지식 수와 심판 탐색에는 인간형 검산, MCTS 검증, 계획 검사가 돌지 않으므로 `hcheck`, `verifynodes`, `plancheck` 줄을 내지 않습니다(3.9절).
- **계획형:** 오프닝 지식 수에서도 계획을 고르고 계획 줄을 냅니다(8.6절). 팩 2단계 이상이면 상대 계획 고르기도 돌아 상태가 바뀌지만, 그 줄(`plancheck ... oppplan=`)은 내지 않습니다. 탐색 자체에는 계획이 들어가지 않습니다.

### 3.9 출력: `info string` 어휘

실행기(`league/cec/uci.py`의 `parse_info_string`)는 한 수의 모든 `info string` 줄에서 `키=값` 토큰을 모아 **사전 하나**로 합칩니다. 그래서 키는 줄이 달라도 겹치면 안 됩니다(`depth`는 이미 `style` 줄이 씁니다). 줄 순서는 다음과 같이 고정합니다.

```
family -> tilt -> stop -> style -> (가문 줄들) -> book | (qnodes -> stylenodes)
```

알파베타에는 가문 줄이 없으므로 지금 순서와 같습니다. 전체 키 목록입니다.

| 줄의 첫 키 | 같은 줄의 키 | 가문 | 나오는 때 |
|---|---|---|---|
| `family` | | 모두 | 항상 |
| `tilt` | | 모두 | 흔들린 수 |
| `stop` | | 모두 | 합법수가 있는 포지션 |
| `style` | `window`, `candidates`, `depth`, `best`, `bestcp`, `reason` | 모두 | 심판이 아닌 탐색 |
| `hsel` | `hroot` | human | 심판과 오프닝 지식 수가 아닐 때 |
| `hcheck` | `hchecknodes`, `hfrom`, `hcheckdepth` | human | 팩 1단계 이상이고 심판과 오프닝 지식 수가 아닐 때 |
| `evalnodes` | | knowledge | 심판과 오프닝 지식 수가 아닐 때 |
| `playouts` | `treenodes`, `walknodes`, `treebytes`, `treefull` | mcts | 심판과 오프닝 지식 수가 아닐 때 |
| `verifynodes` | `rootverify` | mcts | 팩 1단계 이상이고 심판과 오프닝 지식 수가 아닐 때 |
| `plan` | `plantarget`, `planage`, `planchange`, `planfit` | planner | 심판이 아닌 모든 수(오프닝 지식 수 포함) |
| `plancheck` | `oppplan` | planner | 팩 1단계 이상이고 심판과 오프닝 지식 수가 아닐 때 |
| `book` | `realnodes` | 모두 | 오프닝 지식 수 |
| `qnodes` | | 모두 | 오프닝 지식 수가 아닐 때 |
| `stylenodes` | | 모두 | 심판과 오프닝 지식 수가 아닐 때(MCTS는 항상 0) |

- 값에는 공백을 넣지 않습니다. 쓸 수 있는 글자는 영문자, 숫자, `_ : + - / .`입니다.
- `common::report`는 키 목록을 상수로 두고, 테스트가 (1) 한 수의 줄들을 실행기처럼 합쳤을 때 키가 겹치지 않는지, (2) 줄 순서가 위와 같은지 확인합니다. 이 테스트는 보통 수뿐 아니라 팩 3단계 프로필의 오프닝 지식 수와 심판 탐색에도 돌립니다(그때 팩 줄이 없어야 합니다).
- `oppplan`은 `plancheck` 줄에만 있으므로 오프닝 지식 수에는 나오지 않습니다(3.8절).

### 3.10 한 수의 처리 순서 (`common::driver`)

```rust
pub(crate) trait FamilyCore {
    const NAME: &'static str;
    fn clear(&mut self);                                     // 가문의 표와 판 사이 상태
    fn book_tables(&mut self) -> &mut alphabeta::Tables;     // 알파베타는 자기 표
    fn before_move(&mut self, pos: &Position, e: &Effective, setup: &PlayerSetup, book: bool) {}
        // 계획형: 판 이어짐 확인과 계획 고르기. MCTS: 판 이어짐 확인
    fn play(&mut self, ctx: &MoveContext, monitor: &mut dyn SearchMonitor) -> CoreOutcome;
    /// 성향 선택 뒤에 도는 팩 단계(인간형 검산, 계획형 계획 검사). 기본은 아무것도 하지 않음.
    fn finish(&mut self, ctx: &MoveContext, outcome: &CoreOutcome, choice: &Choice,
              monitor: &mut dyn SearchMonitor) -> Finish { Finish::NONE }
    fn family_lines(&mut self, pos: &Position, played: Move, book: bool) -> Vec<(String, String)> { vec![] }
}

pub(crate) struct Finish {
    pub nodes: u64,                 // 이 단계가 쓴 노드 (전체 노드에 더함)
    pub qnodes: u64,                // 그 가운데 정지 탐색 노드
    pub stop: Option<StopReason>,   // 이 단계가 돌았으면 그 멈춤 이유
    pub change: Option<Override>,   // 수를 바꿨으면
}
pub(crate) struct Override { pub mv: Move, pub score: i32, pub pv: Vec<Move> }
```

```
play_move(core, game, request, monitor):
  e = profile.effective()
  remaining = game.observe(e, limits)
  lines = [family=<NAME>]
  if 합법수 없음: 메이트면 Mate(0), 아니면 Cp(PlayerSetup::for_player(e, o, false).draw_score), 노드 0, lines만
  book = !e.referee && history_len/2 < book_moves(e.opening) && node_limit != Some(0)
  if !e.referee:
      p = game.pressure(e, remaining); under = e.mental < 20 && (p.score || p.budget)
      setup = PlayerSetup::for_player(e, options, under)      // 부작용 없는 계산
      core.before_move(pos, e, &setup, book)                  // 계획형: 계획 고르기 (오프닝 지식 수 포함)
  fin = Finish::NONE
  if e.referee || book:
      outcome = common::book::search(core.book_tables(), pos, e, options, limits, book, monitor)
      choice  = style::choose(pos, &e.personality, &outcome)
  else:
      budget  = Budget::plan(limits, 합법수 == 1)
      ctx     = MoveContext{pos, limits, e, options, setup, budget}
      outcome = core.play(&ctx, monitor)
      if under: lines.push(tilt=...)
      choice  = style::choose(pos, &e.personality, &outcome)
      fin     = core.finish(&ctx, &outcome, &choice, monitor)  // 노드 한도는 budget.hard - outcome.nodes
  (mv, score, pv) = fin.change가 있으면 그 수·점수·수순, 없으면 choice의 것
  if !e.referee: game.record(e, score)
  lines.push(stop=<fin.stop이 있으면 그것, 없으면 outcome.stop>)
  lines.push(style=...) (있으면. 성향 선택의 기록이므로 fin.change와 상관없이 choice 그대로)
  lines.extend(core.family_lines(pos, mv, book)) (심판이 아닐 때. hcheck, plancheck 줄이 여기 있음)
  book이면 lines.push(book=1 realnodes=<n>), nodes = 0
  아니면 lines.push(qnodes=<outcome.qnodes + fin.qnodes>), 후보 탐색을 켰으면 lines.push(stylenodes=...)
         nodes = outcome.nodes + fin.nodes
  마지막 info 줄: depth = outcome.depth, score = Score::from_internal(score), pv = pv (pv[0] = mv)
```

- **마무리 갈고리의 규칙.** `finish`는 성향 선택이 끝난 수를 받아, 팩이 맡은 검사를 남은 노드(`budget.hard − outcome.nodes`)로 합니다. 쓴 노드는 모두 `nodes`에 들어가고, 노드 한도 확인과 1,024노드마다의 확인은 같은 `count_node`를 거칩니다. 수를 바꾸면 마지막 `info` 줄의 `score`와 `pv`가 바꾼 수의 것이 되고, `last_score`도 그 점수입니다. `style` 줄은 성향 선택의 기록으로 그대로 남고, 왜 수가 바뀌었는지는 `hcheck=demoted hfrom=<수>`나 `plancheck=overruled` 줄이 알립니다.
- **성향 창 규칙의 예외.** 계약 8절의 "둔 수의 점수는 `bestcp − window` 이상 `bestcp` 이하"는 위 두 줄 가운데 하나가 있는 수에서만 깨질 수 있습니다. `engine-interface.md` 8절과 11.1절 10번 테스트에 이 예외를 적습니다(12.5절).
- `finish`는 오프닝 지식 수와 심판 탐색에서 부르지 않습니다. MCTS와 지식형은 기본 구현(아무것도 하지 않음)이고, 알파베타도 마찬가지라 출력이 바뀌지 않습니다.
- 알파베타의 `search`는 이 함수 하나를 부르는 것으로 바뀝니다. 지금은 흔들림을 보통 수의 갈래 안에서만 계산하지만, 이 계산에는 부작용이 없으므로 앞으로 옮겨도 출력이 같습니다. 그 밖에 부르는 함수와 순서는 지금과 같습니다.

### 3.11 알파베타 탐색기를 다른 가문에 여는 방법

인간형, 지식형, 계획형은 트리 함수만 다르고, MCTS는 정지 탐색과 얕은 알파베타를 잎에서 씁니다. 다른 가문의 코드가 알파베타의 실행 경로에 들어오지 않도록, 실행 중 분기(`enum`)가 아니라 **타입 매개변수**로 엽니다. 알파베타는 기본 정책으로 컴파일되고, 그 코드는 지금 코드와 같습니다.

1. **트리 정책.** `Searcher`를 `Searcher<'a, T: TreePolicy = AlphaBetaTree>`로 바꾸고 필드 `tree: T`를 둡니다.

   ```rust
   pub(crate) trait TreePolicy: Sized {
       /// 루트 아래 포지션 하나 (지금의 Searcher::node)
       fn node(s: &mut Searcher<'_, Self>, depth: i32, ply: usize, alpha: i32, beta: i32,
               is_pv: bool, can_null: bool, last_to: Square) -> i32;
       /// 선수가 보는 정적 평가 (지금의 Searcher::static_eval). 캐시를 쓰려고 &mut
       fn static_eval(s: &mut Searcher<'_, Self>) -> i32;
       /// Searcher::new 안, init_root_moves 바로 뒤. 노드를 쓰지 않음 (인간형: 루트 후보로 줄이기)
       fn init_root(s: &mut Searcher<'_, Self>) {}
       /// run 안, 첫 poll 뒤 첫 반복 전. 노드를 쓸 수 있음 (지식형: 루트 평가 정렬)
       fn prepare_root(s: &mut Searcher<'_, Self>) {}
       /// 반복이 끝난 뒤, 후보 탐색 다음 (인간형: 루트 메이트 막이, 팩 2 다시 보기)
       fn after_iteration(s: &mut Searcher<'_, Self>, depth: u32, score: i32) -> IterNext { IterNext::Deeper }
       /// 루트 수 index의 가산점 (계획형)
       fn root_bonus(s: &Searcher<'_, Self>, index: usize) -> i32 { 0 }
       /// 후보 탐색을 하는 노드 선 (팩이 앞 단계 상한을 줄여도 허용량의 1/4)
       fn style_node_cap(s: &Searcher<'_, Self>) -> u64 { s.node_limit / STYLE_PASS_BUDGET_DIVISOR }
   }
   pub(crate) enum IterNext { Deeper, RepeatDepth }   // RepeatDepth: 루트 수를 더했으니 같은 깊이를 다시
   pub(crate) struct AlphaBetaTree;                    // node(): 지금의 pack_on 분기 그대로, static_eval(): 지금 코드
   ```

   - `AlphaBetaTree::node`는 지금의 `Searcher::node` 본문(`pack_on`이면 `pack_negamax`, 아니면 `negamax`)을 그대로 옮긴 것입니다. 알파베타 팩의 실행 중 분기는 마일스톤 2부터 있던 것이고 새로 생기지 않습니다.
   - 기본 구현은 모두 지금 동작과 같고 상수로 접힙니다(`root_bonus`는 0, `after_iteration`은 다음 깊이). 그래서 알파베타에는 노드마다 도는 분기가 늘지 않고, 마일스톤 2 계획의 "초당 노드 수 2% 걱정"은 없어집니다. 초당 노드 수는 그래도 도구로 잽니다(12.4절의 `speed` 구역).
   - 가문의 정책 타입은 자기 상태를 가집니다: `HumanTree`(K, 강제 수 한도, 팩 설정), `KnowledgeTree`(무거운 항목 설정, 평가 캐시에 대한 `&mut`, 정렬 설정), `PlannerTree`(계획, 목표, 루트 가산점 목록). 정책의 트리 함수는 각 가문 모듈의 `impl Searcher<'_, HumanTree>` 같은 블록에 둡니다.
   - `search::search(input, tables, monitor)`는 지금처럼 `AlphaBetaTree`로 돌고, 다른 정책은 `search_with(input, tables, monitor, tree)`로 돕니다. `Searcher::new`의 서명과 동작은 바뀌지 않으므로 기존 테스트와 `examples/abmatch.rs`는 고치지 않습니다.
2. **필드와 부품 공개.** 다른 가문의 트리 함수가 쓰는 필드와 메서드를 `pub(crate)`로 엽니다: `pos`, `tt`, `history`, `killers`, `params`, `noise`, `stack`, `node_limit`, `may_enter_node`, `count_node`, `stopped`, `draw_value`, `quiescence`, `negamax`, `update_pv`, `reward_quiet_cutoff`, `has_non_pawn_material`. 동작은 바꾸지 않습니다. `quiescence`와 `negamax`가 부르는 정적 평가만 `T::static_eval(self)`로 바뀝니다(알파베타에서는 지금 함수 그대로).
3. **`go searchmoves`.** `SearchInput`에 `searchmoves: Option<Vec<Move>>`를 더하고 `init_root_moves` 끝에서 루트 수를 그 수들로 거릅니다(3.12절). `None`이면 지금과 같습니다. 이것이 알파베타 출력을 일부러 바꾸는 유일한 변경입니다.
4. **끼워 쓰는 탐색기.** MCTS를 위해 루트 수 없이 만드는 `Searcher::<AlphaBetaTree>::embedded(input, tables, monitor)`와 다음 메서드를 둡니다: `enter(m) -> bool`(한도 확인, 수 두기, 노드 세기), `leave()`, `qsearch_here(ply, alpha, beta)`, `negamax_here(depth, ply, alpha, beta)`, `set_node_limit(n)`, `nodes()`, `qnodes()`, `stopped()`, `pos()`. 노드 세기와 1,024노드마다의 확인은 모두 `count_node` 한 곳에서 합니다. 새 생성자와 메서드일 뿐 `new`와 `run`은 바뀌지 않습니다.
5. **평가 덧붙임.** 무거운 평가(6.2절)와 계획 항목(8.4절)은 `EvalParams`에 필드를 더하지 않고, 덧붙일 항목을 타입으로 받는 함수로 넣습니다.

   ```rust
   pub trait EvalExtra {
       /// 기존 항목을 Tally에 더한 바로 뒤 (지식형의 무거운 항목)
       fn add_terms(&self, pos: &Position, terms: &Terms, tally: &mut Tally) {}
       /// 종반 규칙 뒤, 자르기 전의 백 기준 값 (계획형의 계획 항목)
       fn adjust(&self, pos: &Position, white: i32) -> i32 { white }
   }
   pub struct NoExtra;                       // 둘 다 기본 구현
   pub fn evaluate_with<X: EvalExtra>(pos: &Position, p: &EvalParams, x: &X) -> i32;
   pub fn evaluate(pos: &Position, p: &EvalParams) -> i32 { evaluate_with(pos, p, &NoExtra) }
   ```

   `evaluate_with`는 지금 `evaluate`의 본문이고, 기존 항목을 `Tally`에 더한 바로 뒤의 `x.add_terms(...)`와 자르기 직전의 `x.adjust(...)` 두 줄만 늡니다. `NoExtra`에서는 두 줄이 없어지므로(빈 함수와 항등 함수가 인라인됨) 알파베타의 평가는 지금 코드와 같습니다. 덧붙임 항목은 `terms::compute`가 만든 `Terms`를 읽기만 하고, 더 필요한 맵은 `heavy.rs`와 `plan.rs`가 스스로 계산합니다. **`terms::compute`, `EvalParams`, `Tally`의 필드는 바꾸지 않습니다.** `eval trace`도 같은 방식(`trace_with`)입니다.
6. **알파베타가 쓰지 않는 새 부품.** `Position::gives_check`(3.12절), `common::scale`, `common::track`은 새 가문만 씁니다. 알파베타와 공통 코드(`style_features`, 정렬, 루트 판단)는 이 단계에서 `gives_check`로 바꾸지 않습니다. 바꾸면 빨라질 수는 있어도 동일성 관문의 대상이 늘기 때문입니다.

- 단형화로 탐색기 코드가 가문 수만큼 복제되어 실행 파일이 커집니다. LTO와 인라인 판단이 달라져 알파베타의 초당 노드 수가 조금 움직일 수는 있지만 출력은 바뀌지 않습니다. 속도 변화는 12.4절의 `speed` 구역이 잽니다.

### 3.12 엔진 몸체와 UCI에 더하는 것

- **`Position::gives_check(m) -> bool`.** 수를 두지 않고 체크 여부를 답합니다(직접 체크, 열린 체크, 캐슬링한 룩의 체크, 앙파상과 승급 포함). 인간형의 강제 수 판단, MCTS의 사전 확률, 계획형에 씁니다(알파베타는 쓰지 않습니다, 3.11절 6). 무작위 포지션 10만 수에서 `make_move` 뒤 `in_check`와 같은지 테스트합니다.
- **`go ... searchmoves m1 m2 ...`.** 지금은 "지원하지 않음" 메모를 내고 무시합니다. `Limits::searchmoves: Option<Vec<Move>>`를 더해 모든 가문의 루트(오프닝 지식 탐색과 심판 탐색 포함)를 그 수들로 제한합니다. 합법이 아닌 수는 빼고 `info string go: searchmoves <수> is not legal; ignored`를 냅니다. 남는 수가 없으면 제한하지 않습니다. 가문 구별 검증의 "차선" 계산에 필요합니다(12.4절). `searchmoves`가 없는 명령의 출력은 바뀌지 않습니다.
- **`Family::static_eval(&self, pos, profile) -> i32`.** UCI `eval`이 부릅니다. 먼저 `e.referee`를 봅니다: 심판 프로필이면 가문과 상관없이 지금의 알파베타 전체 평가입니다(심판은 가문에 기대지 않습니다). 기본 구현은 지금의 평가이고, 지식형은 무거운 평가를 씁니다. `eval trace`는 지식형이면 무거운 항목을 묶음 줄에 합쳐 보이고, 항목마다 `trace heavy <이름> white <mg/eg> black <mg/eg>` 줄을 더합니다. 계획형의 `eval`은 계획 항목 없이 평가합니다(계획은 판의 상태입니다).
- **MCTS의 `go depth d`.** 플레이아웃 `1u64 << min(d + 3, 24)`번으로 읽습니다(7.11절). `d`가 100이어도 넘치지 않게 이 식 그대로 씁니다.

### 3.13 알파베타 동일성 관문

공통 부품을 떼어 내는 변경과 그 뒤 모든 단계의 변경은 알파베타의 동작을 바꾸지 않아야 합니다. 2~5단계도 알파베타가 지나는 코드(`Searcher`, `evaluate`, 드라이버, UCI)를 건드리므로, 관문은 1단계에서 한 번이 아니라 단계마다 돌립니다.

1. **기준 실행 파일.** 기준은 고정 커밋이 아니라 **병합 기준점**입니다: `BASE=$(git merge-base HEAD <본 트리의 브랜치>)`. 본 트리의 브랜치는 `/home/user/chess`에 체크아웃된 브랜치이고(지금은 `claude/intelligent-bohr-59zmb4`, 오늘의 병합 기준점은 `7a6027b`), 마일스톤 2의 민감도·재능 작업이 알파베타를 고친 뒤 이 브랜치를 그 위로 옮기면(rebase) 기준점이 바뀝니다. 그러므로 옮길 때마다 기준 실행 파일을 다시 만듭니다. 브랜치나 워크트리를 만들지 않고 `git archive $BASE engine | tar -x -C <스크래치>/ref-$BASE`로 풀어, 그 안에서 `cargo build --release -j 2`로 만듭니다(그 디렉터리 자신의 `target`). 본 트리의 `engine/target`은 건드리지 않습니다. 도구는 출력 첫 줄에 `BASE`와 두 실행 파일의 SHA-256을 적습니다.
2. **줄 대조 도구.** `tools/m3_engine_checks.py --only identical --ref-engine <기준 실행 파일> [--quick]`이 같은 명령을 두 실행 파일에 보내고 모든 출력 줄을 비교합니다. 비교 전에 다음만 정규화합니다.
   - `info` 줄의 `time`, `nps` 값.
   - `id name cec-engine <판>` 줄의 판 번호(판을 올려도 차이가 아닙니다).
   - `info string profile error: unknown family '...' (available: ...)`의 괄호 안 목록(가문이 늘면 바뀝니다).
   - 대조에서 빼는 것: `searchmoves`가 들어간 명령(일부러 바꾼 동작), 새 가문 이름을 쓴 프로필.
3. **대조 묶음.** 빠른 묶음은 몇 분, 전체 묶음은 2코어로 한 시간 안쪽을 목표로 합니다.

   | 묶음 | 전체 | 빠른 |
   |---|---|---|
   | 무작위 알파베타 프로필의 자체 대국(능력치, 성향(무승부 회피 ≠ 0 포함), 각성 차수와 약점, 팩 세기, 후보 폭, `DrawScore` ≠ 0, 시드), 노드 시계, 한 판 60수까지 | 200개 × B 500·2,000·20,000 | 40개 × B 2,000 |
   | 낮은 노드 시계: 기본분이 작아 예산 흔들림이 걸리고 허용량이 0이 되는 판(남은 예산 0, 1, 29노드 포함) | 30판 | 6판 |
   | 한 프로세스에서 여러 판: 재시작 없이 3판을 잇달아(사이에 `ucinewgame`), 그리고 `ucinewgame` 없이 2판 | 20프로세스 | 4프로세스 |
   | 프로세스 도중의 `setoption`: 탐색 사이에 `Hash`, `BaseBudget`, `DrawScore`, `Seed`, `Profile`을 바꿈 | 20프로세스 | 4프로세스 |
   | `Hash=1`의 자체 대국 | 20판 | 4판 |
   | 심판 `go nodes`, 팩 0~3 | 300포지션 × 1,000·20,000·160,000노드 | 50포지션 × 1,000·20,000노드, 팩 0·3 |
   | 오프닝 지식 수(오프닝 지식 20, 성향과 후보 폭을 바꾼 프로필) | 오프닝 100개 | 오프닝 20개 |
   | 특수 명령: `go nodes 0`, `1`, `2`, `50`, `go depth 1~5`, 합법수 하나, 메이트·스테일메이트, 50수 규칙 직전(반수 계수 95~99), 3회 반복 직전(기보에 같은 포지션 두 번) | 전부 | 전부 |
   | `eval`, `eval trace` | 2,000포지션 | 200포지션 |

   벽시계에 기대는 명령(`go movetime`, `go infinite`와 `stop`)은 대조하지 않습니다.
4. **기존 테스트.** 엔진 테스트 전체, 특히 `normal_search_fingerprints`가 값을 바꾸지 않고 통과해야 합니다. 이 테스트는 `go depth 5` 세 포지션뿐이라 지나는 경로가 좁습니다(노드 시계, 허용량, 흔들림, 팩, 여러 판 이어 두기, 옵션 변경을 지나지 않습니다). 그래서 관문의 본체는 위 대조이고, 테스트는 매번 도는 최소한의 지킴이입니다.
5. **실행기 지문(전체 묶음에서만).** `tools/m2_repro.py`에는 실행 파일을 고르는 인자가 없으므로 환경 변수 `CEC_ENGINE`(`league/cec/config.py`)으로 기준 실행 파일을 가리킵니다. 측정 도구는 오프닝 모음을 검증한 실행 파일의 SHA와 지금 실행 파일의 SHA가 다르면 시작하지 않으므로(`league/cec/measure.py`의 오프닝 모음 확인) `--allow-stale-openings`를 줍니다. 대조 실행에서는 오프닝의 심판 점수가 쓰이지 않으므로 이 선택이 맞습니다.

   ```
   CEC_ENGINE=<기준 실행 파일> .venv/bin/python tools/m2_repro.py --games 20 --jobs 1 --base-budget 2000 \
       --allow-stale-openings --db <스크래치>/repro-ref.sqlite --report <스크래치>/repro-ref.md
   .venv/bin/python tools/m2_repro.py --games 20 --jobs 1 --base-budget 2000 \
       --allow-stale-openings --db <스크래치>/repro-new.sqlite --report <스크래치>/repro-new.md
   ```

   두 리포트의 결합 지문(`전체 지문(A)`)이 같아야 합니다. `m2_repro`는 같은 판을 네 가지로 두므로 `--games 20`이면 실행 파일마다 80판입니다.
6. **언제 돌리는가.** 1단계 끝에 전체 묶음. 2~6단계 끝마다, 그리고 오케스트레이터가 커밋하기 직전마다 빠른 묶음. 6단계 끝(마일스톤 3의 마지막 커밋 전)과 병합 기준점이 바뀐 뒤 첫 확인은 전체 묶음입니다(13절).

한 줄이라도 다르면 원인을 찾아 고친 뒤 다시 돌립니다. 관문을 통과하지 못한 단계는 커밋하지 않습니다.

### 3.14 공용 부품: 1단계에서 옮긴 곳 (구현 기록)

1단계에서 실제로 옮기고 만든 곳입니다. 3.1~3.12절의 설계와 다르게 한 점은 아래 "설계와 다른 점"에 모았습니다.

| 부품 | 옮긴 곳 | 옛 경로 |
|---|---|---|
| `PlayerSetup`, `table_entries`, `referee_table_entries`, `history_slots`, `deficit`, `contempt_shift`, 잡음·표 크기 상수 | `common/setup.rs` | `alphabeta/params.rs`가 다시 내보냄. `SearchParams::for_player`, `for_referee`는 `PlayerSetup`에 시야 한도, 킬러 수, 팩 기능표를 붙이는 `SearchParams::from_setup`으로 만듦 |
| `GameState`(기본분, 직전 점수), `Pressure`, `BUDGET_PRESSURE_DIVISOR` | `common/game.rs` | `AlphaBeta`의 두 필드. `AlphaBeta`는 이제 `AlphaBetaCore`(표)와 `GameState`를 따로 가짐 |
| `move_allowance`, `Budget` | `common/budget.rs` | `alphabeta/time.rs`를 옮김. `alphabeta::time`은 `common::budget`의 다른 이름 |
| `Noise` | `common/noise.rs` | `alphabeta::noise`로 다시 내보냄 |
| `TransTable` | `common/tt.rs` | `alphabeta::tt`로 다시 내보냄 |
| `StyleCandidate`, `StyleOff`, `StyleOutcome`, `StylePass`, 지우기 규칙(`strike_out`), `choose`, `preferred`, `STYLE_MAX_ABS_SCORE_CP`, `STYLE_PASS_BUDGET_DIVISOR` | `common/style.rs` | `alphabeta/style.rs`와 `search.rs` 일부. `alphabeta::style`, `alphabeta::search`가 다시 내보냄. 후보 탐색(`style_pass`)은 `Searcher`에 남음 |
| `book_moves`, `BOOK_*`, 오프닝 지식 수 판단(`is_book_move`), 오프닝 지식·심판 탐색(`search`) | `common/book.rs` | `alphabeta/params.rs`와 `AlphaBeta::search`의 앞 갈래 |
| `info string` 키 목록, 줄 순서, 검사 함수 `check` | `common/report.rs` | 새로 만듦 |
| `StopReason`, `CoreOutcome`, `FamilyCore`, `MoveContext`, `Finish`, `Override`, `play_move`, `new_game` | `common/driver.rs` | `AlphaBeta::search`의 뼈대. `StopReason`은 `alphabeta::search`가 다시 내보냄 |
| `GameTrack` | `common/track.rs` | 새로 만듦(알파베타는 쓰지 않음) |
| `CPQ`, `cp_to_q`, `q_to_cp`, `isqrt`, `sqrt_fp`, `Q_*` | `common/scale.rs` | 새로 만듦. 표는 `tools/gen_mcts_tables.py`가 넣고 `--check`로 확인(4단계 몫을 앞당김) |
| `TreePolicy`, `IterNext`, `AlphaBetaTree`, `Searcher<'a, T = AlphaBetaTree>`, `search_with`, `Searcher::embedded`와 `enter`·`leave`·`qsearch_here`·`negamax_here`·`set_node_limit`·`pos`·`tree`·`tree_mut` | `alphabeta/search.rs` | `Searcher::node`의 `pack_on` 분기는 `AlphaBetaTree::node`로, 옛 `static_eval` 본문은 `noisy_eval`로 옮김 |
| `EvalExtra`, `NoExtra`, `evaluate_with`, `trace_with`, 공개한 `Terms` | `eval/mod.rs`, `eval/terms.rs` | `evaluate`와 `eval_trace`는 `NoExtra`로 부름 |
| `Position::gives_check`, `Position::start_key` | `position.rs` | 새로 만듦(알파베타와 공통 코드는 쓰지 않음) |
| `Limits::searchmoves`, `GoParams::searchmoves`, `Family::static_eval`, `Family::supports_searchmoves` | `limits.rs`, `uci.rs`, `family/mod.rs` | UCI `eval`은 가문의 `static_eval`을 부름 |

**설계와 다른 점.**

- `terms::compute`는 `compute_with`가 되었습니다. `Terms`는 `compute` 안에서만 살아 있어서, 덧붙임 항목이 그 맵을 읽으려면 계산 끝에서 갈고리를 불러야 합니다. 기존 항목을 모두 더한 뒤 닫힘 하나를 부르는 줄만 늘었고, `NoExtra`에서는 빈 닫힘이 인라인됩니다. `Terms`는 `pub struct`이고 필드는 `pub(crate)`입니다. `EvalParams`, `Tally`, 항목 계산은 바꾸지 않았습니다.
- `StopReason`과 `CoreOutcome`(가문이 드라이버에 넘기는 결과)은 설계에 자리가 없어서 `common::driver`에 두었습니다. 알파베타의 `Outcome`은 루트 수 목록을 더 갖고 있고 `into_core()`로 바꿉니다. `choose`는 `CoreOutcome`을 받습니다.
- `book_moves`와 `BOOK_MOVES_MAX`, `BOOK_BUDGET_FACTOR`는 `setup`이 아니라 `book`에 두었고, 멘탈의 `BUDGET_PRESSURE_DIVISOR`는 `game`에 두었습니다.
- `GameTrack`의 시작 포지션 해시는 `Option<u64>`입니다(기록이 없으면 "잇지 않음"). 이를 위해 `Position::start_key()`를 더했습니다.
- `TreePolicy`는 `pub(crate)`가 아니라 `pub`입니다. `Searcher`가 크레이트 밖에서 보이는 `pub` 타입이라 `pub(crate)` 경계는 `private_bounds` 경고를 냅니다. 갈고리 기본 구현의 모양은 3.11절 그대로입니다. `root_bonus`는 루트 잡음과 같은 자리(창을 옮기는 값)에 더합니다.
- `Family::static_eval`의 기본 구현은 프로필의 평가 설정으로 하는 전체 평가이고, 심판 프로필이면 그 설정이 곧 심판 평가입니다. `baseline`은 마일스톤 1의 단순 평가를 그대로 씁니다(설계의 "심판이면 가문과 상관없이 전체 평가"를 `baseline`에 적용하면 `baseline`의 `eval` 출력이 바뀌므로, 그 규칙은 리그 가문에만 겁니다).
- `searchmoves`를 따르지 않는 가문을 위해 `Family::supports_searchmoves`를 더했습니다. `baseline`은 `false`이고 예전 메모(`'searchmoves' is not supported`)를 그대로 냅니다. 합법수가 하나일 때의 예산 규칙과 노드 한도는 실제 합법수로 정합니다.

**동일성 확인.** 3.13절의 관문 도구(`tools/m3_engine_checks.py`)는 6단계 몫이므로, 1단계는 임시 지문 도구로 대조했습니다. 바꾸기 전 워크트리 빌드(`7a6027b`, SHA-256 `53da1f63…`)와 바꾼 뒤 빌드에 같은 명령을 보내 `time`, `nps`만 지우고 모든 줄을 비교했습니다. 49개 세션, 33,888줄, 탐색 3,765번이고 다른 줄은 0개입니다. 세션은 무작위 프로필 12개(능력치, 성향, 각성 차수와 약점, 팩 0~3, 후보 폭, 평가 배율, 심판 둘, `baseline` 하나) × 포지션 41개(무작위 대국 위치, 종반, 메이트·스테일메이트, 합법수 하나, 50수 규칙 직전, 3회 반복 직전)의 `go nodes 0·1·2·50·700·3000`, `go depth 1~4`, `eval`, `eval trace`; 같은 프로필의 노드 시계 `go`(남은 예산 0, 1, 29노드 포함); 탐색 사이의 `setoption`(`Hash`, `BaseBudget`, `DrawScore`, `Seed`, `Profile`); 노드 시계 자체 대국 16판 묶음(한 프로세스에 3판, `ucinewgame` 없이 잇기, `Hash=1`)입니다. `searchmoves`가 든 명령은 대조에서 뺐습니다(일부러 바꾼 동작).

## 4. 모든 가문이 지키는 규칙

### 4.1 노드

노드 하나는 탐색이 들어간 포지션 하나입니다. 모든 가문에서 `make_move`와 `make_null_move` 하나가 노드 하나입니다. 들어가기 전에 한도를 확인하므로 한 노드도 넘지 않습니다.

| 가문 | 세는 것 | 세지 않는 것 |
|---|---|---|
| 알파베타 | 주 탐색, 정지 탐색, 널무브, 후보 탐색, 팩 | |
| 인간형 | 알파베타와 같음. 팩의 검산과 다시 보기도 셈 | 싼 점수 계산(수를 두지 않음) |
| 지식형 | 알파베타와 같음. 수 정렬을 위해 자식 포지션에 들어가 평가한 것도 셈(`evalnodes`) | 평가 캐시 조회 |
| MCTS | 트리를 따라 내려가며 둔 수(`walknodes`, 플레이아웃마다 잎에 다시 들어가는 수 하나 이상), 잎의 정지 탐색, 팩의 검증 탐색과 루트 미리 검증(`verifynodes`, 7.10절). 세는 법은 (A)로 정했습니다(2026-11-30 사용자 결정 3, 명세 L113): 직전 플레이아웃과 공통인 경로는 다시 두지 않으므로 세지 않고, 갈라지는 곳에서 잎까지 둔 수는 모두 셉니다 | 되돌리기(`unmake`), 수 생성, 사전 확률 계산, 잎 캐시 조회 |
| 계획형 | 알파베타와 같음. 팩의 계획 없는 탐색도 셈 | 계획 적합도와 수의 계획 적합 판단(비트보드로 계산) |

- 탐색이 아닌 판단을 위해 포지션 복사본에 수를 두는 일(지금의 `style_features`)은 루트에서만 하고 노드로 세지 않습니다. 트리 안의 판단(인간형의 싼 점수, 계획형의 적합 판단, MCTS의 사전 확률)은 수를 두지 않고 비트보드로 계산합니다.
- 노드 하나의 시간 무게는 가문마다 다릅니다(지식형은 무거운 평가, MCTS는 트리 관리). 강도 차이는 가문 환율이 맞추고, 시간은 속도 조건(12.7절)으로 따로 봅니다.

### 4.2 재현성

표기: 이 문서에서 "자기 쪽 N번째 줄"은 그 색의 뒷줄을 1로 센 줄 번호(`rel_rank + 1`)이고, "자기 쪽 좌표"는 그 색에서 본 칸 번호(`rel_sq`)입니다. 식의 "줄"도 이 번호입니다.

- 수를 고르는 계산과 내보내는 값에는 정수만 씁니다. 표(센티폰↔Q, ln, 사전 확률 가중치)는 소스에 숫자로 적고, 만든 스크립트는 `tools/`에 둡니다.
- `HashMap`, `HashSet`을 순회하지 않습니다. 트리와 표는 `Vec`이고 위치는 정수 번호입니다.
- 정렬은 항상 전체 순서를 주는 열쇠로 합니다(점수, 그다음 생성 순서). 같은 점수는 생성 순서가 앞인 쪽이 이깁니다. 정수 나눗셈은 Rust의 `/`(0 쪽으로 버림)입니다.
- 멈춤은 노드 수로만 정합니다. 확인(`should_stop`)은 처음 한 번과 1,024노드마다입니다. 그래서 어떤 반복(플레이아웃, 검산, 정렬)도 노드를 하나도 쓰지 않고 돌 수 없어야 합니다(MCTS는 7.4절의 다시 들어가기 규칙).
- 릴리스 빌드에서도 정수 넘침 검사가 켜져 있습니다(`engine/Cargo.toml`의 `overflow-checks = true`). 넘침은 패닉이고 `internal error`로 드러납니다. 그래서 자리 이동은 `1u64 << min(k, 63)`처럼 범위를 먼저 묶고, 수 번호와 노드 수의 차는 `saturating_sub`로 계산합니다.
- 판 사이 상태는 가문마다 정해진 것만 갖고, `ucinewgame`과 옵션·프로필 변경 때 모두 지웁니다(가문별 표는 10절). 앞선 수에 기대는 새 가문의 상태(계획형의 계획 상태, MCTS의 이어 쓰는 트리)는 새 포지션이 직전에 탐색한 포지션을 잇지 않으면(`common::track`, 8.7절) `ucinewgame`과 같이 지웁니다.
- 판 사이에 남는 캐시의 값이 선수의 색에 기대면(공격성 가중치, 잡음) 열쇠에 둘 차례 쪽 색(= 선수의 색)을 넣습니다(6.2절, 7.6절).

## 5. 인간형 (`human`)

### 5.1 개요

섀넌의 B형 탐색입니다. 포지션마다 수를 두지 않고 매기는 싼 점수로 조용한 수 몇 개만 골라 읽고, 나머지 조용한 수는 아예 보지 않습니다. 잡는 수와 퀸 승급은 항상, 조용한 체크는 포지션마다 앞 3개까지 항상 읽습니다. 넓이가 좁아 같은 노드로 더 깊이 읽고, 고르지 않은 조용한 수(조용한 방어 수, 조용한 결정타)를 놓치는 것이 사람 같은 실수가 됩니다.

### 5.2 싼 점수

수를 두지 않고 계산합니다. `us`는 둘 차례, 움직이는 기물 P가 f에서 t로 갑니다.

```
cheap(m) =
    pst_gain(P, f, t)                                    // EvalParams의 위치 점수 차, 단계로 섞음
  + history(us, m) / 64                                  // -256..256
  + (killer1 ? 150 : killer2 ? 100 : 0)
  + threat_gain(m)                                       // 0..150
  + escape_gain(m)                                       // 0 또는 value(P) / 2
  + min(0, see(pos, m))                                  // 옮긴 기물을 잃는 만큼
  + (캐슬링 ? 60 : 0) + (gives_check(m) ? 90 : 0) + (언더 승급 ? -500 : 0)

pst_gain   = (d.mg * phase + d.eg * (24 - phase)) / 24,  d = pst[P][rel(t)] - pst[P][rel(f)]
phase      = 나이트·비숍 1, 룩 2, 퀸 4의 합 (최대 24)
threat_gain= t에서 새로 공격하는 상대 기물 가운데, 지켜지지 않았거나 P보다 값이 큰 것의
             최댓값 v에 대해 min(150, (v - value(P) / 2) / 4)  (없으면 0)
escape_gain= f의 P가 더 싼 기물에게 공격받거나 지켜지지 않은 채 공격받고, t에서는
             see(pos, m) >= 0이면 value(P) / 2
value      = SEE_VALUE (폰 100, 나이트 320, 비숍 330, 룩 500, 퀸 900)
```

잡는 수와 승급의 정렬 점수는 따로 둡니다: `forced_order(m) = see(pos, m) + VICTIM[잡힌 기물] / 8 + (퀸 승급 ? 800 : 0) + (gives_check ? 90 : 0)`.

**맨 킹 항목(2026-11-30, 사용자 결정 8).** 엔드게임 규칙 4(맨 킹 몰기)를 아는 선수(엔드게임 지식 5 이상)는, 한쪽에 킹만 남고 규칙 4(또는 그 선수가 아는 규칙 16, 비숍과 나이트)가 적용되는 포지션에서 `quiet_pool`의 수마다 싼 점수에 아래 값을 더합니다. 평가가 그 규칙으로 주는 가산점(`endgame::bare_king_bonus`, 킹 거리·가장자리·남은 칸·갇힌 칸)이 그 수로 얼마나 바뀌는지를 두는 쪽에서 본 값입니다. 그 전에는 규칙을 아는데도 킹을 붙이는 조용한 수가 후보에서 걸러져, 시야가 낮은 선수가 룩 대 킹을 50수 규칙으로 비기곤 했습니다. 후보 수는 그대로라 명세를 바꾸지 않습니다.

```
bare_king_gain(m) = (공격하는 쪽이 둘 때) bonus(m 뒤) - bonus(지금)
                    (맨 킹 쪽이 둘 때)   bonus(지금) - bonus(m 뒤)
                    m 뒤 맨 킹이 스테일메이트(둘 차례, 갈 칸 없음, 체크 아님)이면 CHEAP_STALEMATE(-1000)
                    m 뒤 규칙이 더 적용되지 않으면 0
```

- 규칙을 모르는 선수(엔드게임 4 이하, 재능의 종반 약점)는 이 항목이 없습니다.
- `bonus(m 뒤)`는 수를 두지 않고 지금 포지션의 비트보드에서 m 뒤의 기물 자리(잡은 기물, 승급, 캐슬링의 룩 포함)를 계산해 구합니다(`endgame::bare_king_bonus_after`). 그래서 다른 싼 점수 항목처럼 노드를 쓰지 않습니다. 처음 구현은 수를 두고 되돌려 계산하면서 노드로 세지 않았습니다(2026-11-30 검토에서 고침. 값은 같아서 둔 수는 바뀌지 않습니다. 단위 테스트가 모든 합법수에서 수를 둔 결과와 같은지 봅니다).
- 잰 값(룩 대 킹 30포지션, 퀸 대 킹 30포지션, 상대는 표준 알파베타, 판정 없이 끝까지)은 `reports/m3-human.md` 11절에 있습니다.

### 5.3 후보 고르기

체크 상태가 아닌 포지션에서:

```
K(vision)      = 2 + (6 * (vision - 1) + 9) / 19        // 1~2: 2, 3~5: 3, 6~8: 4, 9~12: 5, 13~15: 6, 16~18: 7, 19~20: 8
forced_tac     = 잡는 수(앙파상 포함) ∪ 퀸 승급
checks         = forced_tac이 아니고 gives_check인 수를 forced_order 내림차순으로 줄 세운 것
forced         = forced_tac ∪ (checks의 앞 HUM_MAX_CHECKS(3)개)
quiet_pool     = forced가 아닌 수 (뒤로 밀린 체크 포함. cheap의 체크 가산 +90을 그대로 받음)
candidates     = forced ∪ {전치표 수} ∪ (quiet_pool 가운데 cheap 상위 K개)
루트           = forced ∪ {전치표 수} ∪ (quiet_pool 가운데 cheap 상위 K + HUM_ROOT_EXTRA(2)개)
```

- 같은 `cheap`(그리고 같은 `forced_order`)은 생성 순서가 앞인 수가 이깁니다.
- 체크 상태인 포지션은 모든 응수를 읽습니다(고르지 않습니다).
- 명세의 "후보수 2~8개"는 싼 점수로 고르는 수의 개수(K)로 읽었습니다. 잡는 수와 체크는 그 수와 상관없이 더합니다(15절 제안 3). 다만 조용한 체크는 포지션마다 앞 3개까지만 무조건 넣습니다. 퀸과 룩이 남은 종반처럼 체크가 많은 포지션에서, 체크 연장(깊이가 줄지 않음)과 겹쳐 트리가 깊이 비용 없이 불어나는 것을 막기 위해서입니다. 알파베타는 시야의 조용한 수 한도가 같은 일을 합니다.
- 루트 후보는 그 수의 탐색 내내 바뀌지 않습니다. 예외는 아래 루트 메이트 막이와 팩 2단계의 다시 보기(5.8절)입니다. 루트에서 고르지 않은 수는 읽지 않으며, 성향 선택의 후보도 루트 후보 안에서만 나옵니다.
- **메이트 막이(트리 안).** 체크 상태가 아닌데 후보가 모두 메이트를 당하면(최선 ≤ −`MATE_BOUND`), 남은 수를 `cheap` 순서로 메이트가 아닌 수가 나올 때까지 더 읽습니다. 보지 않은 수 때문에 없는 메이트를 보고하지 않기 위해서입니다(알파베타의 시야 한도에도 같은 막이가 있습니다).
- **메이트 막이(루트).** 반복 하나가 끝났을 때 최선 점수가 −`MATE_BOUND` 이하이고 루트 후보에 들지 않은 합법수가 남아 있으면, 남은 수를 모두 `cheap` 순서로 루트 수 끝에 붙이고 같은 깊이를 다시 읽습니다(`after_iteration`이 `RepeatDepth`를 돌려줌, 3.11절). 한 탐색에서 한 번만 합니다. 이 반복의 점수가 메이트이므로 성향 선택은 어차피 꺼집니다(`reason=mate`).

### 5.4 탐색 (`human_negamax`)

`negamax`와 같은 뼈대입니다: 무승부 인식(반복, 50수, 기물 부족), 체크 연장, 깊이 0 이하에서 정지 탐색(`quiescence` 그대로), 메이트 거리 가지치기, 전치표 확인과 자르기, 널무브(같은 조건). 다른 것은 수 목록과 순서입니다.

1. 전치표 수
2. `see >= 0`인 강제 수, `forced_order` 내림차순
3. 조용한 후보, `cheap` 내림차순(킬러는 `cheap`의 가산점으로 앞에 섭니다)
4. `see < 0`인 강제 수, `see` 내림차순. 깊이 3 이상이면 1수 줄여 읽고(`HUM_BAD_FORCED_REDUCTION = 1`), 알파를 넘으면 원래 깊이로 다시 읽습니다

- 늦은 수 줄이기: 깊이 3 이상에서, 앞에서 세 번째보다 뒤의 조용한 후보를 1수 줄여 읽고 알파를 넘으면 다시 읽습니다.
- 차단 수가 조용한 수이면 킬러와 히스토리를 알파베타와 같이 갱신합니다.
- 루트는 알파베타 루트(반복 심화, 애스피레이션 창, 루트 잡음, 후보 탐색)입니다. `HumanTree::init_root`가 정적 순서의 루트 수를 루트 후보로 줄이고(순서는 유지), `after_iteration`이 루트 메이트 막이와 팩 2의 다시 보기를 합니다.
- 체크 연장은 알파베타와 같습니다(따로 묶지 않습니다). 트리가 불어나는 것은 위의 `HUM_MAX_CHECKS`가 막습니다.
- 시야 20의 K는 8입니다. 알파베타처럼 "전부"가 아닙니다.

### 5.5 노드

알파베타와 같습니다. 싼 점수와 후보 고르기에는 노드가 들지 않습니다. `info string hsel=<선택한 포지션의 평균 후보 수 × 10> hroot=<루트 후보 수>/<합법수 수>`를 냅니다.

### 5.6 능력치

| 능력치 | 인간형에서 바뀌는 것 |
|---|---|
| 계산력 | 예산 배율(실행기) |
| 시야 | 조용한 후보 수 K(2~8)와 루트의 K + 2. 킬러 수는 알파베타와 같이 시야 10 미만 1개, 이상 2개 |
| 집중력 | 평가값 잡음, 루트 잡음(3.6절) |
| 멘탈 | 흔들릴 때 더하는 잡음(3.4절) |
| 오프닝 지식 | 오프닝 지식 수(3.8절) |
| 엔드게임 지식 | `EvalParams`: 종반 규칙 수와 종반 평가를 쓰는 비율 |
| 포지션 감각 | `EvalParams`: 지식 단계(`ladder_step`). 싼 점수의 위치 점수 정밀도도 따라 바뀝니다 |
| 기억력 | 전치표와 히스토리 크기(알파베타와 같은 눈금) |
| 성실도 | 쓰지 않음(2단계) |

### 5.7 성향

- 평가 가중치: 알파베타와 같은 `EvalParams`(선수의 색으로 고정, 공격성은 자기와 상대를 반대로).
- 루트 성향 선택: 루트 후보 안에서 알파베타와 같은 후보 탐색과 고르기.
- 싼 점수에는 성향을 넣지 않습니다(명세의 두 겹을 지킵니다). 성향 검증 통계가 벌어지지 않으면 넣는 안을 15절 질문 5로 남깁니다.

### 5.8 가문 팩

명세: "고른 수를 상대의 모든 응수에 대해 검산하고, 버린 후보도 얕게 다시 본다." 높은 단계는 낮은 단계를 포함합니다.

| 단계 | 더해지는 것 | 세기 |
|---|---|---|
| 1 | **검산(마무리 갈고리, 3.10절).** 주 탐색(`play`)의 노드 상한을 허용량의 `1000 − HUM_CHECK_SHARE` 천분율로 줄이고, 후보 탐색 구간은 허용량 전체의 1/4로 둡니다. 성향 선택이 끝나면 `finish`가 **남은 노드를 모두** 검산에 씁니다(아래 절차) | 검산 몫(최소) 125‰, 깊이 차 2, 최대 2수 |
| 2 | **버린 후보 다시 보기.** 후보 탐색과 같은 구간(허용량의 앞쪽 1/4)에서 반복이 끝날 때마다, 고르지 않은 루트 수 가운데 `cheap` 상위 `HUM_RELOOK_ROOT`개를 깊이 2, 창 (최선 − 31, 최선 − 30)으로 읽어 넘는 수를 루트 후보 끝에 더합니다. 깊이 5 이상인 포지션에서 후보가 모두 알파 아래면, 버린 조용한 수 `HUM_RELOOK_INNER`개를 깊이 − 3으로 널 창 탐색하고, 알파를 넘으면 원래 깊이로 읽습니다 | 검산 몫 167‰, 루트 6수, 안쪽 2수 |
| 3 | 검산 깊이 차 1, 검산 최대 4수, 루트 다시 보기 전부, 안쪽 4수, 깊이 4 이상에서 K + 2 | 검산 몫 200‰ |

**검산 절차.** 입력은 성향 선택이 고른 수 c와 그 점수 s(c), 주 탐색의 루트 수 점수(마지막으로 마친 반복의 값. 최선이 아닌 수는 상한), 주 탐색이 마친 깊이 D입니다.

```
d0     = max(1, D - HUM_CHECK_DEPTH_OFFSET)            (D = 0이어도 1)
차례   = c, 그다음 c가 아닌 루트 수를 마지막 반복 점수 내림차순(같으면 루트 순서)
지금 수 x = c, 깊이 d = d0, 내린 수 = []
반복:
    x를 두고 상대의 모든 응수를 골라내지 않고 깊이 d로 읽음 (창 전체, 그 아래는 human_negamax)
    노드 한도에 닿아 끝나지 못하면 멈춤 (끝나지 못한 깊이는 버림)
    검산 점수 v < s(x) - HUM_CHECK_MARGIN_CP(50)이면:
        x를 내림. 내린 수가 HUM_CHECK_MAX_MOVES개면 멈춤
        x = 차례의 다음 수, d = d0
    아니면: x는 깊이 d에서 통과. d += 1 (같은 수를 한 수 더 깊게 다시 검산)
    d가 상한을 넘으면 멈춤 (노드 한도가 없는 탐색(go depth 등)은 D, 노드 한도가 있으면 MAX_PLY - 2)
둘 수:
    c가 내려가지 않았으면 c (수를 바꾸지 않음)
    아니면 차례에서 처음으로 통과한 수 (그 수의 가장 깊은 통과 검산 점수와 수순)
    통과한 수가 없으면 검산을 마친 수 가운데 검산 점수가 가장 높은 수 (같으면 차례가 앞인 수)
```

- 노드 한도가 있는 탐색에서는 한도에 닿을 때까지 검산을 깊게 하므로 허용량을 다 씁니다(3.5절). `go depth`처럼 한도가 없으면 수마다 깊이 `d0`부터 `D`까지만 읽고 끝납니다.
- 수를 바꾸면 `Override { mv, score: 검산 점수, pv: 검산 수순 }`을 돌려줍니다. 마지막 `info` 줄과 `last_score`가 이 값을 씁니다. `style` 줄은 그대로입니다.
- `info string hcheck=ok|demoted hchecknodes=<n> hfrom=<내린 첫 수 또는 -> hcheckdepth=<둔 수의 가장 깊은 통과 깊이, 없으면 0>`.
- 오프닝 지식 수, 심판 탐색, 합법수 하나인 포지션에는 검산을 하지 않습니다. 셋 다 탐색 전에 알 수 있으므로, 그때는 주 탐색의 상한을 줄이지 않습니다. 메이트가 보인 수도 검산합니다(점수 비교는 메이트 점수 그대로). 탐색 뒤에야 알 수 있는 조건으로 검산을 건너뛰면 줄여 둔 몫이 남기 때문입니다.
- 알파베타 팩의 가지치기는 쓰지 않습니다(`PackFeatures::NONE`). 인간형 팩은 인간형의 약점(놓친 수)만 고칩니다.

### 5.9 재능

알파베타와 같습니다. 각성(`stage` ≥ 1)이면 능력치가 모두 20이고 잡음과 멘탈 하락이 없습니다(약점 제외). 유리 멘탈은 멘탈 6과 기준 −60센티폰, 종반 약점은 엔드게임 지식 3, 예산 폭식은 예산 습관 −200입니다. 후보 폭은 차수에 따라 20·25·30·35센티폰, 팩 세기는 `talent.pack_level`입니다.

### 5.10 테스트

- `K(vision)`이 1·10·20에서 2·5·8이고 단조인지.
- 후보에 잡는 수, 퀸 승급, 전치표 수가 항상 들어가고, 조용한 체크(열린 체크 포함)는 `forced_order` 앞 3개가 항상 들어가며 나머지는 `cheap` 순위로 겨루는지. 체크 상태에서는 모든 응수인지.
- 싼 점수가 결정적이고 수를 두지 않는지(노드 0). 같은 점수에서 생성 순서가 앞인 수가 앞서는지.
- **사람 같은 실수:** 유일한 좋은 수가 싼 점수가 낮은 조용한 수인 포지션 5개(손으로 만든 것)에서, 표준 인간형이 그 수를 두지 않고 같은 노드의 표준 알파베타는 두는지. 시야 20에서는 5개 중 몇 개를 찾는지 기록합니다.
- 메이트 막이(트리 안): 후보가 모두 메이트를 당하는 포지션에서 없는 메이트를 보고하지 않는지. 메이트 막이(루트): 루트 후보가 모두 메이트를 당하고 고르지 않은 조용한 수 하나만 버티는 포지션 3개에서, 그 수를 두고 메이트를 보고하지 않는지.
- 체크가 많은 종반(퀸·룩 대 킹·룩 등 5포지션)에서 같은 노드의 마친 깊이가 3 이상이고, 조용한 체크 한도를 없앤 빌드(테스트 전용 상수)보다 깊은지.
- 같은 노드에서 평균 깊이가 표준 알파베타보다 깊은지(중반 포지션 10개 합).
- 팩 1: 고른 수가 조용한 응수 하나에 지는 포지션에서 `hcheck=demoted`가 나오고 다른 수를 두는지. 그때 마지막 `info` 줄의 `score`와 `pv`가 검산의 것이고(`pv`의 첫 수 = `bestmove`), `style` 줄은 성향 선택 그대로이며, 다음 수의 흔들림 판단에 검산 점수가 쓰이는지(직전 점수를 −150 근처로 만든 포지션).
- 팩 1: `go nodes N`(N = 50, 2,000, 20,000)과 노드 시계에서 쓴 노드가 정확히 N(허용량)인지. 주 탐색이 깊이 1도 마치지 못하는 작은 N에서도 같은지. 후보 탐색이 허용량 전체의 1/4 안에서 도는지(`stylenodes`와 반복별 노드 기록).
- 팩 2: 고르지 않은 루트 수가 다시 보기로 후보에 들어오는지.
- 공통 묶음(11.1절).

### 5.11 구현 기록 (2단계)

2단계에서 만든 곳과 설계와 다르게 하거나 구체화한 점입니다. 구현과 점검 결과는 `reports/m3-human.md`에 있습니다.

| 부품 | 곳 |
|---|---|
| 싼 점수(`cheap`), `forced_order`, `quiet_candidates`(K), 후보 고르기(`select`, `Width`, `Selection`, `Tag`) | `engine/src/family/human/select.rs` |
| `HumanTree`(정책), `HumanConfig`, `RunState`, `human_negamax`, 루트 후보(`init_root`), 루트 메이트 막이와 팩 2 루트 다시 보기(`after_iteration`), 검산 한 걸음(`check_step`) | `engine/src/family/human/search.rs` |
| 검산 절차(`run_check`), 팩 단계 상수 | `engine/src/family/human/pack.rs` |
| `HumanCore`(`FamilyCore`: `play`, `finish`, `family_lines`), `Human`(`Family`), `human_params`, `main_search_cap` | `engine/src/family/human/mod.rs` |
| 단위 테스트, 통합 테스트 | `engine/src/family/human/tests.rs`, `engine/tests/human.rs` |

알파베타 탐색기(`alphabeta/search.rs`)에는 동작이 바뀌지 않는 공개만 더했습니다: `RootMove::new`, `root_child`(`pub(crate)`), `continue_count`(앞 단계의 노드 수에서 이어 세기), `soft_expired`, 널무브 상수 셋과 `MAX_QUIETS_TRACKED`(`pub(crate)`). 알파베타가 지나는 코드는 그대로입니다.

**설계와 다르게 하거나 구체화한 점.**

- **검산이 노드를 남기지 않게 함.** 5.8절의 절차는 "내린 수가 `HUM_CHECK_MAX_MOVES`개면 멈춤"인데, 그러면 남은 노드를 쓰지 않아 3.5절(마지막 단계가 남은 노드를 모두 씀)과 11.1절 2번이 깨집니다. 그래서 내린 수가 최대 개수에 닿거나 차례가 떨어지면, 그때까지 검산한 수 가운데 검산 점수가 가장 높은 수(같으면 차례가 앞인 수)로 **정하고**, 더 내리지 않고 그 수를 한 수씩 깊게 검산합니다. 둘 수는 정한 수이고 점수와 수순은 그 수의 마지막으로 끝난 검산입니다. `hcheckdepth`는 이때 정한 뒤 끝난 가장 깊은 검산 깊이입니다.
- **"통과한 수"의 뜻.** 어떤 깊이에서 통과했다가 더 깊은 검산에서 내려간 수는 통과한 수로 치지 않습니다. 절차가 차례대로 진행하므로, 끝났을 때 "통과한 수"는 그때 검산하던 수 하나뿐입니다.
- **검산의 깊이 d.** 루트 반복의 깊이와 같은 뜻입니다(그 수를 둔 뒤 상대 포지션을 d − 1로 읽음). d = 1이면 그 수를 둔 뒤 정지 탐색만 합니다. 상한은 노드 한도가 있으면 `min(go depth, MAX_PLY − 2)`, 없으면 D입니다.
- **검산 점수에는 루트 잡음이 들어갑니다.** 루트 수의 점수와 같은 눈금으로 견주기 위해서입니다(같은 포지션 해시이므로 같은 잡음).
- **검산의 노드 세기.** 검산 탐색기는 주 탐색의 노드 수에서 이어 셉니다(`continue_count`). 노드 한도는 허용량 전체이고, 1,024노드마다의 확인도 그 수 전체의 노드 수에서 일어납니다. 검산을 시작할 때 한 번 확인(`poll`)하므로 `stop`이 걸린 뒤에는 검산하지 않습니다. 벽시계 탐색은 두 번째 걸음부터 무른 마감(soft)을 봅니다.
- **루트 다시 보기(팩 2)는 같은 깊이를 다시 읽지 않습니다.** 넘는 수를 루트 수 끝에 더하고 다음 반복부터 읽습니다(`IterNext::Deeper`). 같은 깊이를 다시 읽는 것은 루트 메이트 막이뿐입니다. 다시 보기는 루트 점수가 메이트일 때는 하지 않습니다.
- **루트의 K + 2는 팩 3에서도 그대로입니다.** "깊이 4 이상에서 K + 2"는 트리 안 포지션에만 걸었습니다. 팩 3은 루트 다시 보기가 버린 루트 수를 모두 보므로 루트 폭은 그쪽이 맡습니다.
- **`go searchmoves`.** 적힌 수를 모두 루트 수로 읽고 루트 후보를 고르지 않습니다(교집합이 비면 읽을 수가 없어짐).
- **안쪽 다시 보기의 깊이.** "깊이 − 3"을 자식 깊이 `depth − 3`(보통 자식보다 2수 얕음)으로 읽었습니다. 널 창으로 읽고, 알파를 넘으면 `depth − 1`의 널 창, PV 노드면 전체 창으로 다시 읽습니다.
- **늦은 수 줄이기.** "앞에서 세 번째보다 뒤의 조용한 후보"는 그 포지션에서 읽은 조용한 수(전치표 수 포함)의 네 번째부터입니다. 알파베타처럼 체크 상태인 포지션과 체크를 거는 수는 줄이지 않습니다. 손해 보는 강제 수의 1수 줄이기는 체크를 거는 수에도 겁니다.
- **조용한 수의 판단.** 킬러와 히스토리 갱신, 늦은 수 줄이기의 "조용한 수"는 알파베타와 같이 잡지도 승급하지도 않는 수입니다. 조용한 언더 승급은 후보 고르기에서는 조용한 수 묶음에 들지만(−500), 정렬 통계는 갱신하지 않습니다.
- **`hsel`은 주 탐색만 셉니다.** 검산 탐색기의 포지션은 넣지 않습니다. `hroot`는 주 탐색이 끝났을 때의 루트 수(메이트 막이와 다시 보기로 더한 수 포함)입니다.
- **합법수가 하나인 포지션.** 검산하지 않고 `hcheck=ok hchecknodes=0 hfrom=- hcheckdepth=0`을 냅니다(팩 1단계 이상일 때).
- **시험용 손잡이.** `HumanConfig::max_checks`(5.10절의 "조용한 체크 한도를 없앤 빌드")와 `mate_guard`(막이를 끈 대조)는 테스트만 바꿉니다. 리그 빌드에서는 늘 `HUM_MAX_CHECKS`와 켬입니다.

**점검(2단계, 작은 대국).** 표준 인간형 대 표준 알파베타 등은 `reports/m3-human.md` 7절에 있습니다. 판정 기준이 있는 측정이 아니라 환율 곡선의 출발점입니다.

## 6. 지식형 (`knowledge`)

### 6.1 개요

평가 항목이 많은 무거운 평가와, 자식 포지션을 들어가 평가한 값으로 수를 정렬하는 얕은 알파베타입니다. 정렬을 위해 들어간 포지션도 노드이므로 노드의 큰 몫이 평가에 들어가고, 같은 노드에서 알파베타보다 1~2수 얕게 읽는 것이 목표입니다. 깊이는 고정값이 아니라 반복 심화가 노드 한도 안에서 닿는 곳까지입니다. 수를 고르는 판단은 평가가 하고, 깊은 전술은 놓칩니다.

결정 6 (b)(`reports/m3-decisions.md`) 뒤의 값입니다. 깊이 1 포지션부터 평가 정렬을 하고, 깊이 2 이상에서는 단계 정렬의 잡는 수 단계를 뺍니다(6.3절). 수당 30,000노드에서 포지션 150개의 `evalnodes` 몫은 61.5%이고, 같은 노드의 마친 깊이는 알파베타보다 평균 1.04수 얕습니다. 선별 대국(B 30,000)의 지식형 수에서는 몫이 63.9%입니다(`reports/m3-knowledge.md` 12절).

**노드를 견줄 수 있는 이유.** 노드 정의는 다른 가문과 같습니다(들어간 포지션 하나). 지식형 노드는 들어갈 때마다 무거운 평가를 하므로 시간이 더 들고, 정렬을 위해 들어간 포지션도 노드로 세므로 같은 노드에서 읽는 깊이가 얕습니다. 그 결과의 강도 차이는 가문 환율이 맞춥니다. 명세의 "예산 대부분을 평가에 쓴다"는 이렇게 구현합니다(15절 제안 6). 몫은 결정 6의 선별로 정했습니다(15절 질문 8은 닫힘).

### 6.2 무거운 평가 (`engine/src/eval/heavy.rs`)

`EvalParams::knowledge(positional, endgame, personality, weights)`가 만듭니다.

- **기본 항목:** 지식 단계표를 `min(20, ladder_step(positional) + KN_LADDER_SHIFT(4))`단계로 씁니다. 포지션 감각 10인 지식형은 14단계(위치 점수 완전 정밀까지)를 씁니다.
- **더하는 항목 12개:** 각 항목은 기존 12묶음 가운데 하나에 더해집니다. 그래서 성향 가중치와 `eval_weights`가 그대로 작용하고, 프로필의 묶음 이름도 바뀌지 않습니다. 모든 항목은 `us`에 대해 한 번 쓰고 색을 뒤집으면 정확히 대칭입니다. 값은 (중반, 종반) 센티폰입니다.

| 번호 | 이름 | 묶음 | 내용과 값 | 켜지는 포지션 감각 |
|---|---|---|---|---|
| K1 | `pawn_islands` | 폰 구조 | 첫 섬 뒤의 폰 섬마다 (−8, −12) | 1 |
| K2 | `king_tropism` | 킹 공격 | 자기 N·B·R·Q마다 (7 − 상대 킹까지 체비쇼프 거리) × 가중치(N 2, B 1, R 1, Q 3), 중반만 | 1 |
| K3 | `rook_coordination` | 룩 | 이어진 두 룩 (8, 4). 열린 파일의 룩+룩, 룩+퀸 포대 (10, 6) | 4 |
| K4 | `loose_pieces` | 위협 | 자기 기물(작은 기물, 룩, 퀸)이 자기 편에게 지켜지지 않으면 하나마다 (−6, −4), 최대 4개 | 6 |
| K5 | `king_defenders` | 킹 안전 | 자기 킹에서 거리 2 안의 자기 N·B마다 (6, 0), 최대 3개 | 8 |
| K6 | `holes` | 폰 구조, 작은 기물 | 자기 진영(자기 쪽에서 센 3·4번째 줄, c~f 파일)에서 자기 폰이 다시는 지킬 수 없는 칸마다 (−5, −2). 그 칸에 상대 나이트·비숍이 있으면 작은 기물 묶음에 (−14, −8) | 10 |
| K7 | `central_control` | 공간 | d4·e4·d5·e5를 공격하는 자기 기물 공격 맵마다 (3, 0), 폰 공격은 (4, 0) | 10 |
| K8 | `bishop_diagonals` | 작은 기물 | 중앙 네 칸 가운데 둘 이상을 보는 비숍 (8, 4). 비숍 쌍은 (16 − 전체 폰 수) × (1, 1) 추가 | 12 |
| K9 | `pins` | 위협 | 자기 킹에 묶인 자기 기물: 작은 기물 (−18, −12), 룩 (−25, −18), 퀸 (−40, −30). 퀸에 묶인 작은 기물 (−10, −6) | 14 |
| K10 | `pinned_mobility` | 활동성 | 묶인 기물의 활동성을 묶인 줄 위의 칸 수로 다시 셉니다 | 16 |
| K11 | `see_threats` | 위협 | 색 c마다, 상대가 c의 기물을 잡는 수 가운데 교환 계산 이득의 최댓값 g(최대 900). c가 둘 차례가 아니면 (−g/2, −g/2), 둘 차례면 (−g/8, −g/8) | 18 |
| K12 | `safe_pawn_pushes` | 공간 | 빈칸이고 상대 폰이 공격하지 않는 칸으로 가는 폰 전진마다 (2, 3) | 20 |

- `HeavyKnowledge::for_level(positional)`은 위 표의 "켜지는 포지션 감각" 이하인 항목을 켭니다. 단계가 오를수록 항목은 늘기만 합니다(테스트). 포지션 감각 10은 7개, 20은 12개입니다.
- 계산 순서: 기존 항목 → 무거운 항목을 같은 `Tally`에 더함(`HeavyKnowledge`가 `EvalExtra`, 3.11절 5) → 묶음 가중치 → 단계로 섞기 → 종반 규칙 → 자르기. 기존 `Terms`의 공격 맵과 킹 주변 칸을 읽기만 하고, 더 필요한 맵(묶인 기물, 상대 폰 공격 맵 등)은 `heavy.rs`가 계산합니다. `terms::compute`는 바꾸지 않습니다.
- **평가 캐시:** 시간만 아끼는 캐시를 `KnowledgeTree`가 가집니다(그래서 `TreePolicy::static_eval`이 `&mut`입니다). 열쇠는 (Zobrist 해시, 50수 계수, 선수의 색)이고 값은 잡음을 더하기 전의 평가입니다. 선수의 색이 들어가는 것은 평가가 선수의 색으로 고정된 공격성 가중치에 기대기 때문입니다. 한 프로세스가 `ucinewgame` 없이 두 색을 모두 탐색해도 다른 색의 값을 꺼내지 않습니다. 크기는 `min(2^16, Hash 바이트 / 64)`칸(한 칸 16바이트, 최대 1MiB)이고 기억력과 무관합니다. 평가는 열쇠와 프로필의 순수 함수이므로 캐시가 있어도 없어도, 크기가 달라도 수와 점수가 같습니다(테스트).

### 6.3 탐색 (`knowledge_negamax`)

`negamax`와 같은 뼈대(무승부 인식, 체크 연장, 정지 탐색, 메이트 거리, 전치표, 널무브)에 수 정렬만 다릅니다.

- **평가 정렬은 깊이 ≥ `KN_ORDER_MIN_DEPTH` = 1, 체크 상태가 아닐 때 합니다.** 깊이 1 포지션(`KN_ORDER_STAGES` = 3)은 자르는 포지션에서 모든 자식을 평가하는 비용을 피하려고 아래 세 단계로 나눕니다. 깊이 2 이상 포지션(`KN_ORDER_STAGES_DEEP` = 1)은 모든 수를 먼저 평가하고 열쇠 순서로 읽되, 전치표 수만 맨 앞에 둡니다(전치표 수가 차단을 내도 평가 비용은 듭니다). 둘 다 결정 6 (b)의 선별로 정했고, 팩 2·3단계는 모든 깊이에서 세 단계를 씁니다(6.7절).
  1. 전치표 수를 먼저 읽습니다(정렬 비용 없음).
  2. 교환 계산이 0 이상인 잡는 수를 싼 MVV-LVA 순서로 읽습니다(알파베타의 `score_moves`와 같은 열쇠).
  3. 둘 가운데 어느 것도 차단을 내지 못했으면, 남은 수(조용한 수, 승급, 교환 계산이 손해인 잡는 수)를 생성 순서로 하나씩 두고(노드 하나, `evalnodes`에도 하나) 자식의 정적 평가(무거운 평가, 잡음 포함)를 자기 쪽에서 본 값 `v_m = -static_eval(child)`로 적고 되돌린 뒤, 다음 열쇠의 내림차순(같으면 생성 순서)으로 읽습니다.

  ```
  key(m) = v_m + (잡는 수 ? min(0, see(pos, m)) : 0)
         + (killer1 ? 20 : killer2 ? 10 : 0) + history(us, m) / 128
  ```

  잡는 수는 되잡힘을 교환 계산으로 빼서, 막 잡은 순간의 정적 평가가 과대평가하는 것을 막습니다. 정렬 도중 노드 한도에 닿으면 그 포지션의 탐색을 멈춥니다(다른 노드와 같이).
- **손잡이.** `KN_ORDER_MIN_DEPTH`(처음 2, 결정 6 뒤 1), `KN_ORDER_STAGES`·`KN_ORDER_STAGES_DEEP`(처음 3·3, 결정 6 뒤 3·1), `KN_ORDER_NODES`(`All`: 평가 정렬을 모든 포지션에서. `PvAndAll`: PV 포지션과 예상 올-노드에서만, 예상 컷-노드에서는 알파베타의 싼 정렬. `All` 그대로). 예상 노드 종류는 알파베타 팩이 쓰는 컷-노드 표시(`!is_pv`를 넘기고 자식에서 뒤집음)와 같은 규칙입니다.
- 평가 정렬을 하지 않는 포지션(체크 상태, 팩 2·3단계의 얕은 포지션)은 알파베타의 싼 정렬(`score_moves`)을 씁니다.
- **시야:** 정렬이 끝난 목록에 알파베타의 조용한 수 한도(`QuietLimit::for_vision`)를 그대로 겁니다. 지식형은 평가로 정렬한 뒤에 자르므로 같은 한도에서도 자르는 수가 다릅니다.
- 늦은 수 줄이기는 알파베타 표(`lmr_reduction`)를 정렬 순위에 씁니다.
- **루트 정렬(`KnowledgeTree::prepare_root`, 3.11절).** 루트는 알파베타 루트입니다. `run` 안에서 첫 반복 전에 루트 수를 위 3단계와 같은 평가 정렬로 한 번 정렬합니다(전치표 수는 맨 앞에 둡니다). 들어간 포지션은 탐색기의 `may_enter_node`와 `count_node`를 거치므로 노드 한도, 1,024노드마다의 확인, 보고하는 노드 수에 모두 들어가고 `evalnodes`에도 셉니다. 정렬 도중 한도에 닿으면 루트 순서는 정적 순서 그대로이고, 아무 반복도 마치지 못한 다른 탐색과 같은 대체 수(정적 순서의 첫 수, 루트 정적 평가)를 둡니다.
- 정지 탐색은 알파베타의 `quiescence`를 그대로 쓰고, 버티기 값만 무거운 평가입니다.

### 6.4 노드와 깊이

- `info string evalnodes=<n>`은 정렬을 위해 들어간 노드 수이고 전체 노드에 들어 있습니다.
- 수당 20,000노드의 중반 깊이는 3~5로 예상합니다(알파베타는 4~7, `reports/m2-search.md`). 구현 뒤 `tools/m3_engine_checks.py`의 깊이 표로 확인합니다. 예산이 4배면 마친 깊이가 1 이상 늘어야 합니다(테스트).
- 알파베타와 2~3수 벌어지면 환율 4배(예산 두 배에 약 167 Elo, `reports/m2-alphabeta.md`)로 메우기 어렵습니다. 그래서 지식형을 만든 직후 판정 대국을 하고(13절), 손잡이를 먼저 맞춘 뒤에 MCTS로 넘어갑니다(14절 위험 2).

### 6.5 능력치

| 능력치 | 지식형에서 바뀌는 것 |
|---|---|
| 계산력 | 예산 배율(실행기) |
| 시야 | 평가 정렬 뒤의 조용한 수 한도(알파베타와 같은 식)와 킬러 수 |
| 집중력, 멘탈 | 잡음(3.6절, 3.4절) |
| 오프닝 지식 | 오프닝 지식 수 |
| 엔드게임 지식 | `EvalParams`(종반 규칙, 종반 비율) |
| 포지션 감각 | 기본 항목 단계(`ladder_step + 4`, 최대 20)와 더하는 항목 수(K1~K12) |
| 기억력 | 전치표와 히스토리 크기(평가 캐시는 무관) |
| 성실도 | 쓰지 않음 |

### 6.6 성향

평가 가중치는 기존 묶음을 통해 더하는 항목에도 작용합니다. 루트 성향 선택은 알파베타와 같습니다.

### 6.7 가문 팩

명세: "탐색 깊이를 더하고, 응수가 하나인 수와 되잡기를 연장하며, 정지 탐색에서 손해 없는 조용한 체크를 몇 수 더 읽는다." (2026-11-30 전에는 "탐색 깊이를 더하고 강제 수순을 끝까지 읽는다") 지식형 팩의 정지 탐색은 `knowledge/pack.rs`의 `knowledge_quiescence`이고, 보통 지식형은 알파베타 정지 탐색을 씁니다.

| 단계 | 더해지는 것 |
|---|---|
| 1 | 정지 탐색에서 처음 `KN_QS_CHECK_PLIES(2)`수 동안 교환 계산으로 손해가 아닌 조용한 체크도 읽음. 체크가 아닐 때 교환 계산이 손해인 잡는 수는 건너뜀 |
| 2 | 평가 정렬(6.3절의 3단계)을 깊이 3 이상에서만, 모든 깊이에서 세 단계로(얕은 곳은 싼 정렬. 결정 6 뒤의 보통 지식형보다 정렬 비용이 적어 더 깊이 읽음). 깊이 3 이하에서 역 퓨틸리티(무거운 정적 평가 − 90 × 깊이 ≥ 베타면 돌려줌, 정적 평가 절댓값 1,000 이상이면 하지 않음). 합법수 하나인 응수 연장(+1수, 한 수순에 최대 2번) |
| 3 | 평가 정렬(3단계)을 깊이 4 이상과 PV 포지션의 깊이 2 이상에서만. 같은 칸 되잡기 연장(교환 계산 0 이상, +1수, 한 수순에 최대 2번). 정지 탐색의 조용한 체크 3수. 늦은 수 줄이기를 `lmr_reduction_deep`으로 |

- 연장 횟수는 수순마다 `stack[ply].ext`로 셉니다.
- 알파베타 팩의 기능표(`PackFeatures`)는 켜지 않습니다. 위 기능은 지식형 트리 함수 안에서만 돕니다.

### 6.8 재능

알파베타와 같습니다(5.9절).

### 6.9 테스트

- 무거운 평가: 색을 뒤집은 포지션에서 같은 값(기존 `eval` 대칭 테스트에 지식형 프로필 추가), 항목마다 손으로 만든 포지션의 값, 포지션 감각이 오를 때 항목이 늘기만 하는지, `evaluate_with(pos, p, &HeavyKnowledge::NONE)`이 `evaluate(pos, p)`와 같은 값인지(무작위 포지션 1만 개).
- 평가 캐시를 켜고 끈 두 탐색의 출력이 같은지. 한 프로세스에서 `ucinewgame` 없이 백과 흑을 번갈아 탐색하는 순서(같은 포지션을 두 색의 선수가 만남)에서도 같은지. 캐시 크기(`Hash` 1과 16)가 출력에 영향이 없는지.
- `evalnodes`가 전체 노드보다 작거나 같은지. `go depth 1`(트리 안 포지션의 남은 깊이가 0이라 트리 안 평가 정렬이 없음)에서는 `evalnodes`가 루트 정렬을 위해 들어간 루트 수의 수(= 합법수 수)와 같고, `go depth 2`에서는 그보다 큰지(결정 6 뒤).
- 루트 정렬이 노드 한도를 지키는지: `go nodes 1`, `go nodes 10`(합법수 30개 이상인 포지션)에서 보고한 노드가 1, 10이고 대체 수가 합법인지.
- 단계 정렬(깊이 1): 전치표 수나 손해 없는 잡는 수가 차단을 내는 포지션에서 3단계 정렬을 하지 않는지(그 포지션의 `evalnodes` 증가가 0), 차단이 없을 때만 남은 수마다 정확히 한 번 들어가는지. 깊이 2: 전치표 수가 차단을 내도 모든 수를 먼저 평가하는지.
- 같은 노드에서 마친 깊이가 표준 알파베타보다 얕고(중반 10개 합에서 4 이상), `evalnodes` 몫이 40% 이상이며, 예산 4배에서 10 이상 깊어지는지(결정 6 뒤).
- 팩 1: 조용한 체크로 끝나는 메이트(3수)를 같은 깊이(`go depth 2`)와 작은 예산(1,500노드)에서 팩 1은 찾고 팩 0은 놓치는 포지션. 결정 6 뒤로는 깊이 1 포지션도 평가로 정렬하므로 시야 한도가 조용한 체크를 더 자주 자릅니다. 전술 문제 "mate3 10"은 이제 어느 깊이에서도 팩 1이 찾지 못해 테스트에서 뺐습니다.
- `eval`, `eval trace`가 무거운 평가를 보이는지.
- 공통 묶음(11.1절).

### 6.10 구현 기록 (3단계)

3단계에서 만든 곳과 설계와 다르게 하거나 구체화한 점입니다. 구현과 점검 결과는 `reports/m3-knowledge.md`에 있습니다.

| 부품 | 곳 |
|---|---|
| 무거운 항목 12개(`HeavyTerm`, `HeavyKnowledge`, `HeavyTally`), 교환 이득(`capture_gain`), 항목별 추적 줄 | `engine/src/eval/heavy.rs` |
| 기본 항목의 평가 설정 `EvalParams::knowledge_player` | `engine/src/eval/params.rs` |
| 다시 세는 활동성 값 `mobility_value`(기존 항목 계산은 부르지 않음) | `engine/src/eval/terms.rs` 끝 |
| `KnowledgeTree`(정책), `KnowledgeConfig`, `EvalCache`, `RunStats`, `knowledge_negamax`(단계 정렬), 루트 정렬(`prepare_root`) | `engine/src/family/knowledge/search.rs` |
| 팩 단계 상수, `knowledge_quiescence` | `engine/src/family/knowledge/pack.rs` |
| `KnowledgeCore`(`FamilyCore`), `Knowledge`(`Family`, `static_eval`, `eval_trace`), `knowledge_params`, `knowledge_eval` | `engine/src/family/knowledge/mod.rs` |
| `Family::eval_trace`(기본: `full_eval_trace`, 지금까지의 출력 그대로), `Position::last_move` | `engine/src/family/mod.rs`, `engine/src/position.rs` |
| 단위 테스트, 통합 테스트 | `engine/src/eval/heavy/tests.rs`, `engine/src/family/knowledge/tests.rs`, `engine/tests/knowledge.rs` |

알파베타 탐색기에는 `LMR_MIN_DEPTH`, `LMR_MIN_MOVES`를 `pub(crate)`로 연 것 말고 바꾼 것이 없습니다. UCI의 `eval trace`는 가문의 `eval_trace`를 부르도록 바뀌었고, 기본 구현이 지금까지의 줄을 그대로 만듭니다.

**설계와 다르게 하거나 구체화한 점.**

- **`EvalParams::knowledge`의 이름.** 이미 `EvalParams::knowledge(&self) -> &Knowledge`(지식 설정을 읽는 메서드)가 있어 `EvalParams::knowledge_player(positional, endgame, personality, weights)`로 지었습니다. 내용은 6.2절 그대로입니다.
- **루트 정렬은 전치표 수를 평가하지 않습니다.** 어차피 맨 앞에 두므로 노드를 쓰지 않습니다. 새 판의 첫 탐색에는 루트 전치표 수가 없으므로 6.9절의 "`go depth 1`·`2`에서 `evalnodes` = 합법수 수"는 그대로 성립합니다. 합법수가 하나면 정렬하지 않습니다.
- **2단계(손해 없는 잡는 수)에 언더 승급을 넣지 않았습니다.** 퀸 승급으로 잡는 수는 2단계, 언더 승급은 3단계(평가 정렬)입니다.
- **시야 한도는 싼 정렬을 쓰는 포지션(깊이 1, 체크 상태 아님)에도 겁니다.** 알파베타와 같습니다. 평가 정렬을 한 포지션에서는 한도 밖의 수도 정렬을 위해 들어가 평가합니다(한도는 정렬이 끝난 목록에 걸기 때문입니다).
- **늦은 수 줄이기의 킬러 감산.** 알파베타처럼 킬러인 조용한 수는 한 수 덜 줄입니다(킬러 여부는 정렬 점수가 아니라 수로 판단).
- **팩의 연장 횟수.** `stack[ply].ext` 대신 정책 상태(`KnowledgeTree`)에 수순마다 셉니다(합법수 하나 연장과 되잡기 연장을 따로, 각각 최대 2번). 알파베타의 `Frame`을 바꾸지 않으려는 것입니다. 되잡기 연장의 "같은 칸"은 직전 수가 잡는 수였고 그 도착 칸에서 다시 잡는 경우입니다(`Position::last_move`로 확인).
- **팩 2의 역 퓨틸리티는 PV 포지션과 체크 상태에서 하지 않습니다.** 알파베타 팩과 같은 조건입니다.
- **팩 1의 정지 탐색**은 체크 상태가 아닐 때 교환 계산이 손해인 잡는 수와 승급을 모두 건너뜁니다(알파베타 팩의 `qs_see`와 같은 규칙). 조용한 체크는 잡는 수와 승급 뒤에 생성 순서로 읽습니다.
- **항목의 구체화.** `holes`의 "다시는 지킬 수 없는 칸"은 이웃 파일의 그 칸보다 뒤쪽에 자기 폰이 없는 칸입니다(막힌 폰도 지킬 수 있는 폰으로 셈). `central_control`의 "공격 맵"은 나이트·비숍·룩·퀸의 종류별 맵과 폰 맵이고 킹은 넣지 않습니다. `rook_coordination`의 연결은 서로 보는 두 룩의 쌍 수이고, 포대는 두 색 모두 폰이 없는 파일에서 룩 바로 뒤나 앞(사이에 기물 없음)에 자기 룩이나 퀸이 있는 파일 수입니다. `pinned_mobility`는 킹에 묶인 기물만, 기존 활동성 항목이 그 기물 종류를 세는 지식 단계에서만, 기존 항목과 같은 활동 칸과 점유 맵으로 다시 셉니다. `see_threats`는 잡히는 기물마다 가장 싼 공격자로 잡는 교환만 계산합니다.
- **평가 캐시.** 칸 위치는 `해시 % 칸 수`이고 늘 덮어씁니다. 50수 계수가 2^29 이상인 포지션은 캐시하지 않습니다. 캐시를 끄는 손잡이(`KnowledgeConfig::use_cache`)는 테스트만 씁니다.

**점검(3단계, 작은 대국).** 13절의 판정 대국(B = 2,000 노드 시계, 1배·4배 40판씩)은 돌리지 않고, 오케스트레이터가 정한 점검으로 대신했습니다: 수당 20,000노드 `go nodes`로 표준 지식형 대 표준 알파베타 100판, 팩 2단계 대 팩 없음 50판. 결과는 지식형 대 알파베타 +60 Elo [−8, +132](득점률 58.5%), 팩 2단계 대 팩 없음 +173 [+80, +296], 팩 3단계 대 2단계 40판 +44 [−59, +154]입니다. 1배에서 이미 득점률이 30%를 크게 넘으므로 13절의 멈춤 규칙에는 걸리지 않는다고 보고 `KN_ORDER_MIN_DEPTH`(2)와 `KN_ORDER_NODES`(`All`)는 초기값 그대로 두었습니다. 단계 정렬 때문에 `evalnodes` 몫은 수당 20,000노드에서 약 15%이고, 같은 노드의 마친 깊이는 알파베타보다 평균 0.4수 얕을 뿐입니다(6.1절의 목표 "1~2수 얕게"보다 훨씬 작음). 15절 질문 8의 자료로 `reports/m3-knowledge.md` 8·10절에 적었습니다.

**결정 6 (b) 뒤(2026-11-30).** 사용자가 "구현을 명세에 맞춤"을 골랐습니다. 평가 정렬을 넓히는 설정을 (b1) 정렬 시작 깊이 2→1, (b2) 잡는 수 단계를 뺌, (b3) 단계 정렬을 끔의 차례로 재고, "같은 노드의 마친 깊이가 알파베타보다 평균 1수 이상 얕음"과 "표준 지식형 1배가 알파베타 1배에 −200 Elo보다 나음"을 함께 지키는 설정 가운데 평가 몫이 가장 큰 것을 골랐습니다. (b1)은 강하지만(−158) 0.84수만 얕았고, (b1)+(b2)와 (b1)+(b3)는 1.4~1.5수 얕지만 −228·−248이었습니다(160판). 두 사이의 설정인 (b1)+깊이 2 이상에서만 (b3)가 1.04수 얕고 −185 [−245, −134](160판), 몫 61.5%여서 이것을 리그 상수로 두었습니다(`KN_ORDER_MIN_DEPTH` 1, `KN_ORDER_STAGES` 3, `KN_ORDER_STAGES_DEEP` 1). 자세한 표는 `reports/m3-knowledge.md` 12절에 있습니다.

## 7. MCTS (`mcts`)

### 7.1 개요

정수만 쓰는 PUCT 몬테카를로 트리 탐색입니다. 잎에서는 알파베타의 정지 탐색 뒤 평가하고, 값을 올려 보낼 때 평균과 최선값을 섞습니다. 트리는 수마다 새로 만들고(이어 쓰기는 손잡이로 준비하고 처음에는 끕니다, 7.17절), 수 사이에 남기는 것은 잎 캐시뿐입니다. 트리 메모리는 개수로 정한 한도 안에 둡니다(7.3절).

2026-11-30 재설계(결정 4, 7.19절)로 두 가지를 바꿨습니다. 조용한 수의 사전 확률에 인간형 싼 점수의 위협·피하기·교환 손실 항을 더하고(안 P), 잎의 정지 탐색을 부모 값 ± 100센티폰 창으로 합니다(안 W). 둘 다 명세를 바꾸지 않습니다. 결정 8에 따라 규칙 4를 아는 선수는 사전 확률에 맨 킹 항목도 더하고, 결정 5 (a)에 따라 보고 점수를 심판 눈금 환산표로 바꿉니다(7.8절).

### 7.2 점수의 눈금 (`common::scale`)

```
Q_MAX      = 1_000_000                    // 승률 꼴 값 1.0
Q_KNEE     =   800_000                    // cp_to_q(CP_KNEE)
CP_KNEE    = 1_000
EVAL_LIMIT = 20_000                       // eval::EVAL_LIMIT
L(x)       = 2 / (1 + 10^(-x / 400)) - 1  // 표를 만들 때만 씀
CPQ[i]     = round(Q_KNEE * L(i) / L(CP_KNEE)),  i = 0..=1000       (표 1,001칸, CPQ[1000] = Q_KNEE)

cp_to_q(cp) : cp < 0                  -> -cp_to_q(-cp)
              0 <= cp <= CP_KNEE      -> CPQ[cp]
              CP_KNEE < cp < EVAL_LIMIT -> Q_KNEE + (cp - CP_KNEE) * (Q_MAX - Q_KNEE) / (EVAL_LIMIT - CP_KNEE)
              cp >= EVAL_LIMIT        -> Q_MAX
q_to_cp(q)  : q를 [-Q_MAX, Q_MAX]로 묶은 뒤, q >= 0이면 cp_to_q(cp) >= q인 가장 작은 cp (0..=EVAL_LIMIT, 이분 탐색),
              q < 0이면 -q_to_cp(-q)
Q_PROVEN    = 2_000_000                   // 증명된 승리: Q_PROVEN - mate_plies, 패배는 그 부호 반대
```

- **순증가.** `cp_to_q`는 −`EVAL_LIMIT`..=`EVAL_LIMIT`에서 순증가합니다. 센티폰 하나가 0 근처에서 2,317 Q, 1,000센티폰 근처에서 29 Q, 그 바깥의 직선 구간에서 10~11 Q입니다. 그래서 `q_to_cp(cp_to_q(cp)) = cp`가 이 범위 전체에서 정확히 성립합니다.
- **왜 이렇게 했나.** 처음 설계(Q ±10,000, 로지스틱만)는 1,844센티폰부터 평평해져, 보고할 수 있는 점수가 ±1,844에서 멈추고 1,100센티폰 위에서는 왕복 오차가 4센티폰을 넘었습니다. 무엇보다 이기는 종반이 평평한 띠에 들어갔습니다. 퀸 대 킹은 맨 킹 가산점(`engine/src/eval/endgame.rs`의 가장자리·접근·감옥 칸)을 합쳐 1,300~1,700센티폰쯤이고, 킹을 가장자리로 미는 10~40센티폰 차이가 Q 한 칸보다 작아 고르기와 마지막 판단이 따라갈 것이 없었습니다. 지금 눈금에서는 그 차이가 105~420 Q입니다.
- 몇 값: 50센티폰 115,066, 100센티폰 225,526, 200센티폰 418,232, 400센티폰 658,698, 1,000센티폰 800,000, 1,300센티폰 803,157, 1,700센티폰 807,368, 20,000센티폰 1,000,000.
- 1,000센티폰에서 기울기가 29에서 10.5로 꺾입니다. 꺾이는 곳 위는 "이미 결정된 포지션 사이의 순서"만 지키면 되므로 문제로 보지 않습니다. `Q_KNEE`와 `CP_KNEE`는 초기값이고 측정으로 바꿀 수 있습니다(바꾸면 `MCTS_C_PUCT`, `MCTS_FPU_REDUCTION`, `MCTS_VERIFY_PRUNE_Q`를 같이 봅니다).
- 표는 `tools/gen_mcts_tables.py`가 만들어 소스에 숫자로 넣습니다(만드는 스크립트만 부동소수점을 씁니다). `--check`는 소스의 표와 같은지, 순증가인지 확인합니다.
- `isqrt(n: u64) -> u64`는 정수 뉴턴법으로 직접 씁니다(툴체인 버전에 기대지 않습니다). 고르기와 확장에는 고정소수점 제곱근 `sqrt_fp(n) = isqrt(n << 16)`(= √n × 256)을 씁니다. 방문 수가 2^24 이하이므로 `n << 16`은 2^41을 넘지 않습니다.

### 7.3 자료구조와 메모리 한도 (`tree.rs`)

```rust
struct Stub {          // 펼친 포지션의 합법수 하나. 사전 확률 내림차순(같으면 생성 순서)으로 저장
    mv: u16,           // Move의 16비트 표현
    prior: u16,        // 천분율
    node: u32,         // 이 수로 간 포지션의 Node. NONE: 아직 들어가지 않음, FULL: 트리가 가득 차 저장하지 못함
}
struct Node {
    mv: Move,          // 부모에서 이 포지션으로 온 수 (루트는 NULL)
    parent: u32,
    stub_start: u32,   // 이 포지션의 Stub이 시작하는 곳
    stub_len: u16,     // 합법수 수 (Expanded가 아니면 0)
    opened: u16,       // 고를 수 있게 연 Stub 수 (앞에서부터)
    visits: u32,
    sum_q: i64,        // 받은 표본의 합. 이 포지션으로 수를 둔 쪽에서 본 값
    value: i32,        // 섞은 값 V. 같은 쪽에서 본 값
    leaf_q: i32,       // 처음 들어갔을 때 매긴 잎 값 (Static과 닫힌 포지션이 다시 씀)
    ply: u8,           // 루트에서의 깊이
    state: u8,         // Expanded | Static | Terminal | ProvenWin | ProvenLoss
    mate_plies: u8,    // 증명된 값의 메이트 거리
    refuted: bool,     // 팩: 검증에서 걸러짐
}
struct Tree { nodes: Vec<Node>, stubs: Vec<Stub>, path: Vec<u32> /* 보드가 지금 있는 곳 */, full: bool }
```

- 자식은 Stub으로 찾습니다: 포지션 n의 자식은 `stubs[stub_start .. stub_start + opened]`이고, `node`가 NONE인 자식은 방문 0으로 칩니다.
- 상태: **Expanded**는 Stub이 있는 보통 포지션, **Static**은 Stub 없이 값이 고정된 포지션(트리 깊이 상한에 닿았거나 Stub을 둘 자리가 없었던 잎), **Terminal**은 규칙으로 끝난 포지션, **ProvenWin/ProvenLoss**는 증명된 포지션입니다.
- `Node`는 그 포지션의 잎 값이 정해진 뒤에만 씁니다(7.4절). 그래서 `Node` 수 ≤ 쓴 노드 수 + 1입니다.
- 수마다 트리를 비웁니다(7.17절의 이어 쓰기를 켜면 예외). 용량 예약은 결과에 영향을 주지 않습니다.

**메모리 한도.** 트리 크기는 실제 메모리 크기(`size_of`)가 아니라 개수로 셉니다. 그래서 멈추는 지점이 개수에만 기대고 어느 장비에서나 같습니다.

```
MCTS_NODE_BYTES = 48, MCTS_STUB_BYTES = 8           // 회계용 상수. 테스트가 size_of::<Node>() <= 48, size_of::<Stub>() == 8을 확인
tree_bytes = 48 * len(nodes) + 8 * len(stubs)
byte_cap   = MCTS_TREE_HASH_MULT(4) * Hash(MiB) * 2^20                     // 리그(Hash 16)에서 64MiB
node_cap   = MCTS_TREE_NODES_PER_ENTRY(8) * table_entries(memory, B, Hash)  // 기억력의 손잡이
```

처음 들어간 잎 L(합법수 k개)을 저장할 때:

1. `len(nodes) < node_cap`이고 `tree_bytes + 48 + 8k ≤ byte_cap`이면 Expanded(Node와 Stub k개).
2. 아니고 `len(nodes) < node_cap`이고 `tree_bytes + 48 ≤ byte_cap`이면 Static(Node만, 값은 잎 값).
3. 둘 다 아니면 저장하지 않습니다. 잎 값은 이번 플레이아웃에서 올려 보내고, 부모의 그 Stub을 FULL로 표시합니다. 이때부터 트리는 가득 찬 상태(`full`)입니다.

가득 찬 트리에서는 새 Stub을 열지 않고, FULL이거나 Node가 없는 Stub은 고르지 않습니다. 고를 자식이 없는 포지션은 닫힌 포지션이 되어, 플레이아웃이 거기서 끝나고 그 포지션의 `leaf_q`를 올려 보냅니다(7.5절). 탐색은 노드 한도에 닿을 때까지 계속되므로 `go nodes N`은 여전히 N노드를 씁니다.

- 기억력 10인 선수의 `node_cap`은 B = 20,000에서 약 34,800입니다. 환율 4배에서도 수당 플레이아웃(허용량이 최대 약 1.5B × 4 = 12만 노드일 때 약 1만 5천~2만 4천)보다 커서 표준 선수는 한도에 닿지 않습니다. 기억력 1(B/64칸)은 약 2,500개라 큰 예산에서 트리가 먼저 멈춥니다. 이것이 MCTS 기억력의 손잡이입니다(7.12절, 14절 위험 7). 초기값 8은 민감도 표로 맞춥니다.
- 한 프로세스의 MCTS 메모리 상한은 트리 `4 × Hash`, 잎 캐시와 검증 표 각각 `Hash` 이하입니다. `engine-interface.md` 2절의 `Hash` 설명에 적습니다(12.5절).

### 7.4 한 플레이아웃

경로는 루트(깊이 0)에서 끝 포지션 E(깊이 k ≥ 1)까지의 포지션 목록입니다.

```
1. 고르기:      루트부터 트리 통계만 보고 내려가 경로 P'를 정합니다 (보드는 움직이지 않음, 7.5절).
                E는 처음 들어갈 자식(Node 없음)이거나, 더 내려가지 않는 포지션
                (Terminal, Static, Proven, 닫힌 Expanded)입니다.
2. 보드 옮기기: 지금 경로 P와 P'의 공통 접두 길이를 c라 할 때, 보드를 깊이 j = min(c - 1, k - 1)까지
                leave()로 되돌리고, 거기서 E까지 enter(m)합니다.
                그래서 E에는 언제나 다시 들어갑니다 (P' = P여도 한 수 되돌렸다 다시 둠).
                enter마다 노드 하나. 한도에 닿으면 이 플레이아웃을 버리고 멈춤.
3. 잎:          E가 처음 들어간 포지션이면 끝 판정, 펼치기, 값 매기기 (7.6절).
                아니면 저장된 값을 다시 씀: Terminal은 그 값, Proven은 ±(Q_PROVEN - mate_plies),
                Static과 닫힌 Expanded는 leaf_q.
4. 올리기:      P'를 거슬러 올라가며 방문 수, 합, 섞은 값 갱신 (7.7절).
```

- **플레이아웃마다 노드를 하나 이상 씁니다.** E에 언제나 다시 들어가므로, 같은 무승부 반복이나 증명된 포지션을 거듭 고르는 경우에도 노드가 들고, 1,024노드마다의 확인(UCI `stop`, `go movetime`의 마감)이 노드 수로 돌아갑니다. 이 규칙이 없으면 P' = P인 플레이아웃(지는 쪽이 계속 고르는 반복 무승부, 바로 고르는 ProvenWin 자식, 모두 ProvenLoss인 자식)이 노드 없이 돌아 플레이아웃 상한까지 멈추지 않습니다.
- k = 0(루트에서 고를 자식이 없음)은 루트가 증명되었거나 가득 찬 트리에서 루트가 닫힌 경우뿐이고, 그때 탐색이 끝납니다(`stop=depth`).
- **버린 플레이아웃은 트리를 바꾸지 않습니다.** Node와 Stub은 잎 값이 정해진 뒤 4단계 직전에만 씁니다. 버린 플레이아웃이 쓴 노드는 셉니다.
- 플레이아웃 사이에 보드를 루트로 되돌리지 않습니다. 세는 법 (A)에서는 다음 경로와 공통인 부분(E의 부모까지)을 다시 두지 않으므로 노드가 들지 않습니다(7.10절).
- 트리 깊이가 `MCTS_MAX_TREE_PLY`(= `MAX_PLY − 24` = 104)에 닿은 잎은 펼치지 않고 Static으로 둡니다(값은 정지 탐색).
- 새 플레이아웃은 `Budget.soft` 뒤에 시작하지 않습니다. 노드 시계에서 합법수가 하나일 때만 해당합니다.

### 7.5 고르기와 점진적 확장 (`select.rs`)

포지션 n(둘 차례 S)에서, 연 자식 c(연 Stub 하나)의 값 V(c)는 S에서 본 값입니다.

```
opened_target(n) = min(stub_len, max(1, (PW_BASE8 * 256 + PW_SLOPE8 * sqrt_fp(visits(n))) / 2048))
    opened(n) < opened_target(n)이고 트리가 가득 차지 않았으면 opened(n)을 하나 늘립니다
N      = visits(n)
fpu(n) = (visits(n) > 0 ? -V(n) : cp_to_q(n의 정적 평가, S 쪽)) - MCTS_FPU_REDUCTION
q_c    = visits(c) > 0 ? V(c) : fpu(n)
u_c    = MCTS_C_PUCT * prior(c) * sqrt_fp(N + 1) / (256_000 * (1 + visits(c)))       (i64)
s_c    = q_c + u_c
```

| 상수 | 초기값 | 뜻 |
|---|---:|---|
| `MCTS_C_PUCT` | 1,000,000 | 탐험 항의 세기(Q 눈금에서 1.0) |
| `MCTS_FPU_REDUCTION` | 120,000 | 방문하지 않은 자식을 부모 값보다 이만큼 낮게 봄(0 근처에서 약 52센티폰) |

- `u_c`의 곱은 최대 약 10^6 × 1,000 × 2^20 ≈ 1.05 × 10^15로 i64 안입니다. 고정소수점 제곱근이라 방문 수가 작을 때(N = 0~3)도 탐험 항이 계단 없이 바뀝니다.
- 둘 다 Q 눈금(7.2절)에 맞춘 값이고, 가문 균형을 잴 때 섞는 비율과 함께 확정합니다.

자식을 고르는 순서는 다음과 같습니다(같은 `s_c`는 Stub 순서가 앞인 자식).

1. `ProvenWin`인 자식(S가 이 수로 메이트)이 있으면 그 가운데 메이트 거리가 가장 짧은 자식.
2. 고를 수 있는 자식(연 Stub 가운데 FULL이 아니고, ProvenLoss도 `refuted`도 아닌 것) 가운데 `s_c`가 가장 큰 자식.
3. 그런 자식이 없고 열지 않은 Stub이 남았으며 트리가 가득 차지 않았으면, 다음 Stub을 `opened_target`과 상관없이 열고 그 자식(처음 들어감).
4. 그래도 없으면 `refuted`인 자식(Node가 있음) 가운데 `s_c`가 가장 큰 자식.
5. 모든 Stub에 Node가 있고 모두 ProvenLoss면 n은 증명됩니다(n으로 수를 둔 쪽의 ProvenWin). E = n.
6. 남은 것이 FULL이거나 Node 없는 Stub뿐이면(가득 찬 트리) n은 닫힌 포지션입니다. E = n.

시야는 확장의 폭입니다. 알파베타의 시야 한도처럼 1~10과 10~19를 따로 선형으로 잇습니다.

| 시야 | `PW_BASE8` | `PW_SLOPE8` | 연 자식 수 |
|---|---|---|---|
| 1 | 16 | 4 | 2 + 0.5√n |
| 10 | 24 | 8 | 3 + 1.0√n |
| 19 | 40 | 16 | 5 + 2.0√n |
| 20 | 48 | 20 | 6 + 2.5√n |

시야 20도 "전부"가 아닙니다. 사전 확률이 약해서 처음부터 모두 열면 방문이 흩어집니다. 강도가 시야에 단조인지는 민감도 표로 확인합니다.

### 7.6 잎: 끝 판정, 펼치기, 값 (`leaf.rs`, `prior.rs`)

처음 들어간 포지션 L(트리 깊이 p, 이 포지션으로 수를 둔 쪽 M, 둘 차례 S = M의 상대)에서 이 순서로 봅니다.

1. 기물 부족이나 탐색 반복(`is_search_repetition(p)`)이면 무승부: Terminal, 값 = M에서 본 무승부 가치의 Q(`cp_to_q`).
2. 합법수가 없으면: 체크면 M이 메이트시킨 것(ProvenWin, `mate_plies = p`), 아니면 스테일메이트 무승부(Terminal).
3. 50수 규칙이면 무승부(Terminal, 메이트가 먼저).
4. p = `MCTS_MAX_TREE_PLY`이면 Static: 값은 아래 5의 정지 탐색 값.
5. 아니면 **값:** 잎 캐시를 보고 없으면 `qsearch_here(p, c − W, c + W)`(알파베타 정지 탐색 그대로, 잡음 포함, 경계를 넘으면 그 너머의 값을 돌려주는 fail-soft)를 부릅니다. c는 부모 포지션의 섞은 값 V를 센티폰으로 바꾼 값(S에서 본 값, `q_to_cp`, ±`EVAL_LIMIT`로 묶음. 부모가 방문 0인 루트면 루트 정적 평가의 부호 반대)이고 W = `MCTS_LEAF_WINDOW_CP`(100)입니다. W = 0이면 창 전체입니다. 잎 캐시에는 창 안에 든 값(정확한 값)만 저장합니다. S에서 본 센티폰 v에 대해 잎 값 = `-cp_to_q(v)`(M에서 본 값). 정지 탐색이 메이트 점수를 주면 ±`Q_MAX`로 둡니다(증명으로 치지 않습니다). **펼치기:** 7.3절의 저장 규칙대로 Expanded(합법수와 사전 확률로 Stub), Static, 저장하지 않음 가운데 하나입니다.

사전 확률은 순위로 매깁니다.

```
raw(m) = 잡는 수  : 1000 + see(pos, m) + (see >= 0 ? 200 : 0)
         퀸 승급  : 1600
         조용한 수: 500 + pst_gain(m) + threat_gain(m) + escape_gain(m) + min(0, see(pos, m))
                    (5.2절과 같은 식들. 규칙 0(재설계 전)은 500 + pst_gain(m)만)
                    + bare_king_gain(m)  (규칙 4를 아는 선수, 맨 킹 포지션에서만, 5.2절.
                                          수를 두지 않고 비트보드로 계산하므로 노드를 쓰지 않음)
         언더 승급: 0
       + (gives_check(m) ? 400 : 0) + (캐슬링 ? 100 : 0)
순위 r = raw 내림차순 (같으면 생성 순서)
w(r)   = PRIOR_RANK_W[min(r, 31)]
         = [1000, 720, 540, 410, 320, 250, 200, 160, 130, 105, 85, 70, 58, 48, 40, 33,
              28,  23,  19,  16,  13,  11,   9,   8,   7,   6,  5,  4,  4,  3,  3,  2]
prior  = max(1, w(r) * 1000 / Σw)          (천분율)
```

**잎 캐시(기억력):** 열쇠 (Zobrist 해시, 50수 계수, 선수의 색), 값은 정지 탐색 결과(센티폰, i16). 크기는 `table_entries(memory, B, Hash)`칸, 항상 덮어씁니다. 판 동안 남고 `ucinewgame`과 옵션·프로필 변경에 비웁니다. 캐시에 맞으면 정지 탐색 노드가 들지 않습니다(그 포지션에 들어간 노드 하나는 셉니다). 선수의 색을 열쇠에 넣는 것은 값이 선수의 색으로 고정된 평가 가중치와 (시드, 색, 해시)의 잡음에 기대기 때문입니다. 흔들린 수의 잡음 폭과 다른 폭으로 계산한 값이 남아 있을 수 있는 것은 알파베타 전치표와 같은 성질이고, 결과는 여전히 결정적입니다. 이 캐시는 결과에 영향을 주는 기억이므로(맞으면 노드가 줄어 플레이아웃이 늘어남) 켜고 끈 출력이 같을 필요는 없습니다.

### 7.7 올리기: 평균과 최선값 섞기

```
표본 r (잎에서 M 쪽 값) 을 경로를 따라 올리며, 한 칸 올라갈 때마다 부호를 바꿉니다.
경로 위의 포지션 A마다:
    visits(A) += 1
    sum_q(A)  += clamp(r_A, -Q_MAX, Q_MAX)
    avg(A)     = sum_q(A) / visits(A)
    방문한 자식이 없으면 V(A) = avg(A)
    있으면     mm(A) = - max_{방문한 자식 c} V(c)
               V(A)  = (MCTS_MIX_AVG_PERMILLE * avg(A) + (1000 - MCTS_MIX_AVG_PERMILLE) * mm(A)) / 1000
증명 전파:  자식 가운데 ProvenWin이 있으면 A는 ProvenLoss
              (mate_plies = ProvenWin 자식들의 mate_plies 가운데 가장 작은 값: 이기는 쪽은 짧은 메이트)
            A의 모든 Stub에 Node가 있고(모두 연 뒤 모두 들어감) 모두 ProvenLoss이면 A는 ProvenWin
              (mate_plies = 자식들의 mate_plies 가운데 가장 큰 값: 지는 쪽은 긴 메이트)
            mate_plies는 루트에서 메이트된 포지션까지의 수 수이고, 증명된 포지션의 V는 ±(Q_PROVEN - mate_plies)
```

- `MCTS_MIX_AVG_PERMILLE` 초기값은 500입니다. 명세대로 300 아래로 내리지 않고, 코드에 `const _: () = assert!(MCTS_MIX_AVG_PERMILLE >= 300);`를 둡니다. 값은 가문 균형을 잴 때 확정합니다.
- 1000이면 순수 평균, 0이면 방문한 자식에 대한 순수 최소최대입니다. 섞은 값이 고르기의 착취 항이고 루트의 최종 판단입니다.
- 곱 `500 × 1,000,000`은 i64로 계산합니다.
- 무승부의 증명은 하지 않습니다(규칙으로 끝난 포지션만 Terminal).

### 7.8 루트의 수, 보고하는 점수와 수순

- 루트 자식 c의 센티폰 점수: `cp_c = q_to_cp(V(c)) + noise.root(c의 포지션 해시)`. 증명된 승리는 메이트로 따로 다룹니다.
- 후보: `visits(c) ≥ max(1, maxvisits × MCTS_ROOT_FLOOR_PERMILLE(250) / 1000)`인 자식.
- 최선: 후보 가운데 `cp_c`가 가장 큰 자식. 같으면 방문 수가 많은 쪽, 그래도 같으면 Stub 순서가 앞인 쪽. ProvenWin 자식이 있으면 메이트 거리가 가장 짧은 것.
- 보고 점수: 둔 수의 `cp_c`(루트 잡음 포함. 알파베타도 루트 잡음이 든 점수를 보고합니다)를 심판 눈금 환산표로 바꾼 `report_cp(cp_c)`입니다(결정 5 (a), `engine/src/family/mcts/report.rs`). 예외: 두면 바로 규칙상 무승부가 되는 루트 수(Terminal 자식)의 값은 평균이 아니라 정확한 무승부 가치(`DrawScore`, 무승부 회피 성향 포함)이므로 표를 거치지 않고 `cp_c` 그대로 보고합니다. 다른 가문과 같이 무승부를 `DrawScore`로 보고하기 위해서입니다(2026-11-30 검토에서 고침. `DrawScore`가 0이면 `report_cp(0) = 0`이라 숫자가 같습니다). 표는 꺾은선이고 순증가이며 홀함수라서 수를 고르는 순서는 그대로이고, 숫자만 심판이 같은 포지션에 줄 값에 가까워집니다. 이 숫자를 실행기 판정(기권·무승부)과 엔진 안의 문턱(멘탈 흔들림, 성향 선택을 끄는 2폰, 성향 후보의 창)이 함께 씁니다. 표는 `tools/gen_mcts_report_table.py`가 맞춥니다(7.19절). 증명된 메이트면 `Score::from_internal(MATE_SCORE − mate_plies)`. 루트 자식이 모두 ProvenLoss면 가장 긴 메이트를 당하는 수와 그 메이트 점수. 보고 범위는 ±`EVAL_LIMIT`(메이트 제외)입니다.
- 수순(PV): 둔 수에서 시작해, 방문이 2 이상인 자식 가운데 방문이 가장 많은 자식을 따라갑니다(같으면 V, 그다음 순서).
- 깊이(`info depth`): PV의 길이(1 이상).
- 중간 `info` 줄: 플레이아웃 수가 64, 128, 256, ...(2의 거듭제곱)에 닿을 때마다 냅니다. 노드 수에만 기대므로 재현됩니다.
- **방문한 루트 자식이 하나도 없을 때의 대체 수.** 노드 한도가 0이거나, 한도가 작아 끝난 플레이아웃이 없고 루트 미리 검증도 값을 넣지 못했으면: Stub 0(사전 확률이 가장 높은 수), 점수는 루트 정적 평가(잡음 포함), PV는 그 수 하나, `style=off reason=depth`. `go nodes 1`처럼 첫 내려가기와 잎 정지 탐색이 한도에 닿는 경우가 여기에 들어갑니다.

### 7.9 성향 선택

- 후보: 최선이 아닌 루트 자식 c 가운데 `visits(c) ≥ max(MCTS_STYLE_MIN_VISITS(8), maxvisits × 250 / 1000)`이고 `report_cp(cp_c) ≥ report_cp(cp_best) − 후보 폭`인 것. 점수는 `report_cp(cp_c)`(두면 바로 규칙상 무승부가 되는 수는 `cp_c` 그대로, 7.8절), 수순은 c에서 시작하는 PV입니다(보고하는 눈금에서 창을 봅니다, 7.8절). 보고 점수가 둔 수의 보고 점수와 같은 눈금이므로 계약의 창 규칙이 그대로 성립합니다. 창을 보고 눈금에서 보므로, 환산표를 넣기 전과 비교하면 성향 선수의 후보가 달라질 수 있습니다. 표의 기울기가 0 근처에서 약 0.4, 30~500센티폰에서 1.3~2.5라 대부분의 점수에서 원래 눈금으로는 창이 좁아집니다. 결정 메모 5 (a)는 멘탈 흔들림과 성향 끄기 문턱에서만 수가 달라질 수 있다고 적었으므로, 이 변화는 메모가 적은 범위 밖입니다(2026-11-30 검토에서 확인해 사용자에게 알림). 사용자 결정(2026-12-01): 보고 눈금 그대로. 창은 지금처럼 보고 점수 눈금(결정 5 (a)의 환산표를 거친 값)에서 보고, 원래 눈금으로 되돌리지 않습니다. 성향 0인 표준 선수는 후보를 쓰지 않으므로 환율과 가문 균형 측정에는 영향이 없습니다.
- 끄기: `|report_cp(cp_best)| > 200`(score), 메이트나 증명된 값(mate), 합법수 하나(forced), 플레이아웃이 `MCTS_STYLE_MIN_PLAYOUTS(64)` 미만(depth).
- `style` 줄의 `depth`는 PV 길이입니다. `stylenodes`는 0입니다.
- 명세: 성향 > 후보 고르기의 MCTS 문장(2026-11-30, 원본 rev 94)이 7.8절의 최선 규칙(최다 방문의 1/4)과 이 절의 후보 규칙(방문 8, 후보 폭)을 적습니다. 플레이아웃 64개 하한은 명세에 적지 않은 설계 값입니다.

### 7.10 노드

세는 법은 둘 가운데 하나이고, 환율 곡선을 재기 전에 사용자가 정합니다(15절 질문 7). 둘 다 구현하고 상수 `MCTS_COUNT_RULE`로 고릅니다. 결정 전 초기값은 (A)입니다. 2026-11-30 사용자 결정 3으로 (A)로 정했고, 명세의 노드 문장에도 적었습니다(`reports/m3-decisions.md`).

| 안 | 트리 안에서 세는 것 | 플레이아웃 하나의 내려가기 비용 |
|---|---|---|
| (A) `Rewalk` | 공통 조상(E의 부모 이하)에서 E까지 다시 둔 수 모두 | 평균 몇 노드(직전 경로와 갈라지는 깊이에 따라) |
| (B) `LeafOnly` | E에 들어간 수 하나만. 경로 위의 다른 포지션은 이미 들어간 포지션이라 다시 세지 않음 | 정확히 1노드 |

```
nodes = walknodes + (잎 정지 탐색 노드) + verifynodes
```

- `walknodes`는 세는 법에 따른 내려가기 노드입니다(새로 들어간 잎 포지션 포함). (B)에서는 `walknodes = 끝난 플레이아웃 수 + 버린 플레이아웃 수`입니다.
- `verifynodes`는 팩의 검증 탐색과 루트 미리 검증이 쓴 노드 전부입니다(그 안의 정지 탐색 포함).
- `qnodes`는 다른 가문과 같이 모든 정지 탐색 노드입니다. 그래서 팩이 없으면 `nodes = walknodes + qnodes`이고, 팩이 있으면 `qnodes`의 일부가 `verifynodes`에도 들어 있습니다.
- 두 안 모두 플레이아웃마다 1노드 이상이므로 7.4절의 멈춤 확인이 성립합니다. (B)에서 보드는 (A)와 똑같이 옮기고 세기만 다릅니다.

`info string playouts=<n> treenodes=<Node 수> walknodes=<n> treebytes=<tree_bytes> treefull=<0|1>`를 내고, 팩이면 `verifynodes=<n> rootverify=<마친 미리 검증 깊이, 없으면 0>` 줄을 더합니다. MCTS는 잎 정지 탐색 노드를 따로 세어 두고, 테스트가 위 식이 정확히 맞는지 확인합니다.

### 7.11 멈춤

| `stop` | 때 |
|---|---|
| `nodes` | 노드 한도(보드를 옮기거나 잎을 계산하는 도중이면 그 플레이아웃을 버림) |
| `depth` | 루트가 증명됨, 루트에서 고를 자식이 없음(가득 찬 트리에서 닫힘), 또는 `go depth d`의 플레이아웃 수 `1u64 << min(d + 3, 24)`에 닿음 |
| `budget` | 합법수 하나라 `Budget.soft` 뒤에 새 플레이아웃을 시작하지 않음 |
| `time`, `stop` | 벽시계, UCI `stop`(1,024노드마다 확인. 플레이아웃마다 1노드 이상이므로 확인이 늦어지지 않음) |

노드 한도가 있는 탐색에서는 `go depth`의 기본값(100)이 상한 2^24에 걸려 사실상 노드 한도만 작용합니다. 상한은 `1u64 << min(d + 3, 24)`로 계산합니다. `1 << 103`처럼 쓰면 넘침 검사가 켜진 릴리스 빌드에서 노드 한도가 있는 모든 탐색이 패닉합니다(4.2절).

### 7.12 능력치

| 능력치 | MCTS에서 바뀌는 것 |
|---|---|
| 계산력 | 예산 배율(실행기) |
| 시야 | 탐색 폭: 점진적 확장의 기본 수와 기울기(7.5절) |
| 집중력 | 잎 정지 탐색의 평가값 잡음, 마지막 고르기의 루트 잡음 |
| 멘탈 | 흔들릴 때 더하는 잡음 |
| 오프닝 지식 | 오프닝 지식 수 |
| 엔드게임 지식, 포지션 감각 | `EvalParams`(알파베타와 같은 평가) |
| 기억력 | 트리 Node 한도(`node_cap`, 7.3절), 잎 캐시 크기, 팩 검증 탐색의 전치표와 히스토리 크기 |
| 성실도 | 쓰지 않음 |

### 7.13 성향

평가 가중치는 잎 평가에 작용하고(선수의 색으로 고정), 루트 성향 선택은 7.9절입니다.

### 7.14 가문 팩

명세: "가지를 넓힐 때 얕은 알파베타로 검증해 전술 실수를 거른다."

- **검증:** 트리 깊이 p인 포지션에서 새 Stub을 처음 들어갈 때, 검증 깊이 d = `VERIFY_DEPTH[L](p)`가 1 이상이면 잎 값을 정지 탐색 대신 `negamax_here(d, p, −INFINITY, INFINITY)`(알파베타 보통 탐색, `PackFeatures::NONE`)로 매깁니다. 그 값이 같은 부모의 방문한 자식 가운데 최선의 V보다 `MCTS_VERIFY_PRUNE_Q`(225,000, 0 근처에서 약 100센티폰) 넘게 낮으면 `refuted`로 표시합니다.
- **루트 미리 검증:** 첫 플레이아웃 전에, 루트 자식 전부를 Stub 순서로 루트 깊이 1, 2, ..., `ROOT_VERIFY_DEPTH[L]`의 차례로 읽는 반복 심화입니다(깊이 k의 한 차례: 루트 자식마다 들어가 `negamax_here(k − 1, 1, −INFINITY, INFINITY)`, k = 1이면 그 자식의 정지 탐색).
  - **몫:** 노드 한도가 있는 탐색에서 미리 검증의 상한은 `hard × MCTS_ROOT_VERIFY_SHARE(250) / 1000`입니다(`set_node_limit`으로 걸었다가 끝나면 `hard`로 되돌림). 노드 한도가 없으면 몫 없이 `ROOT_VERIFY_DEPTH`까지 읽습니다.
  - **멈춤:** 몫에 닿아 끝나지 못한 차례는 버립니다. 마지막으로 끝난 차례의 값을 루트 자식마다 방문 1의 값으로 넣습니다(그 자식의 Node를 Expanded로 만들고 `leaf_q`도 그 값). 끝난 차례가 없으면 아무것도 넣지 않고 보통 플레이아웃으로 시작합니다. 전체 한도(`hard`)가 미리 검증 안에서 닿는 일은 없습니다(몫 ≤ `hard`).
  - **남은 노드:** 플레이아웃이 나머지를 모두 씁니다(3.5절). 그래서 팩 3단계에서도 플레이아웃 몫은 허용량의 3/4 이상이고, MCTS가 깊이 4 알파베타 루트 탐색으로 바뀌지 않습니다(14절 위험 8).
  - 루트 자식에 들어간 노드도 `verifynodes`로 셉니다. `rootverify`는 마지막으로 끝난 차례의 깊이입니다.

| 단계 | 트리 깊이별 검증 깊이 | 루트 미리 검증 |
|---|---|---|
| 1 | p ≤ 2: 1 | 2 |
| 2 | p ≤ 2: 2, p ≤ 6: 1 | 3 |
| 3 | p ≤ 1: 3, p ≤ 4: 2, 나머지: 1 | 4 |

- 검증 노드는 모두 세고 `verifynodes`에 따로 적습니다. 섞는 비율은 팩에서도 바꾸지 않습니다.
- 트리 안의 검증도 몫이 없으면 팩 3단계에서 큰 몫을 쓸 수 있습니다. 그래서 1,024노드마다 트리 안 검증 노드가 그 수에서 쓴 노드의 `MCTS_VERIFY_SHARE_CAP`(500‰)을 넘었는지 보고, 넘었으면 그 수가 끝날 때까지 모든 검증 깊이를 1 낮춥니다(한 번만, 노드 수로만 판단하므로 결정적). **구현에서는 확인할 때마다 넘었으면 한 수씩 더 낮춥니다(최대 3수, 7.18절).** 한 번만 낮추면 팩 3단계의 트리 안 검증이 노드의 약 75%를 써서 7.16절의 시험(플레이아웃 64개 이상)을 통과하지 못했습니다.

### 7.15 재능

알파베타와 같습니다(5.9절). 멘탈의 "직전 자기 평가"는 MCTS가 보고한 센티폰 점수입니다.

### 7.16 테스트

- 눈금: `cp_to_q`가 −`EVAL_LIMIT`..=`EVAL_LIMIT`에서 순증가하고 홀함수이며 `cp_to_q(0) = 0`, `cp_to_q(EVAL_LIMIT) = Q_MAX`. `q_to_cp(cp_to_q(cp)) = cp`가 그 범위 전체에서 정확한지. `q_to_cp`가 [−Q_MAX, Q_MAX]의 모든 값에서 단조인지(무작위 10만 개와 경계값). `isqrt`가 0~2^42에서 정확한지(무작위와 경계값), `sqrt_fp`가 0~2^24에서 단조인지. 소스의 표가 `gen_mcts_tables.py --check`와 같은지.
- **이기는 종반 마무리(2026-11-30 결정 8로 다시 정함):** 판정은 리그 판정 아래에서 봅니다. `tools/m3_convert.py`가 리그 실행기(노드 시계 B, 리그 판정, 필요할 때만 부르는 심판)로, 표준 MCTS 선수(오프닝 지식 1)를 그 배율(잠정 환율)로 이기는 쪽에 두고 표준 알파베타(1배)와 둡니다. (1) 퀸 대 킹과 룩 대 킹 각 10포지션(`reports/m3-mcts.md` 부록, 도구에 고정): 20개 모두 이겨야 합니다(메이트 또는 기권 판정). (2) 실제 대국에서 뽑은 심판 평가 +2~+5폰의 이긴 종반 40포지션(`data/m3-convert-endings.json`): 마무리율(이긴 판 비율)이 같은 포지션을 둔 표준 알파베타 1배와 비슷해야 합니다. 판정 없이 끝까지 두는 20포지션 메이트(수당 20,000노드, `m3_engine_checks.py --only convert`, `cargo test`의 퀸 대 킹 2포지션)는 진단값으로 남깁니다.
- 고르기: 같은 점수에서 Stub 순서가 앞인 자식, 방문 0인 자식의 FPU, ProvenWin 즉시 고르기, ProvenLoss와 `refuted` 피하기, 연 자식이 모두 ProvenLoss일 때 다음 Stub을 여는지, 모두 열고 모두 ProvenLoss면 증명되는지.
- 확장: `opened_target`이 시야와 방문 수에 단조인지.
- 섞기: 비율 1000이면 V = 평균, 0이면 최소최대인지(작은 손 트리). `MCTS_MIX_AVG_PERMILLE ≥ 300`.
- 노드: 7.10절의 식(팩이 없으면 `nodes = walknodes + qnodes`), 두 세는 법 각각에서. `go nodes N`에서 정확히 N(트리가 끝나지 않으면), 트리가 작으면 일찍 끝남. `Node` 수 ≤ 노드 수 + 1.
- **플레이아웃마다 1노드 이상:** 반복 무승부를 고를 수 있는 포지션, 바로 메이트하는 수가 있는 포지션(루트 자식이 아닌 깊이에), 지는 쪽의 수가 모두 메이트당하는 포지션에서 `walknodes ≥ playouts`이고 쓴 노드가 정확히 N인지(N = 1, 2, 3, 50, 5,000).
- **작은 한도:** `go nodes 0`, `1`, `2`, `5`에서 합법 `bestmove`, PV의 첫 수 = `bestmove`, 대체 수 규칙(7.8절), `internal error` 없음.
- **멈춤:** `go infinite` 뒤 100밀리초에 `stop`을 보내면 200밀리초 안에 `bestmove`, `go movetime 200`이 400밀리초 안에 끝나는지(벽시계 테스트라 여유를 크게 둠). `go depth 100`과 `go nodes 1000`이 패닉 없이 끝나는지(플레이아웃 상한 식).
- **메모리 한도:** `Hash=1`에서 `go nodes 2000000`이 정확히 2,000,000노드를 쓰고 `treebytes ≤ 4MiB`, `treefull=1`인지. 가득 찬 뒤에도 결정적인지(두 번 같은 출력). 기억력 1과 20의 `treenodes`가 `node_cap`을 넘지 않는지. `m3_engine_checks.py --only memory`는 `Hash=16`에서 `go nodes 20000000`을 돌려 프로세스의 최대 메모리(`/proc/<pid>/status`의 `VmHWM`)가 64 + 16 + 16 + 32(여유) MiB 이하인지 봅니다(리눅스에서만).
- 보드 옮기기: 플레이아웃마다 `pos().key()`가 경로 끝 포지션의 해시와 같은지(디버그 확인).
- 메이트: 1수·2수 메이트를 증명하고 `score mate`를 보고하는지, 메이트당하는 포지션에서 메이트를 보고하는지, 스테일메이트를 피하는지.
- 결정성: 같은 입력이면 같은 출력. `Hash`가 잎 캐시와 트리 한도보다 크면 결과 무관.
- 잎 캐시의 색: 한 프로세스에서 `ucinewgame` 없이 같은 포지션을 백 선수와 흑 선수로 번갈아 탐색해도, 각 색의 출력이 그 색만 탐색한 프로세스의 출력과 같은지.
- 판 이어짐(7.17절의 이어 쓰기를 켠 빌드와 끈 빌드 모두): 기보가 이어지지 않는 포지션(짧아짐, 다른 수)에서 패닉과 `internal error`가 없고, 이어 쓰기를 켠 빌드의 출력이 그 포지션을 `ucinewgame` 뒤 처음 탐색한 출력과 같은지(트리를 버렸으므로).
- 팩: 한 수 앞의 전술(기물을 그냥 내주는 수)을 팩 1이 `refuted`로 거르는 포지션. 팩 3단계, 중반 5포지션, `go nodes 40000`에서 루트 미리 검증 노드가 10,000 이하이고 플레이아웃이 64 이상인지. 몫에 닿아 버린 차례가 있을 때 `rootverify`가 마지막으로 끝난 깊이인지.
- 공통 묶음(11.1절).

### 7.17 강도 손잡이와 판정 대국

MCTS가 같은 노드의 알파베타보다 크게 약할 수 있으므로(14절 위험 1), 명세가 허용하는 범위의 손잡이를 처음부터 넣어 둡니다. 모두 상수이고 초기값은 아래와 같습니다. 바꾸면 이 표를 고칩니다.

| 손잡이 | 초기값 | 내용 |
|---|---|---|
| `MCTS_COUNT_RULE` | (A) `Rewalk` | 7.10절. 2026-11-30 사용자 결정 3으로 (A)로 정했습니다. (B) `LeafOnly`는 선별용 빌드의 손잡이로만 남깁니다 |
| `MCTS_TREE_REUSE` | 끔 | **트리 이어 쓰기.** 새 루트가 직전 루트에서 (내가 둔 수, 상대의 응수)로 간 손자 포지션이면 그 아래 부분 트리를 남기고 나머지를 버립니다. 판 이어짐(`common::track`)이 깨지면, 또는 그 손자가 트리에 없으면 모두 버립니다. 남긴 부분 트리는 깊이 우선, Stub 순서로 새 `Vec`에 옮겨 담습니다(결정적). 남긴 방문은 이번 수의 노드로 세지 않습니다(전치표에 남은 값과 같은 성질). 메모리 한도는 남긴 것까지 셉니다. 오프닝 지식 수 뒤에는 직전 트리가 두 수 전 것이라 이어지지 않아 버립니다. `ucinewgame`과 옵션·프로필 변경에 지웁니다. 루트 미리 검증은 방문 0인 루트 자식에만 값을 넣습니다 |
| `MCTS_EXPAND_EVAL` | 끔 | **펼칠 때 자식 평가.** 포지션 L을 펼칠 때(보드가 L에 있을 때) 처음 여는 자식들(`opened_target(1)`개, 시야 10에서 4개)에 한 번씩 들어가(노드 하나씩 셈, `walknodes`에 넣음) 정적 평가를 매기고, 그 값을 FPU 대신 방문 0인 그 자식의 초기값으로 씁니다. 나중에 여는 자식은 FPU입니다. 정지 탐색은 하지 않습니다(잡는 수는 교환 계산을 더함). 값은 Stub 옆의 `init_q` 배열에 두고, 켰을 때만 회계에 Stub당 4바이트를 더합니다 |
| `MCTS_MIX_AVG_PERMILLE` | 500 | 7.7절. 300 아래 금지 |
| `MCTS_C_PUCT`, `MCTS_FPU_REDUCTION` | 1,000,000, 120,000 | 7.5절 |
| `PW_BASE8`, `PW_SLOPE8` | 7.5절 표 | 확장 폭 |
| 사전 확률 가중치 | 7.6절 | `PRIOR_RANK_W`, `raw`의 가산점 |

판정 대국의 절차와 멈춤 규칙은 13절 4단계에 있습니다.

**선별용 빌드(2026-11-30, `reports/m3-decisions.md` 14절 2단계).** 상수를 고치고 다시 빌드하지 않고 손잡이를 견주려고, cargo 기능 `tuning`으로 빌드한 엔진에만 숨은 UCI 옵션 `Tune`이 있습니다(`engine/src/tuning.rs`). 리그용 빌드에는 옵션도 저장소도 없고 상수를 그대로 씁니다. `setoption name Tune value <설정...>`은 모든 손잡이를 리그 값으로 되돌린 뒤 주어진 것만 바꾸고(`default`면 되돌리기만), 잘못된 값이 하나라도 있으면 아무것도 바꾸지 않고 `info string setoption Tune: ...`으로 알립니다. 받은 상태는 `info string tune <설정>`으로 되돌려 줍니다. 설정은 `이름=값`, 팩 단계별 손잡이는 `이름=a,b,c,d`나 `이름[i]=값`입니다. `help`면 목록을 냅니다. `examples/abmatch`에서는 `--tune 이름=값`(두 선수 공통, `--mcts KEY=VALUE`는 `--tune mcts.KEY=VALUE`의 줄임)입니다.

| 손잡이 | 리그 값 | 상수 |
|---|---|---|
| `mcts.count`, `mcts.reuse`, `mcts.expand`, `mcts.mix`, `mcts.cpuct`, `mcts.fpu` | (A), 끔, 끔, 500, 1,000,000, 120,000 | 위 표 |
| `mcts.treemult` | 8 | `MCTS_TREE_NODES_PER_ENTRY`(트리 한도 = 기억 칸 × 이 값, 결정 9) |
| `mcts.rootshare`, `mcts.sharecap`, `mcts.rootdepth` | 250, 500, 0,2,3,4 | 팩: `MCTS_ROOT_VERIFY_SHARE`, `MCTS_VERIFY_SHARE_CAP`, `ROOT_VERIFY_DEPTH`(결정 10) |
| `knowledge.order_depth` | 1 | 팩 0·1단계의 `KN_ORDER_MIN_DEPTH`(결정 6 전 2) |
| `knowledge.order_nodes` | `all`(0) | `KN_ORDER_NODES`(`pvall`이 1) |
| `knowledge.stages`, `knowledge.stages_deep` | 3, 1 | 팩 0·1단계의 `KN_ORDER_STAGES`(깊이 1)와 `KN_ORDER_STAGES_DEEP`(깊이 2 이상): 3 단계 정렬, 2 잡는 수 단계를 뺌((b2)), 1 모든 수를 먼저 평가하고 전치표 수만 앞에 둠((b3)). 결정 6 전에는 둘 다 3이었고 손잡이 하나(`stages`)가 모든 깊이에 걸렸습니다. 팩 2·3단계는 손잡이와 상관없이 3 |
| `planner.eval_permille`, `planner.root_bonus`, `planner.plan_order` | 3000, 50, 켬 | `PLAN_EVAL_PERMILLE`, `PLAN_ROOT_BONUS_CP`, 계획 수 정렬(`SCORE_PLAN`)(결정 7. 그 전에는 1000, 20) |
| `planner.min_suit`, `planner.keep_bonus`, `planner.period` | 20, 25, 4,4,4,2 | `PLAN_MIN_SUIT`, `PLAN_KEEP_BONUS`, `PLAN_PERIOD` |
| `planner.ban`, `planner.wrong_margin`, `planner.check_share` | 1, 0,60,50,40, 0,125,125,125 | 팩: `PLAN_BAN_MOVES`, `PLAN_WRONG_MARGIN_CP`, `PLAN_CHECK_SHARE_PERMILLE`(결정 11. 검사 몫은 2026-12-01 전에는 0,250,250,333). 팩의 편향 한계(`PLAN_MAX_BIAS_CP`)는 계획 비중과 루트 가산점을 따라감 |
| `planner.narrow` | 켬 | 팩: 계획이 B의 결정에 끼어든 수에서만 검사(`PLAN_CHECK_NARROW`, 결정 11 (b)). 끄면 계획이 있는 모든 수를 검사(처음 설계) |
| `human.bare_king` | 켬 | 5.2절의 맨 킹 항목 |
| `mcts.leafwin` | 100 | `MCTS_LEAF_WINDOW_CP`: 재설계 안 W(채택, 7.19절). 잎 탐색의 창을 부모 값 ± 이 폭(센티폰)으로 둠. 0이면 창 전체(재설계 전) |
| `mcts.prior` | 1 | `MCTS_PRIOR_RULE`: 재설계 안 P(채택). 0은 재설계 전, 1은 조용한 수의 사전 확률 점수에 인간형 싼 점수의 위협·피하기·교환 손실 항을 더함(7.6절), 2는 1에서 체크하는 수의 교환 손실을 빼지 않음(선별에서 떨어짐) |
| `mcts.qprior` | 0 | `MCTS_QPRIOR_CHILDREN`: 안 P의 다른 꼴. 새 포지션의 앞 n개 자식(원래 사전 확률 순)에 들어가 정지 탐색 값으로 순위를 다시 매김(노드로 셈). `mcts.expand`와 함께면 그 값을 자식의 초기값으로 씀 |
| `mcts.leafsee` | 끔 | `MCTS_LEAF_SEE`: 재설계 안 C. 잎의 정지 탐색에서 교환 계산으로 손해 보는 잡는 수를 건너뜀(체크를 받은 포지션 제외) |
| `mcts.leafdepth`, `mcts.leafply` | 0, 끔 | `MCTS_LEAF_DEPTH`, `MCTS_LEAF_PLY`: 재설계 안 R1. 새 잎을 알파베타 탐색(`negamax_here`, 시야 한도 적용) 깊이 n으로, 또는 모든 합법수를 사전 확률 순으로 한 수씩 둔 뒤 정지 탐색하는 한 수 탐색으로 매김(`leafply`는 `leafsee`를 따름) |
| `mcts.widen` | 1000 | `MCTS_WIDEN_PERMILLE`: 점진적 확장 폭(시야의 폭에 곱하는 천분율) |
| `mcts.bareking` | 켬 | `MCTS_PRIOR_BARE_KING`: 결정 8(채택). 규칙 4를 아는 선수의 조용한 수 사전 확률에 맨 킹 항목(5.2절)을 더함 |
| `mcts.report` | 켬 | `MCTS_REPORT_TABLE`: 결정 5 (a). 보고 점수를 심판 눈금 환산표로 바꿈(7.8절). 표를 맞출 때만 끔 |

- 손잡이는 프로세스 전체에 걸립니다. 실행기에서는 엔진 프로세스 하나가 선수 하나이므로 그 선수만 바뀝니다. `abmatch`에서는 두 선수가 함께 받지만, 한 가문의 손잡이는 다른 가문에 닿지 않습니다.
- 손잡이를 하나도 바꾸지 않은 선별 빌드는 리그용 빌드와 똑같이 둡니다. `tools/m3_screen.py --check-build`가 다섯 가문(팩 0과 2)의 답을 견줍니다.
- 선별 대국은 `tools/m3_screen.py`(12.4절)입니다. 리그 실행기로 리그 판정과 심판을 그대로 씁니다.

### 7.18 구현 기록 (4단계)

4단계에서 만든 곳과 설계와 다르게 하거나 구체화한 점입니다. 구현과 점검 결과는 `reports/m3-mcts.md`에 있습니다.

| 부품 | 곳 |
|---|---|
| `Stub`, `Node`, `State`, `Tree`(개수로 센 메모리 한도, 저장 규칙 `Store`, 이어 쓰기의 `keep_subtree`) | `engine/src/family/mcts/tree.rs` |
| 점진적 확장 `Widening`, PUCT 상수 `Puct`, 자식 고르기 `choose`(규칙 1~6) | `engine/src/family/mcts/select.rs` |
| 사전 확률(`raw_prior`, `PRIOR_RANK_W`, `priors`) | `engine/src/family/mcts/prior.rs` |
| 규칙으로 끝난 포지션(`by_rules`), 잎 캐시 `LeafCache` | `engine/src/family/mcts/leaf.rs` |
| 팩 상수와 검증 깊이표(`verify_depth`, `ROOT_VERIFY_DEPTH`) | `engine/src/family/mcts/pack.rs` |
| 한 탐색 `Run`: 플레이아웃(고르기, 보드 옮기기, 잎, 올리기), 루트 미리 검증, 루트 판단(`decide`), 수순, 성향 후보, `RunStats` | `engine/src/family/mcts/search.rs` |
| `MctsCore`(`FamilyCore`), `Mcts`(`Family`), 손잡이 상수와 `MctsConfig`, `mcts_params`, 개발용 `tuning` | `engine/src/family/mcts/mod.rs` |
| 단위 테스트, 통합 테스트 | `engine/src/family/mcts/tests.rs`, `engine/tests/mcts.rs` |

알파베타 탐색기(`alphabeta/search.rs`)에는 끼워 쓰는 탐색기의 `pub(crate)` 메서드 세 개만 더했습니다: `walk`(노드를 세지 않고 수 두기, 세는 법 (B)), `report_info`(중간 `info` 줄), `resume_after_node_limit`(루트 미리 검증의 몫에 닿아 생긴 멈춤만 풂). 알파베타가 지나는 코드는 그대로이고, 임시 지문 도구의 대조(49개 세션, 33,888줄)에서 다른 줄은 0개입니다. `examples/abmatch.rs`에는 `--no-swap`, `--print-games`, `--mcts KEY=VALUE`(tuning 빌드)를 더했습니다.

**설계와 다르게 하거나 구체화한 점.**

- **트리 안 검증 몫(7.14절).** 확인(1,024노드마다)할 때마다 트리 안 검증 노드가 그 수 노드의 500‰을 넘었으면 모든 검증 깊이를 한 수 더 낮춥니다(`MCTS_VERIFY_MAX_LOWER` = 3, 다시 올리지 않음). 설계의 "한 번만"으로는 팩 3단계, 수당 40,000노드에서 트리 안 검증이 약 75%를 쓰고, 보통 중반 5포지션 가운데 2개가 플레이아웃 29개, 85개였습니다. 바꾼 뒤에는 137~675개이고 트리 안 검증은 31~40%입니다. Kiwipete처럼 잡는 수가 많은 포지션은 루트 미리 검증이 몫(1/4) 안에서 깊이 1 차례도 끝내지 못합니다(`rootverify=0`).
- **잎 캐시는 색마다 칸을 따로 둡니다.** 색마다 `table_entries(기억력, B, Hash)`칸이고 두 색 합쳐 `Hash` 이하입니다. 열쇠에 색을 넣기만 하면 다른 색의 저장이 이 색의 칸을 덮어써서, 7.16절의 "각 색의 출력이 그 색만 탐색한 프로세스의 출력과 같은지"가 정확히 성립하지 않습니다.
- **수순은 증명된 포지션에서 증명한 수를 따라갑니다.** 메이트를 증명한 수는 방문이 1인 경우가 많아 "방문 2 이상" 규칙으로는 수순이 끊깁니다. 이기는 쪽은 가장 짧은 메이트, 지는 쪽은 가장 긴 버팀을 따라가므로 `mate n`이면 수순이 2n − 1수입니다.
- **대체 수.** 방문한 루트 자식이 모두 증명된 패배이고 아직 들어가지 않은 루트 수가 남았으면, 없는 메이트를 보고하지 않도록 들어가지 않은 첫 수를 루트 정적 평가로 둡니다(`style=off reason=depth`). 루트 자식이 모두 증명된 패배이면 가장 긴 메이트를 버티는 수입니다.
- **성향 선택을 끄는 순서.** 합법수 하나(`forced`), 대체 수(`depth`), 메이트(`mate`), 점수(`score`), 플레이아웃 64개 미만(`depth`)의 차례입니다.
- **검증 깊이표의 p**는 새 자식이 달린 포지션의 트리 깊이입니다. 검증 탐색은 선수의 시야 한도(`QuietLimit::for_vision`)와 킬러 수를 씁니다. 팩이 없으면 검증 표를 가장 작은 크기로 둡니다(쓰지 않음).
- **사전 확률.** 승급하며 잡는 수는 잡는 수의 값과 1600 가운데 큰 쪽입니다. 언더 승급은 잡든 아니든 0입니다.
- **루트 미리 검증이 넣는 루트 자식**은 루트에서 포지션 복사본에 수를 두어(노드 아님) 규칙으로 끝났는지 보고 Stub을 만듭니다. 그 자식들의 Stub에는 `MCTS_EXPAND_EVAL`의 초기값이 없습니다(FPU).
- **버린 플레이아웃**은 노드를 하나 이상 쓴 것만 셉니다. 그래서 세는 법 (B)에서 `walknodes = 끝난 플레이아웃 + 버린 플레이아웃`이 정확히 성립합니다(`MCTS_EXPAND_EVAL`을 켜면 펼칠 때 들어간 노드가 더해져 성립하지 않습니다).
- **합법수 하나의 무른 한도**는 첫 플레이아웃 뒤부터 봅니다(알파베타가 깊이 1은 늘 읽는 것과 같은 뜻). 벽시계 탐색은 1,024노드마다 무른 마감을 봅니다.
- **이어 쓰기(`MCTS_TREE_REUSE`, 끔).** 남긴 트리의 FULL Stub은 다시 들어갈 수 있게 NONE으로 되돌립니다. `go searchmoves`가 있으면 이어 쓰지 않습니다. 오프닝 지식 수가 끼면 버립니다. 판 이어짐(`GameTrack`)은 이어 쓰기와 상관없이 매 수(오프닝 지식 수 포함) 기록합니다.
- **증명된 루트에서 멈춤(설계 그대로).** 처음 증명한 메이트를 두므로 더 짧은 메이트가 있을 수 있습니다(보고한 메이트보다 짧게 보고하는 일은 없음). 무승부는 증명하지 않으므로 킹 대 킹도 노드 한도까지 읽습니다.

**판정 대국(13절)과 점검.** 정식 판정 대국 대신 오케스트레이터가 정한 작은 점검을 했습니다(수당 고정 노드 `go nodes`, `abmatch`, 95% 구간). 표준 MCTS 대 표준 알파베타, 수당 20,000노드 100판: 득점률 5.5%, −494 Elo [−703, −396]. MCTS 4배(80,000노드) 대 알파베타 20,000노드 30판: 15.0%, −301 [−530, −186]. 팩 2단계 대 팩 없음 50판: 49.0%, −7 [−86, +71]. 4배 득점률 15%는 13절 표의 "9~30%: 손잡이를 먼저 맞춤" 칸이지만, 노드 시계 B = 2,000의 40판 절차가 아니고 판 수도 적어 판정으로 쓰지 않습니다. 세는 법 (A)에서 트리를 내려가며 둔 수는 수당 20,000노드 중반에서 노드의 약 8%(플레이아웃당 2.4노드)이고 나머지는 거의 잎의 정지 탐색(플레이아웃당 약 26노드)이므로, (B)로 바꿔도 플레이아웃은 5%쯤 늘 뿐입니다. 7.16절의 이기는 종반 마무리는 퀸 대 킹 9/10, 룩 대 킹 3/10이라 판정(20개 모두)에 못 미칩니다. 손잡이(7.17절)를 하나씩 바꿔도 20개 가운데 4~13개였습니다. `cargo test`에는 퀸 대 킹 2포지션만 넣고 룩 대 킹은 무시(`#[ignore]`) 시험으로 남겼습니다.

### 7.19 재설계 (2026-11-30, 결정 3·4·5·8·9·10)

`reports/m3-decisions.md` 4절의 절차(1층 K·W·P를 하나씩, 이어서 쌓아서 선별하고, 모자라면 2층 C·R1)대로 선별했습니다. 조건은 MCTS 4배 대 표준 알파베타 1배, B 30,000 노드 시계, 리그 판정, 안마다 80판, 후보에 40판을 더한 120판입니다(`tools/m3_screen.py`). 결과는 `reports/m3-mcts.md` 11절에 있습니다.

| 안 | 120판 득점률(80판) | 판단 |
|---|---|---|
| 재설계 전 | (8.8%) | −407 Elo |
| K: 섞는 비율 300, 탐험·FPU 절반과 두 배, 이어 쓰기, 펼칠 때 자식 평가 | (5.6~14.4%) | 모두 기준과의 차가 0을 걸침 |
| W: 창 100 / 200 | (20.6% / 11.9%) | 플레이아웃 1.5~3.5배 |
| P: 규칙 1 | 38.3% | 기준 미달 |
| **P + W(100)** | **47.9%** (−14 Elo [−66, +36]). 환산표를 넣은 최종 빌드 120판 48.8%(−9 [−60, +42]) | **채택**(기준 40%, 목표 45%를 넘는 가장 작은 변경) |
| P + W(50) | 42.9% | 기준은 넘지만 W(100)보다 낮음 |
| P + W + FPU 60,000 (+ 탐험 두 배) | 49.2% (55.0%) | 변경이 더 큼. 탐험 두 배까지 쌓은 안은 수 일치율 판정식에서 실패 |
| P 규칙 2 + W | 27.5% | 떨어짐 |

- **채택한 것:** `MCTS_PRIOR_RULE = 1`(7.6절 사전 확률), `MCTS_LEAF_WINDOW_CP = 100`(7.6절 잎 값), `MCTS_PRIOR_BARE_KING = true`(결정 8), `MCTS_REPORT_TABLE = true`와 맞춘 표(결정 5 (a), 7.8절). 섞는 비율, 탐험·FPU 상수, 트리 한도 배수는 그대로입니다. 2층(C, R1)은 쓰지 않았으므로 명세 L33·L128·L226·L220은 그대로이고, 손잡이(`mcts.leafsee`, `mcts.leafdepth`, `mcts.leafply`, `mcts.qprior`)로만 남깁니다.
- **가문 구별(싸게 본 값):** 최종 빌드의 알파베타와의 수 일치율 0.453, 두 가문의 0.5배 대 2배 일치율 가운데 낮은 쪽 0.620(알파베타), 여유 +0.167로 통과입니다. 재설계 전은 0.313이었습니다.
- **마무리(결정 8):** 리그 판정 아래 퀸 대 킹·룩 대 킹 20/20 이김, 이긴 종반 40개 마무리율 85%(알파베타 1배 95%, 짝지은 차이는 유의하지 않음). 판정 없는 진단값은 퀸 대 킹 12/12, 룩 대 킹 7/12입니다.
- **기억력(결정 9):** 4배에서 기억력 1 대 20이 −370 Elo [−467, −303]라 한도 배수(8)를 그대로 둡니다. 표준 선수는 4배에서도 한도에 닿지 않습니다.
- **팩(결정 10, 알림):** 재설계 뒤 4배에서 팩 1·2·3 대 팩 없음 각 100판이 −31, +7, −53 Elo(모두 0을 걸침, 팩 3은 위쪽 끝 0), 8배 팩 3 대 없음 40판이 +53 [−18, +128]입니다. 팩이 강도를 더한다는 근거가 없어 재능 검증·한계 측정 전에 팩 손잡이를 다시 볼 일로 남깁니다(`reports/m3-mcts.md` 11.9절).

## 8. 계획형 (`planner`)

### 8.1 개요

포지션을 보고 계획 하나를 고른 뒤 몇 수 동안 유지합니다. 탐색은 알파베타이고, 계획의 진척을 평가 항목으로 더하며, 계획에 맞는 수를 수 정렬과 루트 점수에서 우대합니다. 상대의 계획은 보지 않으므로(팩 2단계 전까지) 계획이 틀리면 한 방향으로 밀다가 크게 집니다.

### 8.2 계획 목록

| 번호 | 이름 (`plan=`) | 화면 이름 | 목표 (`plantarget=`) |
|---|---|---|---|
| 0 | `kingside_attack` | 킹사이드 공격 | 상대 킹 칸 `sq:g8` |
| 1 | `queenside_advance` | 퀸사이드 폰 전진 | `wing:q` |
| 2 | `central_break` | 중앙 돌파 | 돌파할 폰의 도착 칸 `sq:d5` |
| 3 | `weak_pawn` | 약한 폰 공략 | 목표 폰 칸 `sq:d6` |
| 4 | `open_file` | 열린 파일 장악 | `file:e` |
| 5 | `trade_down` | 교환 후 엔드게임 | `-` |
| 6 | `outpost` | 전초기지 확보 | 목표 칸 `sq:d5` |
| 7 | `consolidate` | 수비 정비 | 자기 킹 칸 `sq:g1` |
| — | `none` | 계획 없음 | `-` |

화면 이름은 실행기(`league/cec/families.py`)가 갖고, 엔진은 영어 이름만 냅니다.

### 8.3 계획 고르기 (`state.rs`, 평가 쪽 특징은 `eval/plan.rs`)

계획형 쪽 `us`에서 본 특징으로 적합도 S_p를 정수로 계산합니다. 파일과 칸의 같은 값 가르기는 모두 `us` 쪽에서 센 좌표(`rel_sq`, 자기 쪽 좌표)로 해서 색 대칭을 지킵니다.

| 계획 | 성립 조건 | 적합도 S_p |
|---|---|---|
| `kingside_attack` | 상대 킹이 f~h 파일, 자기 퀸이 있음, 단계 ≥ 10 | 40 + 10 × A + 8 × St + max(0, −shelter(상대))/2 − (자기 킹도 f~h이고 상대 퀸이 있으면 15). A = 상대 킹 주변 칸을 공격하는 자기 N·B·R·Q 수, St = 자기 쪽 4번째 줄 이상에 있는 자기 f~h 폰 수 |
| `queenside_advance` | 자기 a~c 폰이 있고, 다수(자기 − 상대 a~c 폰 M ≥ 1)이거나 자기 b폰과 상대 c폰이 있음 | 30 + 25 × max(0, M) + 10 × (자기 쪽 4번째 줄 이상에 있는 자기 a~c 폰) − (상대 킹이 a~c면 20) |
| `central_break` | c~f 파일에서 한 칸 전진으로 상대 폰과 맞닿게 하는 수나 그 파일의 폰 잡기가 L ≥ 1개 | 30 + 20 × min(L, 3) + 15 × max(0, Dv) + (상대 킹이 d·e 파일이고 캐슬링 전이면 20). Dv = 뒷줄을 떠난 자기 작은 기물 − 상대의 |
| `weak_pawn` | 상대 폰 가운데 고립되었거나 뒤처졌고 상대 폰이 지키지 않는 폰이 있음 | 45 + 10 × (그 폰을 공격하는 자기 기물) + 10 × (그 파일이 자기에게 반쯤 열림). 목표는 약점 점수(고립 2, 뒤처짐 1, 반열림 1)가 가장 큰 폰, 같으면 자기 쪽 좌표가 작은 칸 |
| `open_file` | 자기 룩이 있고, 열린 파일이나 자기에게 반쯤 열린 파일이 있음 | 25 + 20 × (자기 룩이 아직 없는 열린 파일 수) + 10 × (자기 룩 수). 목표는 열린 > 반열림, 그다음 중앙에 가까운 파일(파일 번호 f가 0~7일 때 2f − 7의 절댓값이 작은 쪽), 그다음 자기 쪽 좌표가 작은 파일 |
| `trade_down` | 기물 차 D ≥ 150, 또는 D ≥ 0이고 폰 구조 묶음이 30 이상 앞서고 단계 ≤ 16 | 20 + min(120, (D − 100)/4) + 10 × (16 − min(16, 단계))/4 |
| `outpost` | 자기 쪽 4~6번째 줄이고, 자기 폰이 지키고, 상대 폰이 앞으로도 공격할 수 없고, 자기 기물이 없는 칸이 있고, 자기 나이트가 나이트 걸음 2번 안에 있음 | 50 + (c~f 파일이면 10). 목표는 중앙 파일, 더 앞선 줄, 자기 쪽 좌표가 작은 칸 순 |
| `consolidate` | 자기 킹 주변을 공격하는 상대 기물 Aen ≥ 2, 또는 자기 방패 ≤ −20, 또는 D ≤ −150 | 20 + 15 × Aen + max(0, −shelter(자기))/2 + (D ≤ −150이면 20) |

```
선택:  p* = argmax_p ( S_p + (p == 지금 계획 ? PLAN_KEEP_BONUS(25) : 0) + plan_noise_p ),
       성립하고 S_p >= PLAN_MIN_SUIT(20)인 계획 가운데. 같으면 번호가 작은 계획.
       하나도 없으면 none.
plan_noise_p = 2 * noise.eval(pos.key() ^ PLAN_SALT ^ (p * 0x9E37_79B9_7F4A_7C15))
다시 고르는 때:  계획이 none이거나, 고른 뒤 자기 수가 PLAN_PERIOD(4)번 지났거나,
                 지금 계획이 더는 성립하지 않거나 목표가 사라졌을 때(예: 목표 폰이 잡힘)
```

- 적합도는 성향 가중치를 거치지 않은 특징으로 계산합니다(명세의 두 겹을 지킵니다).
- 고르기는 심판이 아닌 모든 자기 수의 시작(`before_move`)에 합니다. 오프닝 지식 수도 포함합니다. 고르기 전에 판 이어짐을 확인합니다(8.7절).

### 8.4 계획 항목 (`eval/plan.rs`)

`PlanEval { plan, target, colour, permille, opp }`가 `EvalExtra::adjust`로 더합니다(3.11절 5). `EvalParams`는 바꾸지 않습니다. 계획형 쪽 `us`에서 본 진척 P(센티폰)를 계산해, 백 기준 값에 `colour`의 부호로 더한 뒤 자릅니다. 기본 평가의 절댓값이 1,000 이상이면 더하지 않습니다. `|P| ≤ PLAN_TERM_CAP(120)`, 가중치 `PLAN_EVAL_PERMILLE`(처음 1000, 결정 7 뒤 3000. 가중치를 곱한 항목은 ±360센티폰까지).

| 계획 | 진척 P |
|---|---|
| `kingside_attack` | 6 × A + 3 × min(10, 자기가 공격하는 상대 킹 주변 칸) + Σ(자기 f~h 폰) 5 × max(0, 줄 − 2) (최대 40) + 8 × (f~h 파일의 자기 룩·퀸) |
| `queenside_advance` | Σ(자기 a~c 폰) 6 × max(0, 줄 − 2) (최대 48) + 20 × (a~c의 자기 통과한 폰) + 4 × (그 폰들 앞 칸을 공격하는 자기 기물, 최대 5) |
| `central_break` | 12 × (상대 폰을 공격하는 c~f의 자기 폰) + 10 × (중앙 네 칸을 공격하는 자기 N·B·R·Q 수) + (Dv > 0이면 6 × 열린 d·e 파일 수) |
| `weak_pawn` | 목표 폰이 있으면 10 × (목표를 공격하는 자기 기물) + 15 × (목표 앞 칸의 자기 기물). 없어졌으면 30 |
| `open_file` | 15 × (목표 파일의 자기 룩) + 10 × (목표 파일의 자기 퀸) + 10 × (목표 파일에 자기 큰 기물 둘) + 15 × (자기 쪽 7번째 줄의 자기 룩) |
| `trade_down` | 4 × (24 − 단계) + (단계 ≤ 8이면 3 × (7 − 자기 킹과 가장 가까운 중앙 칸의 거리)) |
| `outpost` | 25 × (목표 칸의 자기 나이트) + 8 × (목표에서 나이트 걸음 1번 거리의 자기 나이트) + 6 × (목표를 지키는 자기 폰) |
| `consolidate` | 8 × (자기 킹 주변 칸을 공격하는 자기 N·B·Q) + 6 × (자기 방패 칸의 자기 폰) − 8 × Aen |

- 계획 항목은 선수의 색으로 고정되어, 트리의 모든 포지션을 계획형의 눈으로 봅니다(공격성과 같은 방식).
- 같은 탐색 안에서는 계획이 바뀌지 않으므로 포지션의 순수 함수이고, 그 탐색 안에서는 전치표와 어긋나지 않습니다. 전치표는 수 사이에도 남으므로(알파베타와 같음), 계획·목표·상대 계획 가운데 하나라도 바뀐 수에서는 탐색 전에 계획형의 전치표를 비웁니다(8.7절). 그러지 않으면 옛 계획 항목으로 매긴 값이 새 계획의 탐색에서 자르기를 일으킵니다.

### 8.5 탐색 (`planner_negamax`)과 루트

- `negamax`를 그대로 옮기고 수 정렬 한 곳만 다릅니다. 둘 차례가 계획형 쪽인 포지션에서, 계획에 맞는 조용한 수(8.6절의 `fits`)에 `SCORE_PLAN = SCORE_KILLER − 4`를 줍니다(킬러 바로 뒤, 히스토리 앞). 그래서 시야의 조용한 수 한도 안에 계획 수가 남습니다.
- 루트: 계획에 맞는 루트 수에 `PLAN_ROOT_BONUS_CP`(처음 20, 결정 7 뒤 50)를 루트 가산점으로 줍니다(`PlannerTree::root_bonus`, 3.11절). 가산점은 루트 잡음과 같은 자리에서 더하고 메이트 점수에는 붙지 않습니다. 후보 탐색과 성향 선택도 가산점이 든 점수로 합니다.
- **보고하는 점수에는 가산점이 들어 있습니다.** 계획형이 본 점수(가산점 포함)를 그대로 보고하고 직전 자기 평가(멘탈)로도 씁니다. 가산점은 성향 가중치와 같은 계획형의 주관이고(명세: 선수 평가는 성향 가중치와 잡음이 섞인 주관), 최대 50센티폰입니다. 그래서 `bestcp`, 후보 점수, 보고 점수가 모두 한 눈금이고 계약의 창 규칙이 그대로 성립합니다. 처음 설계는 둔 수의 가산점을 보고값에서 뺐는데(`report_adjust`), 그러면 최선과 후보 가운데 한쪽만 계획에 맞을 때 보고 점수가 창에서 최대 20센티폰 벗어났습니다. 그 설계는 버렸습니다.
- 시야, 킬러, 전치표, 널무브, 늦은 수 줄이기는 알파베타와 같습니다. 알파베타 팩 기능은 켜지 않습니다.

### 8.6 계획에 맞는 수 (`fits(plan, target, pos, m) -> bool`)

수를 두지 않고 비트보드로 판단합니다.

| 계획 | 맞는 수 |
|---|---|
| `kingside_attack` | 상대 킹 주변 칸을 공격하는 자기 기물 수를 늘리는 수, 상대 킹 쪽 f~h 폰 전진, f~h 파일이나 자기 쪽 3번째 줄로 가는 룩·퀸, 방패 폰 잡기 |
| `queenside_advance` | a~c 폰 전진, 그 폰들의 앞 칸을 공격하거나 지키게 되는 기물 수 |
| `central_break` | c~f 파일에서 상대 폰과 맞닿게 하거나 맞닿은 폰을 잡는 폰 수, 목표 칸 공격을 늘리는 기물 수 |
| `weak_pawn` | 목표 폰 공격을 늘리는 수, 목표 앞 칸으로 가는 수, 목표 잡기 |
| `open_file` | 목표 파일로 가는 룩·퀸, 그 파일에서 겹치기, 그 파일을 따라 자기 쪽 7번째 줄로 가는 수 |
| `trade_down` | 같은 값 기물 교환(값 차 30 이내, 교환 계산 손해 아님), 같은 값 기물을 새로 겨누는 조용한 수(`style_features().trade > 0`과 같은 판단) |
| `outpost` | 목표 칸으로 가는 나이트, 목표까지 나이트 걸음을 줄이는 나이트, 목표를 지키게 되는 폰 |
| `consolidate` | 자기 킹 주변 칸을 지키는 기물을 늘리는 수, 방패를 낫게 하는 킹 수, 자기 킹 주변을 공격하는 상대 기물을 잡는 수 |

**계획 줄 (관전 화면용):** 심판이 아닌 모든 수(오프닝 지식 수 포함)에서 정확히 이 형식으로 냅니다.

```
info string plan=<이름> plantarget=<목표> planage=<n> planchange=<0|1> planfit=<0|1>
```

- `<이름>`: 8.2절의 이름 또는 `none`.
- `<목표>`: `sq:<칸>`(예: `sq:g8`), `file:<a~h>`, `wing:k`, `wing:q`, `-`.
- `planage`: 이 계획을 고른 수부터 센 자기 수(고른 수에서 0).
- `planchange`: 직전 자기 수의 계획과 다르면 1. 판의 첫 자기 수는 계획이 `none`이 아니면 1. 해설의 "계획 변경" 이벤트가 이 값을 씁니다.
- `planfit`: 실제로 둔 수가 `fits`이면 1.

### 8.7 판 사이 상태

```rust
struct PlanState {
    plan: Option<PlanId>, target: Target,
    chosen_at: u32,            // 고른 자기 수 번호 (기보 길이 / 2)
    last_plan: Option<PlanId>, // 직전 자기 수의 계획 (planchange)
    banned: Option<(PlanId, u32)>,   // 팩: 틀렸다고 본 계획과 풀리는 자기 수 번호
    opp: Option<(PlanId, Target, u32)>,  // 팩 2 이상: 상대 계획
}
struct GameTrack {             // common::track
    start_key: u64,            // 기보를 모두 되돌린 시작 포지션의 해시
    moves: Vec<Move>,          // 직전에 탐색한 포지션의 기보 (history_moves)
}
```

- `ucinewgame`과 옵션·프로필 변경에 지웁니다. 같은 판을 같은 프로세스로 처음부터 두면 같은 계획이 나옵니다. 따로 떨어진 포지션을 묻는 도구는 포지션마다 `ucinewgame`을 보냅니다(12.4절).
- **판 이어짐 확인.** `before_move`는 먼저 새 포지션이 직전에 탐색한 포지션을 잇는지 봅니다: 시작 포지션 해시가 같고, 직전 기보가 새 기보의 진짜 앞부분(새 기보가 더 김)이어야 합니다. 잇지 않으면(되무르기, 분석 도구, 도전 모드, `ucinewgame`을 잊은 도구) `PlanState`를 `ucinewgame` 때처럼 지우고 그 포지션을 판의 첫 수로 다룹니다. 확인은 기보 비교라 노드가 들지 않습니다. 전치표와 `GameState`(기본분, 직전 점수)는 알파베타와 같이 이 확인으로 지우지 않습니다(알파베타 동작과 맞추기 위해서입니다).
- 수 번호의 차(`index − chosen_at`, 금지가 풀리는 수 비교)는 `saturating_sub`로 계산합니다. 위 확인이 있으므로 원래 음수가 될 수 없지만, 넘침 검사가 켜진 릴리스 빌드에서 패닉하지 않도록 이중으로 막습니다.
- **전치표 비우기.** 계획, 목표, 상대 계획(팩 2 이상) 가운데 하나라도 직전 탐색과 다르면 계획 탐색 B의 전치표를 탐색 전에 비웁니다(히스토리는 그대로 나이 들입니다). 해시에 계획 소금을 섞는 안보다 단순하고, 옛 계획의 항목은 어차피 새 계획에서 쓸 수 없으므로 잃는 것이 같습니다. 오프닝 지식 수에서 계획이 바뀌어도 다음 보통 수의 탐색 전에 같은 비교로 비웁니다.

### 8.8 가문 팩

명세: "계획 가산점 없이도 탐색해 계획이 틀렸는지 확인하고, 상대의 계획을 읽는다."

| 단계 | 더해지는 것 | 세기 |
|---|---|---|
| 1 | **계획 검사(마무리 갈고리, 3.10절).** 계획 탐색 B(`play`)의 노드 상한을 허용량의 `1000 − PLAN_CHECK_SHARE` 천분율로 줄이고(후보 탐색 구간은 허용량 전체의 1/4), 성향 선택이 끝나면 `finish`가 남은 노드를 **모두** 써서 계획 없는 탐색 A(보통 평가, 보통 정렬, 가산점 없음, 별도 표, 후보 탐색 없음, 반복 심화로 한도까지)를 합니다. 성향 선택이 고른 수 b의 A 점수(A가 b를 정확히 재지 못했으면 A의 상한. A가 마친 가장 깊은 반복의 값)가 A의 최선보다 `PLAN_WRONG_MARGIN_CP` 넘게 낮으면 A의 최선을 두고(`Override`: A의 최선, 그 점수, 그 수순), 그 계획을 `PLAN_BAN_MOVES`(처음 4, 결정 11 뒤 1)수 동안 고르지 않습니다. A가 깊이 1도 마치지 못하면 판단하지 않고 b를 둡니다(`plancheck=kept`. 검사는 돌았으므로 `skipped`가 아닙니다). **검사는 계획이 B의 결정에 끼어든 수에서만 합니다**(결정 11 (b), 아래) | 검사 몫 125‰(모든 단계. 2026-12-01 전에는 250‰), 기준 60 |
| 2 | **상대 계획 읽기.** 같은 규칙으로 상대 쪽 계획을 고르고(같은 주기), 상대 진척 P_opp × `PLAN_OPP_PERMILLE` / 1000을 계획형 쪽 평가에서 뺍니다 | 기준 50, 상대 500‰ |
| 3 | 기준 40, 상대 1000‰, 다시 고르는 주기 2수 | |

- 처음 설계는 A를 먼저 하고 B를 나중에 했습니다. 순서를 바꾼 것은 (1) 마지막 단계가 남은 노드를 모두 쓰게 하려고(3.5절), (2) 수를 바꾸는 판단이 성향 선택 뒤에 와야 `style` 줄과 보고 점수가 어긋나지 않기 때문입니다(3.10절).
- 계획 없는 탐색은 계획형의 두 번째 `Tables`를 씁니다. 평가가 다른 두 탐색이 한 전치표를 나눠 쓰지 않게 하려는 것입니다. 두 표를 합쳐 `Hash` 안에 두려고, 팩 1단계 이상이면 두 표 모두 크기를 `table_entries(memory, B, Hash)`와 `Hash`의 절반에 드는 칸 수 가운데 작은 쪽으로 정합니다(바이트로 계산, 최소 `TT_MIN_ENTRIES`). 리그(B = 20,000, `Hash` 16)에서는 기억력 20의 4B칸(8만 칸)도 절반 한도보다 훨씬 작아 실제 크기는 바뀌지 않습니다. 팩이 없으면 표는 하나이고 알파베타와 같은 크기입니다.
- A 탐색의 루트 잡음과 평가값 잡음은 선수의 것 그대로입니다(같은 선수의 다른 눈입니다).
- 합법수 하나, 오프닝 지식 수, 심판 탐색에는 계획 검사를 하지 않고 B의 상한도 줄이지 않습니다(셋 다 탐색 전에 압니다). 계획이 `none`인 수도 같습니다(가산점과 계획 항목이 없으니 B가 곧 A입니다).
- **검사를 좁힘(2026-11-30 결정 11 (b), `PLAN_CHECK_NARROW`).** B가 상한(허용량의 875‰. 2026-12-01 전에는 750‰, 3단계 667‰)에 닿는 순간, 그때까지 B가 고른 최선 루트 수가 루트 가산점을 받은 수(계획에 맞고, 두면 바로 규칙상 무승부가 아닌 수)이고 그 점수의 절댓값이 `PLAN_CHECK_DECIDED_CP`(1,000, 계획 항목이 꺼지는 선과 같음)보다 작을 때만 B를 멈추고 A가 나머지를 씁니다. 아니면 B의 한도를 허용량 전체로 올려 탐색을 그대로 잇고(`TreePolicy::extend_node_limit`, 알파베타 탐색기의 새 갈고리. 기본은 아무것도 하지 않는 상수라 다른 가문은 바뀌지 않음) A는 하지 않습니다. 이때 B는 처음부터 상한 없이 탐색한 것과 수순이 같습니다(테스트: 팩 0과 같은 수·점수·수순·`style` 줄). 상한이 없는 벽시계 탐색에서는 같은 판단을 B가 끝난 뒤 B의 최선 수와 점수로 합니다. 그래서 검사는 "계획이 결정에 끼어든 수"(명세: 계획이 틀렸는지 확인)에만 노드를 쓰고, 승부가 결정된 포지션에서는 수를 바꾸지 않습니다. 검사를 하지 않은 수의 줄은 `plancheck=skipped`입니다(2026-11-30 검토 뒤. 그전에는 `kept`여서 기보로 검사율을 셀 수 없었습니다).
- **검사 몫 1/8(2026-12-01 결정 11, `PLAN_CHECK_SHARE_PERMILLE` = 0, 125, 125, 125).** 사용자가 "검사 몫 1/8로 다시 재기"로 정했습니다. 손해가 검사하는 수에서 B가 내주는 노드 몫에서 온다는 진단(`reports/m3-planner.md` 12.2절)에 따른 것입니다. B 30,000, 1배, 리그 판정에서 첫 표본(400판씩)은 팩 1 대 팩 0 −24 [−58, +9], 팩 2 +16 [−16, +48], 팩 3 +17 [−14, +49]였고, 다른 시드의 독립 재현에서 팩 3이 −43 [−77, −9](400판)로 어긋났습니다. 두 표본을 합친 값(팩 1 −23 [−50, +3], 팩 2 +5 [−21, +32], 팩 3 −13 [−36, +10])으로 결정 메모의 판정선을 넘었습니다(팩 3의 여유는 약 11 Elo로 잡음 안). 그래서 (c)(비용을 명세에 밝히고 재능 배율로 채움)로 가지 않았고 명세 L229는 그대로입니다. 단계 사이의 차이는 기준, 상대 계획 몫, 다시 고르는 주기에만 남습니다(`reports/m3-planner.md` 13절).
- `info string plancheck=skipped|kept|overruled oppplan=<이름 또는 ->`. `skipped`는 검사를 하지 않은 수, `kept`는 검사하고 그대로 둔 수, `overruled`는 검사가 바꾼 수입니다. 오프닝 지식 수와 심판 탐색에는 이 줄이 없습니다(3.8절).

### 8.9 능력치, 성향, 재능

능력치는 알파베타와 같은 자리에 작용합니다(시야는 조용한 수 한도이고, 계획 수가 그 안에 남도록 정렬합니다). 집중력은 계획 고르기의 잡음에도 작용합니다(8.3절). 성향은 평가 가중치와 루트 성향 선택이며, 계획 고르기에는 들어가지 않습니다. 재능은 5.9절과 같습니다.

### 8.10 통계 갈고리

명세의 가문 구별 검증은 계획 유지 길이와 계획에 맞는 수의 비율을 요구합니다. 엔진은 위 계획 줄만 내고, 계산은 실행기 쪽 도구(`tools/m3_plans.py`, 12.4절)가 저장된 `moves.extras`에서 합니다.

- 계획 유지 길이: 자기 수의 `plan` 값이 바뀌지 않고 이어진 길이(자기 수 단위). 판이 끝나 끊긴 구간은 따로 셉니다.
- 계획에 맞는 수의 비율: 오프닝 지식 수(`book=1`)를 뺀 자기 수 가운데 `planfit=1`의 비율. `plan=none`인 수는 분모에서 뺍니다.

### 8.11 테스트

- 손으로 만든 포지션마다 고른 계획과 목표: 짧게 캐슬링한 상대 킹 앞에 기물이 모인 포지션의 `kingside_attack`, 고립 폰 포지션의 `weak_pawn`, 기물이 앞선 포지션의 `trade_down`, 열린 파일과 룩이 있는 포지션의 `open_file`, 지킨 전초 칸의 `outpost`, 킹이 공격받는 포지션의 `consolidate`.
- 색을 뒤집은 포지션에서 같은 계획, 뒤집은 목표, 같은 적합도와 진척.
- 유지: 4수 동안 유지, 성립하지 않으면 바로 다시 고름, `PLAN_KEEP_BONUS`의 효과.
- `fits`: 계획마다 맞는 수와 맞지 않는 수 예.
- 계획 줄 형식(정규식), 키가 다른 줄과 겹치지 않음, `planchange`와 `planage` 값.
- `ucinewgame`이 계획 상태를 지우는지, 같은 판을 다시 두면 같은 계획 줄이 나오는지.
- **판 이어짐:** 한 프로세스에서 기보 20수의 포지션을 탐색한 뒤 `ucinewgame` 없이 기보 8수의 포지션(짧아짐)과 다른 수로 갈라진 포지션을 보내도 패닉과 `internal error`가 없고, 계획 줄이 그 포지션을 판의 첫 수로 본 값(`planage=0`, 계획이 있으면 `planchange=1`)인지.
- **전치표 비우기:** 계획이 바뀐 수에서 탐색 전 전치표가 비어 있는지(테스트용 점유 수 조회), 계획이 그대로인 수에서는 남아 있는지.
- **보고 점수와 창:** 계획형 프로필(후보 폭 20~35)의 성향 선택이 `style=pick`인 수 200개(자체 대국에서 모음)에서 둔 수의 보고 점수가 `bestcp − window` 이상 `bestcp` 이하인지. 최선과 후보 가운데 한쪽만 계획에 맞는 경우가 그 안에 들어 있는지도 셉니다. 예외는 `plancheck=overruled` 수뿐입니다.
- 팩 1: 계획 수가 전술적으로 지는 포지션에서 `plancheck=overruled`와 다른 수. 그때 마지막 `info` 줄의 `score`와 `pv`가 A의 것이고 `style` 줄은 성향 선택 그대로인지. `go nodes N`과 노드 시계에서 쓴 노드가 정확히 N(허용량)인지.
- 팩 1: 두 표의 칸 수 합이 `Hash` 안인지(`Hash=1`).
- 공통 묶음(11.1절).

### 8.12 구현 기록 (5단계)

5단계에서 만든 곳과 설계와 다르게 하거나 구체화한 점입니다. 구현과 점검 결과는 `reports/m3-planner.md`에 있습니다.

| 부품 | 곳 |
|---|---|
| 계획 목록(`PlanId`, `Target`), 계획 특징과 적합도(`analyse`, `Analysis`, `Analysis::holds`), 진척(`progress`), 계획에 맞는 수(`fits`), 계획 항목(`PlanEval`, `EvalExtra::adjust`) | `engine/src/eval/plan.rs` |
| 킹 방패 값을 포지션에서 바로 재는 `shelter_value`(평가 함수는 부르지 않음) | `engine/src/eval/terms.rs` 끝 |
| 계획 고르기(`choose`, `plan_noise`), 계획 상태(`PlanState`, `Held`, `PlanReport`), 상수 | `engine/src/family/planner/state.rs` |
| `PlannerTree`(정책), `planner_negamax`, `SCORE_PLAN`, `PLAN_ROOT_BONUS_CP` | `engine/src/family/planner/search.rs` |
| 계획 검사(`CheckTree`, `CheckRecord`, `judge`, `plan_search_cap`), 팩 상수 | `engine/src/family/planner/pack.rs` |
| `PlannerCore`(`FamilyCore`: `before_move`, `play`, `finish`, `family_lines`), `Planner`(`Family`), `planner_params`, `half_hash_entries` | `engine/src/family/planner/mod.rs` |
| 단위 테스트, 통합 테스트 | `engine/src/eval/plan/tests.rs`, `engine/src/family/planner/tests.rs`, `engine/tests/planner.rs` |

알파베타 탐색기, 평가 함수, 드라이버, UCI는 바꾸지 않았습니다(`terms.rs`에 알파베타가 부르지 않는 함수 하나를 더했을 뿐입니다). 임시 지문 도구의 대조(49개 세션, 33,888줄, 탐색 3,765번)에서 다른 줄은 0개입니다.

**설계와 다르게 하거나 구체화한 점.**

- **`fits`의 자리.** 8.6절의 판단은 특징 계산과 같은 부품(공격 맵, 방패, 나이트 거리)을 쓰므로 `eval/plan.rs`에 두었습니다. `planner/` 아래에는 상태, 탐색, 팩만 있습니다.
- **계획 상태는 색마다 따로입니다.** `PlanState`를 둘 차례 색마다 하나씩 둡니다. 한 프로세스가 두 색을 번갈아 두는 시험 도구의 자체 대국에서 한 색의 계획을 다른 색이 이어받지 않게 하려는 것입니다. 판 이어짐(`GameTrack`)은 하나이고, 끊기면 두 상태를 모두 지웁니다. 전치표를 비우는 조건(8.7절)에도 둘 차례 색을 넣었습니다.
- **마지막으로 고른 수(`reviewed_at`).** 8.7절의 `chosen_at` 하나로는 "고른 뒤 4수가 지나면 다시 고름"과 "다시 골라도 같은 계획이면 `planage`가 이어짐"을 함께 셀 수 없어, 마지막으로 고른 수를 따로 둡니다. 주기는 `reviewed_at`부터, `planage`는 `chosen_at`부터 셉니다.
- **목표의 갱신과 "목표가 사라짐".** `kingside_attack`과 `consolidate`의 목표(킹 칸)는 킹을 따라갑니다. `central_break`는 목표 칸이 지금 돌파 수의 도착 칸이 아니면, `weak_pawn`은 목표 폰이 없거나 더는 약점이 아니면, `open_file`은 자기 룩이 없거나 목표 파일이 닫히면, `outpost`는 목표 칸이 전초 조건을 잃으면 목표가 사라진 것으로 봅니다. 다만 자기 나이트가 목표 칸에 들어간 것은 조건을 잃은 것으로 보지 않습니다("자기 기물이 없는 칸"은 목표를 고를 때만 봅니다). 그러지 않으면 계획을 이룬 순간 계획이 사라져, 진척 항목(목표 칸의 나이트 25)이 나이트를 그 칸에 붙들어 두지 못합니다. 나머지 계획은 성립 조건만 봅니다. 다시 고를 때의 유지 가산점은 식 그대로 지금 계획의 번호에 줍니다(목표가 바뀌어도).
- **`consolidate`의 방패 조건은 상대 퀸이 있을 때만 봅니다.** 그대로면 폰이 없는 종반(킹 대 킹 포함)에서 늘 `consolidate`가 성립했습니다(방패가 −54). 적합도의 방패 몫도 같은 조건입니다.
- **방패**는 평가 함수의 킹 방패 계산(폰 폭풍 포함)을 킹이 지금 선 칸에서 잰 값입니다(캐슬링할 칸은 보지 않음). **기물 차 D**는 폰을 포함한 재료 합의 차입니다(100, 320, 330, 500, 900). **폰 구조 묶음**은 전체 평가(포지션 감각 20, 성향 없음)의 폰 구조 묶음을 단계로 섞은 값입니다. **단계**는 작은 기물 1, 룩 2, 퀸 4의 합(최대 24)입니다.
- **A(킹 공격 기물 수)**는 상대 킹 옆 여덟 칸을 공격하는 자기 기물(나이트·비숍·룩·퀸)의 수이고 평가 함수의 킹 고리(앞 줄 포함)가 아닙니다. 진척의 "자기가 공격하는 상대 킹 주변 칸"은 폰과 기물의 공격(킹 제외)입니다.
- **`central_break`의 L**은 수를 두지 않고 세는 유사 합법수입니다(묶인 기물은 보지 않음). 잡기는 자기 c~f 폰이 상대 c~f 폰을 잡는 수입니다. 목표는 그 도착 칸 가운데 (|2f − 7|, 자기 쪽 좌표)가 가장 작은 칸입니다.
- **`weak_pawn`의 "그 폰을 공격하는 자기 기물"**은 킹을 뺀 자기 말 전부(폰 포함)입니다. 뒤처진 폰은 평가 함수의 정의(옆 파일의 자기 폰이 모두 앞에 있고, 앞 칸이 상대 폰에 막혔거나 공격받음)를 그 폰의 색에서 씁니다.
- **`outpost`의 "나이트 걸음 2번 안"**은 빈 판에서 1번이나 2번에 닿는 칸이고, 상대 말이 있는 칸도 후보입니다.
- **진척의 세부.** `queenside_advance`의 "그 폰들 앞 칸을 공격하는 자기 기물"은 자기 a~c 폰 바로 앞 칸 가운데 하나라도 공격하는 기물 수(최대 5)입니다. `consolidate`의 방패 칸은 킹의 파일과 옆 파일, 킹 앞 두 줄입니다. `trade_down`의 중앙 칸 거리는 킹 거리입니다.
- **`fits`의 세부.** "공격을 늘리는 수"는 움직인 말이 그 칸(들)을 전에는 공격하지 않았고 둔 뒤에 공격하는 수입니다(열린 공격은 보지 않음). `trade_down`의 잡는 수는 교환 계산이 −30 이상이면 "손해가 아님"으로 봅니다(같은 값의 기준 30과 같은 폭). 룩·퀸이 "f~h 파일이나 3번째 줄로 가는 수"는 다른 파일(줄)에서 오는 수입니다. `consolidate`의 킹 수는 지금 칸과 갈 칸의 방패 값을 견줍니다(캐슬링 포함).
- **루트 가산점은 잡는 수에도, 무승부 값에도 붙습니다.** 루트 잡음과 같은 자리이고 메이트 점수만 뺍니다. 계획에 맞는 수가 무승부로 끝나면 `cp 50`을 보고합니다(결정 7 전에는 `cp 20`).
- **금지.** 계획 검사가 수를 바꾸면 그 계획을 다음 자기 수 `PLAN_BAN_MOVES`번 동안 고르지 않습니다(그 수 번호 + `PLAN_BAN_MOVES` + 1부터 다시 고를 수 있음). 결정 11 뒤로는 1번입니다(처음 4번). 다음 수에는 금지된 지금 계획을 성립하지 않는 계획처럼 바로 다시 고릅니다.
- **계획 검사(A).** `CheckTree`는 알파베타 보통 탐색(`negamax`, 선수의 잡음)이고 반복이 끝날 때마다 루트 수 점수와 최선을 기록합니다. 판단은 마지막으로 끝난 반복의 기록으로 합니다. A의 표는 두 번째 `Tables`이고 수 사이에 남으며(계획이 바뀌어도 비우지 않음, A에는 계획 항목이 없음) `ucinewgame`에 지웁니다. `go searchmoves`는 A에도 걸립니다. 벽시계 탐색에서는 B와 같은 마감을 이어 씁니다.
- **`plancheck` 줄.** 팩 1단계 이상의 보통 수에는 검사를 하지 않은 수(합법수 하나, 계획 `none`, 계획이 결정에 끼어들지 않은 수)에도 줄을 내고, 값은 `plancheck=skipped`입니다.
- **계획 고르기의 잡음**은 선수의 평가값 잡음 폭(흔들림 포함)으로 만든 `Noise`의 `eval`이고, 상대 계획은 소금이 다릅니다. 시드는 `Family::search`가 받은 `Seed`입니다(드라이버의 `before_move`에는 옵션이 오지 않아 가문이 먼저 받아 둡니다).

**결정 7 뒤(2026-11-30, 계획 세기).** 사용자가 가문 구별 기준을 그대로 두고 계획형을 고치기로 했습니다. 계획 세기 손잡이(계획 비중, 루트 가산점)를 결정 메모 부록 P1의 방법(포지션 150개, 뒤에 201개를 더한 351개)으로 견주어, 알파베타–계획형 마진이 0.10을 넉넉히 넘고 강도 손해가 작은 `PLAN_EVAL_PERMILLE` 3000, `PLAN_ROOT_BONUS_CP` 50을 골랐습니다. 마진 −0.006 → +0.151 [+0.089, +0.213](351개), 같은 노드의 알파베타 1배에 −93 Elo [−192, −8](선별 80판, B 30,000), 선별 대국에서 계획에 맞는 수 18.8% → 24.6%. 자세한 표는 `reports/m3-planner.md` 12절에 있습니다.

**점검(5단계, 작은 대국).** 수당 20,000노드 `go nodes`로 표준 계획형 대 표준 알파베타 100판 −21 Elo [−91, +47], 팩 2단계 대 팩 없음 50판 −92 [−203, +2]입니다. 팩의 계획 검사가 바꾼 수를 심판 탐색으로 견주면 나아진 수와 나빠진 수가 비슷했습니다(팩 1단계 12 대 9, 2단계 7 대 11). 상수는 8.8절의 초기값 그대로 두었고, 사용자 결정으로 15절 질문 9에 올렸습니다. 자세한 것은 `reports/m3-planner.md` 7·9절에 있습니다.

## 9. 가문별 대조표

### 9.1 능력치

| 능력치 | 알파베타 | 인간형 | 지식형 | MCTS | 계획형 |
|---|---|---|---|---|---|
| 계산력 | 예산 | 예산 | 예산 | 예산 | 예산 |
| 시야 | 조용한 수 한도, 킬러 | 조용한 후보 K(2~8) | 평가 정렬 뒤의 조용한 수 한도 | 점진적 확장 폭 | 조용한 수 한도(계획 수 앞세움) |
| 집중력 | 평가·루트 잡음 | 같음 | 같음 | 잎 평가·마지막 고르기 잡음 | 같음 + 계획 고르기 잡음 |
| 멘탈 | 흔들림 잡음 | 같음 | 같음 | 같음 | 같음 |
| 오프닝 지식 | 오프닝 지식 수(가문 무관) | 같음 | 같음 | 같음 | 같음 |
| 엔드게임 지식 | `EvalParams` | 같음 | 같음 | 같음 | 같음 |
| 포지션 감각 | 지식 단계 | 같음(싼 점수에도) | 단계 + 4, 무거운 항목 | 지식 단계 | 지식 단계 |
| 기억력 | 전치표, 히스토리 | 같음 | 같음 | 트리 Node 한도, 잎 캐시, 검증 표 | 같음(팩은 표 둘, 합쳐 `Hash` 안) |
| 성실도 | 없음 | 없음 | 없음 | 없음 | 없음 |

### 9.2 성향과 팩

| | 알파베타 | 인간형 | 지식형 | MCTS | 계획형 |
|---|---|---|---|---|---|
| 평가 가중치 | 12묶음 | 같음 | 같음(무거운 항목 포함) | 잎 평가 | 같음(계획 항목은 따로) |
| 루트 성향 선택 | 후보 탐색 | 루트 후보 안에서 후보 탐색 | 후보 탐색 | 방문 수 후보 | 후보 탐색(가산점 포함) |
| 팩 1 | 교환 계산, 델타 | 검산(성향 선택 뒤, 남은 노드 전부) | 정지 탐색의 조용한 체크 | 얕은 검증 깊이 1, 루트 미리 검증 2(몫 1/4 이하) | 계획 검사(성향 선택 뒤, 남은 노드 전부) |
| 팩 2 | 정적 평가 가지치기 | + 버린 후보 다시 보기 | + 깊이(정렬 줄임, 역 퓨틸리티, 응수 연장) | 검증 깊이 2 | + 상대 계획 50% |
| 팩 3 | 정렬·선택 | 검산 강화 | + 되잡기 연장 | 검증 깊이 3 | 상대 계획 100% |

## 10. 재현성 논증

공통 근거는 4.2절입니다. 가문마다 판 사이 상태와 순서 문제를 적습니다.

| 가문 | 판 사이 상태(`ucinewgame`에 지움) | 순서와 같은 값 처리 |
|---|---|---|
| 공통 | `GameState`(기본분, 직전 점수), 오프닝 지식용 표 | 오프닝 지식 탐색은 시작 전과 끝에 표를 비움. 마무리 갈고리는 주 탐색이 쓴 노드 수로 정해지는 나머지만 씀 |
| 인간형 | 전치표, 히스토리 | 싼 점수와 정렬은 생성 순서로 같은 값을 가름. 주 탐색 상한은 허용량의 고정 천분율, 검산은 나머지 전부. 검산 차례의 같은 값은 루트 순서 |
| 지식형 | 전치표, 히스토리, 평가 캐시(결과 무관, 열쇠에 선수의 색) | 정렬 열쇠가 같으면 생성 순서. 루트 정렬은 탐색기의 노드 세기를 거침 |
| MCTS | 잎 캐시(열쇠에 선수의 색), 검증 표, (이어 쓰기를 켜면) 남긴 부분 트리 | 트리는 수마다 새로(이어 쓰기는 판 이어짐이 맞을 때만, 깊이 우선으로 옮겨 담음). 고르기, 최종 판단, PV 모두 Stub 순서로 같은 값을 가름. 플레이아웃 경계, 미리 검증의 몫, 트리 메모리 한도는 모두 개수(노드 수, Node·Stub 수)로만 정함 |
| 계획형 | 전치표(계획이 바뀌면 비움), 히스토리, 계획 상태(판이 이어지지 않으면 지움), (팩) 두 번째 표 | 계획 고르기의 같은 값은 번호가 작은 계획. 목표의 같은 값은 자기 쪽 좌표. 팩의 두 탐색은 B(고정 몫) 다음 A(나머지 전부) |

- 계획 상태와 잎 캐시는 앞선 수에 기대지만, 같은 판을 같은 프로세스로 처음부터 두면 같습니다(전치표와 같은 성질). 실행기는 이미 이 규칙을 지킵니다(`engine-interface.md` 14절).
- 무거운 평가의 캐시는 (해시, 50수 계수, 선수의 색)이 같으면 같은 평가라서 결과에 영향이 없습니다. 색을 넣지 않으면 한 프로세스가 `ucinewgame` 없이 두 색을 탐색할 때 다른 색의 공격성 가중치로 매긴 값을 꺼냅니다.
- 각성 규칙이 없는 프로필의 기보는 규칙을 넣기 전과 같아야 합니다. 새 가문에는 "넣기 전"이 없으므로, `talent` 블록이 없는 프로필과 `{"stage": 0, "pack_level": 0}`인 프로필이 같은 수를 두는지를 가문마다 테스트합니다.

## 11. 시험

### 11.1 모든 가문의 공통 묶음

`engine/tests/families.rs`가 `["alphabeta", "human", "knowledge", "mcts", "planner"]`마다 같은 검사를 돌립니다. 마일스톤 2의 `engine/tests/alphabeta.rs` 검사를 가문 매개변수로 바꾼 것입니다.

1. `go nodes N`: 노드 ≤ N(트리가 끝나지 않으면 = N), 합법 `bestmove`, PV가 합법이고 `bestmove`로 시작, 마지막 `info` 줄이 `bestmove` 바로 앞, `internal error` 줄 없음. 무작위 프로필(팩 0~3 포함)과 N(0, 1, 2, 50, 5,000 포함).
2. 노드 시계: 쓴 노드 = 허용량(합법수 하나와 트리가 작은 경우 제외), 허용량이 공통 식과 같음, 합법수 하나면 1/4 이하. 팩이 한 수를 단계로 나누는 프로필(인간형·계획형 팩 1 이상, MCTS 팩 1 이상)에서도 같음.
3. 반복: 새 프로세스 두 개, `ucinewgame` 뒤, 다른 탐색 뒤에도 같은 출력.
4. 시드: 집중력·멘탈 20이면 시드와 무관, 아니면 시드에 따라 달라짐.
5. 오프닝 지식 수: 같은 프로필의 가문만 바꾼 다섯 출력이 `family` 줄과 계획형의 `plan` 줄 말고 같음. 팩 2·3단계 프로필(`awakened2`, `awakened3`)에서도 같음(팩 줄 없음). `nodes 0`과 `book=1 realnodes=` 줄 위치.
6. 심판: `"referee": true`면 가문 이름과 무관하게 알파베타 심판과 같은 출력(`family` 줄 제외), `Seed`·`DrawScore`·성향 무관.
7. 합법수 없음: 메이트 `Mate(0)`, 스테일메이트 무승부 가치(무승부 회피 반영).
8. 재능: `stage` 0 블록은 변화 없음, 각성은 능력치 20, 세 약점(유리 멘탈 −60, 종반 3, 예산 폭식 허용량 1/15).
9. 흔들림: 직전 점수 −149·−150, 기본분의 20%, 멘탈 20.
10. 성향 선택: 둔 수의 점수가 `bestcp − window` 이상 `bestcp` 이하(`hcheck=demoted`나 `plancheck=overruled` 줄이 있는 수만 예외), 성향 0은 최선, 끄는 조건 네 가지. 계획형은 가산점이 든 점수로 이 규칙을 지킴.
11. 팩 단계 0~3: 노드 한도 정확(`= N`), 결정적, 단계마다 다른 대국.
12. `info string` 키가 겹치지 않고 줄 순서가 3.9절과 같음. 보통 수, 오프닝 지식 수, 심판 탐색 각각에서, 팩 3단계 프로필 포함.
13. 무승부 인식(반복, 50수), 짧은 메이트(1~3수)를 찾고 메이트 점수를 보고.
14. `searchmoves`: 루트가 그 수들로 제한됨.
15. 오프닝 지식 수가 가문 상태를 건드리지 않음: 가문의 상태 요약값(테스트 전용 `state_digest()`: 전치표·히스토리 내용, 지식형 평가 캐시, MCTS 잎 캐시와 검증 표와 남긴 트리, 계획형 두 표)이 오프닝 지식 수 앞뒤로 같음. 바뀌는 것은 계획형의 계획 상태와 판 이어짐 기록(`GameTrack`, 기보만 적음)뿐이고, 요약값은 이 둘을 뺀 것.
16. 멈춤: `go infinite` 뒤 `stop`과 `go movetime 200`에 늦지 않게 답함(7.16절과 같은 여유). 모든 가문.
17. 마무리 갈고리: `finish`가 수를 바꾼 수에서 마지막 `info` 줄의 `score`·`pv`가 바꾼 수의 것이고, `style` 줄은 성향 선택 그대로이며, 다음 수의 흔들림 판단이 바꾼 점수를 씀. 수를 바꾸지 않은 수에서는 `finish`가 쓴 노드가 전체 노드에 들어 있음(`nodes = 주 탐색 + 마무리`).
18. 판 이어짐: `ucinewgame` 없이 기보가 짧아지거나 갈라진 포지션을 보내도 패닉과 `internal error`가 없음. 모든 가문.
19. 메모리: `Hash=1`에서 `go nodes 2000000`이 끝나고 가문의 표·캐시·트리 회계 크기가 각자의 한도 안(MCTS는 `treebytes`, 계획형은 두 표의 합).

### 11.2 마일스톤 2 검사 도구

`tools/m2_engine_checks.py`의 구역(nodes, clock, repeat, referee, seed, talent)을 `--family`로 가문마다 돌릴 수 있게 하고, `tools/m3_engine_checks.py`가 다섯 가문을 차례로 부릅니다. 새 구역은 다음과 같습니다.

| 구역 | 하는 일 | 판정 |
|---|---|---|
| `identical` | 알파베타 동일성 관문(3.13절). `--quick`이면 빠른 묶음 | 다른 줄 0개 |
| `speed` | 가문마다 중반 10포지션에서 `go nodes 1000000`의 초당 노드 수. 알파베타는 기준 실행 파일과 새 실행 파일을 번갈아 5번씩 재어 중앙값을 견줌 | 알파베타가 기준의 98% 이상. 장비가 바쁘면(1분 부하 평균이 코어 수 − 1 이상) "참고"로만 적고, 마지막 커밋 전에 한가할 때 다시 잼. 다른 가문은 값만 적음(12.7절의 시간 어림에 씀) |
| `memory` | MCTS `Hash=16`, `go nodes 20000000`의 최대 메모리(`VmHWM`), 계획형 팩 표 크기 | 7.16절, 8.11절의 한도 |
| `convert` | 퀸 대 킹, 룩 대 킹 각 10포지션의 마무리(7.16절). `--family`로 다른 가문도 돌릴 수 있음 | MCTS는 20개 모두 메이트. 다른 가문은 값만 적음 |
| `families` | 11.1절 공통 묶음 가운데 UCI로 보는 것(1, 2, 3, 5, 6, 10, 12, 15~19번)을 실제 실행 파일로 | 실패 0건 |

## 12. 실행기와 도구

### 12.1 설정 (`config/league.toml`)

- `[budget.exchange_rate]`: 키는 이미 있습니다(`human`, `knowledge`, `mcts`, `planner` = 1.0). 측정 전에는 1.0으로 둡니다.
- `[talent.budget_mult.<가문>]`: 네 가문 모두 `default`와 같은 값(1차 1.0, 2차 1.0, 3차 2.0)으로 적어 둡니다. 가문별로 재능 검증에서 맞춥니다.
- `[families] league = ["alphabeta", "human", "knowledge", "mcts", "planner"]`: 도구와 시험 리그가 쓰는 가문 목록입니다.

### 12.2 실행기 코드

- `league/cec/families.py`(새 파일): 가문 목록, 한국어 이름(정통파, 인간형, 지식형, 직관파, 계획형), 계획 이름표(8.2절), `plan_info(extras)`(계획 줄 다섯 키를 정수와 문자열로 읽기).
- **`--family`가 심판을 바꾸지 않게 고칩니다.** 지금 `measure.Context`와 `__main__._load_config`는 `--family`가 있으면 심판 가문도 그 값으로 바꿉니다(마일스톤 2에서 `baseline` 전용 빌드를 위해 둔 동작). 마일스톤 3에서는 심판이 늘 알파베타여야 하므로 `--family`는 선수에게만 쓰고, 심판은 `--referee-family`로만 바꿉니다. `profiles.test_profiles(family)`가 심판까지 그 가문으로 만드는 것도 심판은 `alphabeta`로 고정합니다.
- `profiles.random_profile`에 가문을 고르는 인자(`families=`)를 더해 안정성 도구가 가문을 섞어 뽑을 수 있게 합니다.
- 저장 형식은 바뀌지 않습니다. 계획 줄은 이미 `moves.extras`(JSON)에 들어갑니다. `docs/db-schema.md`에 `extras` 키 목록(3.9절)을 적습니다.

### 12.3 시험 선수 (`profiles/m3/`)

- `profiles/m3/<가문>/`에 마일스톤 2와 같은 시험 선수 8명(`standard`, `all5`, `all15`, `perfect`, `attacker`, `materialist`, `awakened2`, `awakened3`)을 둡니다. 알파베타의 것(`profiles/test/`)과 가문만 다릅니다. `tools/m3_profiles.py --write`가 `profiles.test_profiles(family)`로 결정적으로 만들고, 다시 만들어 같은지 확인하는 `--check`가 있습니다.
- `profiles/m3/test-league.json`: 시험 리그 15명(가문 5 × 능력치 5·10·15, 성향 0)의 명단입니다.
- 심판 프로필은 `profiles/test/referee.json` 하나를 계속 씁니다.

### 12.4 만들 도구

모든 도구는 마일스톤 2 도구의 틀(`cec.measure`의 `Context`, 이어서 돌리기, 95% 구간, 구간이 기준선에 걸치면 판 수를 두 배씩 최대 1,600판, 한국어 리포트)을 따릅니다. 이 단계에서는 아주 작게만 돌립니다(12.6절).

| 도구 | 하는 일 | 판정 | 리포트 |
|---|---|---|---|
| `tools/m3_rates.py` | 가문마다 표준 선수를 예산 **0.25**·0.5·1·2·4배로 두고(환율은 모두 1.0으로 덮어씀, `extra_permille`로 배율) 이웃끼리 400판씩(4쌍). **알파베타와 잇는 대국은 적응형:** 다섯 점마다 알파베타 1배와 40판씩 시험 대국을 두고, 득점률이 50%에 가장 가까운 점에서 400판을 둡니다. 모든 판으로 레이팅을 한 번에 맞추고(최대 가능도, 알파베타 1배 = 0), log2(배율)에 대해 이웃 점 사이를 직선으로 이어 R_f(m) = R_ab(1)인 m을 찾아 환율로 제안. **구간:** 대진마다 판 결과를 다시 뽑는 모수 부트스트랩(2,000번, 고정 시드)으로 곡선과 연결을 함께 흔들어 m의 95% 구간을 구함 | 제안 환율과 그 95% 구간. 구간 전체가 0.25~4 밖일 때만 "범위 밖"(4배 쪽이면 "탐색 설계를 고쳐야 함")으로 적고, 구간이 경계에 걸치면 "경계"로 적고 판 수를 늘릴 대진을 알려 줌. 제안 환율로 0.5배·2배에서 예상 차 150 이내 | `reports/m3-rates.md`. 설정에 붙일 `[budget.exchange_rate]` 블록을 출력만 함 |
| `tools/m3_balance.py` | 표준 선수 5명이 쌍마다 400판(4,000판). `--mult 0.5`, `--mult 2`, `--level perfect` | 가문별 Elo의 최고와 최저 차 100 이내(1배), 150 이내(0.5배, 2배, 만점) | `reports/m3-balance.md` |
| `tools/m3_league.py` | 시험 리그 15명, 쌍마다 흑백 2판 × 오프닝을 바꿔 4번(840판), 리그 판정, 매 수 심판 | 능력치가 같은 쌍(30쌍, 240판)의 무승부율 5~40%(측정값으로 판정, 95% 구간 함께), 840판 전체의 판당 확정 이벤트(블런더, 희생, 역전) 1~4건, 720판 예상 시간. 가문별·선수별 성적 | `reports/m3-league.md`(강도 대역 리포트), 기보 `data/m3/league.sqlite` |
| `tools/m3_distinct.py` | `--build`: 시험 리그 기보에서 판마다 4개 이하(시드로), 기보 16수(백·흑 각 8번) 이후의 포지션을 뽑아, 합법수 하나인 것과 심판(8B) 최선과 차선(`searchmoves`로 최선을 뺀 탐색)이 200센티폰 이상 벌어진 것을 빼고 2,000개를 `data/m3/distinct-positions.json`에 고정. `--run`: 가문별 표준 선수(집중력·멘탈 20)를 B × 환율 × 0.5·1·2 노드로 `ucinewgame` 뒤 `position fen <오프닝> moves <기보>`와 `go nodes N`으로 물어 수를 모음. `--awakened`: 각성 선수와 가문별 만점 선수 | 가문 쌍 10개 모두 일치율 70% 이하이고, 두 가문 각각의 0.5배 대 2배 일치율 가운데 작은 쪽보다 10%포인트 이상 낮음. 각성 선수는 자기 가문 만점 선수와 일치율이 가장 높음 | `reports/m3-distinct.md` |
| `tools/m3_style.py` | 성향 검증: 가문과 축마다 +2 선수와 −2 선수가 다섯 가문의 표준 선수와 80판씩(각 400판). 명세 표의 통계를 판마다 구해 한쪽 검정(평균 비교는 웰치 t, 무승부율은 두 비율 z, 정규 근사, `math.erf`). 공격성 칸만 매 수 심판. `--loss`: 가문마다 성향 손실 선수(15절 질문 1)와 같은 가문 성향 0 선수의 대결 400판씩 | 30개 조합 가운데 27개 이상이 기대한 방향으로 p < 0.01. 손실은 모두 50 Elo 이내 | `reports/m3-style.md`, `reports/m3-style-loss.md` |
| `tools/m3_plans.py` | 저장소에서 계획형 선수의 계획 유지 길이(평균, 중앙값, 분포), 계획별 쓰임 비율, 판당 계획 변경 수, 계획에 맞는 수의 비율(8.10절) | 판정 없음(보고) | `reports/m3-plans.md` |
| `tools/m3_engine_checks.py` | 11.2절과 3.13절 | 실패 0건 | 표준 출력 |
| `tools/m3_gate.py` | 13절의 판정 대국: `examples/abmatch.rs`를 노드 시계(`--clock 30000`, 2026-11-30 전에는 2000. `--mult-a 1000`과 `4000`)로 불러 가문 표준 선수 대 알파베타 표준 선수 40판씩. 두 판의 득점률, Elo와 95% 구간, 평균 마친 깊이, 초당 노드 수를 한 표로. `abmatch`의 판정은 두 선수가 모두 `--resign`(기본 700)센티폰 이상을 6수 연속 볼 때이고 리그 판정과 다릅니다. `--tune 이름=값`은 선별 빌드의 `abmatch`를 씀 | 13절의 멈춤 규칙 | 표준 출력(`--report <파일>`을 주면 그 파일에도). 결과는 단계 보고와 이 문서에 옮김 |
| `tools/m3_screen.py` | 선별 대국(`reports/m3-decisions.md` 4·14절): 가문 X의 표준 선수를 예산 m배(기본 4배)로, 선별 빌드(7.17절)의 `Tune` 설정(변형)마다 알파베타 표준 선수 1배와 리그 실행기로 둠. 리그의 B(30,000) 노드 시계, 리그 판정, 필요할 때만 부르는 심판(`--referee every_move`도 됨), 색을 바꾼 쌍, 겹치지 않는 오프닝. 환율은 모두 1.0, 심판 노드는 `m3_rates`와 같이 배율을 뺀 리그 값. 변형끼리 같은 오프닝과 시드를 써서 기준 변형과의 차를 쌍마다 견줌. 선별 빌드는 SHA-256으로 이름 붙인 사본(`engine/target/screen-bin/`)을 쓰고 그 값이 실행 이름에 들어감. `--check-build`: 손잡이 없는 선별 빌드가 리그용 빌드와 같은 답을 내는지 | 판정 없음. 득점률과 Elo의 95% 구간, 기준과의 차와 그 구간, 36·40·45% 선과의 관계를 적음 | 표준 출력(`--report`), 기본 DB `data/m3/screen.sqlite` |
| `tools/m3_convert.py` | 이긴 종반 마무리 시험(결정 8, 7.16절): 가문 X의 표준 선수(오프닝 지식 1)를 m배로 이기는 쪽에 두고 표준 알파베타(1배, 오프닝 지식 1)와 리그 실행기로 둠(리그 판정, 필요할 때만 부르는 심판, 환율 1.0). 포지션은 퀸 대 킹·룩 대 킹 20개(도구에 고정)와 `data/m3-convert-endings.json`의 이긴 종반 40개. 같은 포지션을 표준 알파베타 1배도 이기는 쪽으로 두어 견줌. `--tune`은 선별 빌드. `--make-set --source <DB>`: 리그 실행기 DB의 대국에서 종반 포지션(30수 뒤, 쪽마다 룩 하나와 가벼운 기물 하나 이하 또는 퀸 하나)을 판마다 6수 간격으로 셋까지 심판(8B)에게 묻고, +200~+500인 첫 포지션을 판마다 하나씩 골라 씀 | 퀸 대 킹·룩 대 킹 20개 모두 이김. 이긴 종반은 마무리율이 알파베타와 비슷함 | 표준 출력(`--report`), 기본 DB `data/m3/convert.sqlite` |
| `tools/m3_pair.py` | 한 가문 안의 두 선수 대국(결정 9·10): 표준 선수에 프로필 조각(`--a`, `--b`, 예: `{"abilities": {"memory": 1}}`, `{"talent": {"pack_level": 2}}`)을 섞은 두 선수를 각자의 배율(`--mult-a`, `--mult-b`)로 리그 실행기에서 둠(리그 판정, 필요할 때만 부르는 심판, 환율 1.0, 색을 바꾼 쌍). `--tune-a`, `--tune-b`는 선별 빌드 | 판정 없음. A의 득점률과 A − B Elo의 95% 구간 | 표준 출력(`--report`), 기본 DB `data/m3/pair.sqlite` |
| `tools/gen_mcts_report_table.py` | MCTS 보고 점수의 심판 눈금 환산표(결정 5 (a), 7.8절)를 맞춰 `engine/src/family/mcts/report.rs`에 씀(`--fit`). 리그 실행기 DB의 대국에서 포지션(12수 뒤 6수마다, 판마다 넷 이하)을 뽑아 표준 MCTS(오프닝 지식 1, 120,000노드 = 4 × B)와 심판(240,000노드)의 점수를 견주고, MCTS 점수 구간마다 두 중앙값을 마디로 삼아 순증가로 다듬음(메이트 제외). `--check`: 소스의 표가 (0, 0)에서 시작하고 두 좌표 모두 순증가인지 | `--check`가 0으로 끝남 | 소스의 표, `--samples-out` JSON |
| `tools/m3_profiles.py` | 12.3절 | | |
| `tools/gen_mcts_tables.py` | 7.2절의 표를 만들어 Rust 소스 조각으로 출력 | 소스의 표와 같음(`--check`) | |

**구현에서 정한 것(실행기와 도구 단계).**

- 공통 부품은 `league/cec/`에 있습니다: `families.py`(가문 목록, 한국어 이름, 계획 이름표, `plan_info`, 계획 통계, 시험 리그 명단), `rates.py`(곡선, 교차점, 빠른 레이팅 맞춤, 모수 부트스트랩), `stylestats.py`(성향 통계와 한쪽 검정), `distinct.py`(포지션 묻기, 일치율과 구간). 마일스톤 3 도구는 `--families`(쉼표 목록, 또는 `league`·`all`)를 받고 `--family`는 받지 않습니다.
- `m3_rates.py`: 0.5배·2배 예상 차를 재려고 알파베타 표준 선수도 0.5·1·2배로 이웃 대진(400판씩, 800판)을 둡니다(`--ab-mults`). 측정 규칙의 판 수 늘리기는 자동으로 합니다: 환율의 구간이 0.25배나 4배에 걸치거나 예상 차의 구간이 ±150에 걸치면, 그 값을 정하는 대진(연결 대진과 연결 점에서 교차점까지의 이웃 대진, 예상 차는 알파베타 쪽 이웃 대진도)을 두 배로 늘립니다. `--no-extend`면 리포트만 씁니다.
- `m3_league.py`: 오프닝이 (쌍 수 × 라운드 수)개 이상이면 리그 전체에서 겹치지 않게, 아니면 쌍 안에서만 겹치지 않게 배정합니다(240개 모음은 뒤쪽). `--games N`은 앞의 N판만 두는 시험 실행이고 리포트에 "부분 실행"으로 적힙니다.
- `m3_distinct.py`: 차선 탐색에 `go searchmoves`가 필요합니다. 지원하지 않는 빌드에서는 멈추고, `--allow-no-searchmoves`를 주면 차선 걸러내기 없이 시험으로만 돌며 리포트와 포지션 파일에 그렇게 적힙니다. 답은 `data/m3/distinct-answers-<요약값>.jsonl`에 쌓여 이어서 돌릴 수 있습니다. 리포트 끝에 원본 기보의 계획형 통계(`m3_plans.py`와 같은 계산)가 붙습니다.
- `m3_style.py`: 성향 손실 선수의 기본 구성은 15절 질문 1의 (b)(축마다 +2와 −2 12명과 모두 +2, 모두 −2, 14명, `--loss-set both`)입니다. 2026-11-30 사용자 결정 12로 정했고 명세 문장도 14명으로 고쳤습니다. `--loss-set single`이 (a)(8명)입니다. 통계는 판마다 측정 선수 쪽에서 셉니다. 기물 합이 뒤진 수는 자기 수를 둔 뒤의 기물 합으로(교환의 앞 수를 빼려고), 남은 폰은 오프닝 수순을 포함한 60번째 수 뒤 양쪽 폰의 합으로, 교환은 나이트·비숍·룩·퀸을 잡은 수를 상대가 바로 같은 칸에서 같은 값으로 되잡은 것(양쪽 모두)으로, 쓴 예산 비율은 80번째 수까지의 노드 ÷ 그때까지 받은 예산(기본분 + 자기 수마다 추가분)으로 셉니다. 30수·40수에 닿지 않은 판은 그 통계에서 뺍니다. 성향 검정에는 판 수 늘리기를 하지 않습니다(Elo 기준이 아니므로). 손실은 −50 Elo 선에 판 수 늘리기를 합니다.
- `m2_stability.py --families league`는 판마다 양쪽 가문도 뽑고(`profiles.random_profile(..., families=)`, 가문은 마지막에 뽑으므로 그 프로필의 나머지 값은 가문을 고정한 뽑기와 같음. 다만 가문을 뽑는 데 수 하나를 더 쓰므로 그 뒤의 뽑기, 곧 흑 프로필·오프닝·대회·아마겟돈은 가문을 고정한 실행과 다름), 가문당 5,000판 조건에는 세지 않습니다. 가문 하나만 주면 거부합니다(그때는 `--family`). 마일스톤 2 도구에 새 가문을 `--family`로 주면 기본 DB가 `data/m3/<도구>.sqlite`, 리포트가 `reports/m3-<도구>-<가문>.md`입니다.

기존 도구는 `--family`로 씁니다. 가문별 리포트 이름은 `--report reports/m3-<도구>-<가문>.md`로 줍니다(주지 않으면 그 이름이 기본값입니다).

- `tools/m2_sensitivity.py --family X`: 가문마다 능력치 8개 × 대결 3개(전체 민감도 표).
- `tools/m2_talent.py --family X`(사다리, 가문별 배율 맞추기 `--calibrate`)와 한계 측정(팩 3, 예산 32배).
- `tools/m2_stability.py --families all`: 판마다 양쪽 가문도 무작위로 뽑음. 가문당 5,000판 조건은 가문을 고정한 실행으로 셉니다.
- `tools/m2_repro.py --family X`, `tools/m2_stockfish_external.py --family X`, `tools/m2_referee.py --family X`(심판 대 가문별 만점 선수 200판).

### 12.5 `docs/engine-interface.md`에 더할 것

1. 대상 가문 목록과 `family` 값(1절, 4절).
2. 가문마다 노드 세는 법(4.1절 표)과 MCTS의 `go depth` 해석.
3. `info string` 키 전체 표, 키가 겹치지 않는 규칙, 줄 순서(3.9절), 계획 줄의 정확한 형식(8.6절).
4. 오프닝 지식 수와 심판 탐색이 가문과 무관하다는 것(3.8절).
5. MCTS의 성향 선택(7.9절).
6. `go searchmoves`(3.12절), `eval`이 가문의 평가를 쓴다는 것.
7. 10~13절의 가문별 판: 능력치, 성향, 팩 단계(이 문서 5~8절의 표를 옮김).
8. 실행기가 지킬 것에 "심판은 늘 `alphabeta`", "따로 묻는 포지션마다 `ucinewgame`"을 더함.
9. 8절(성향 선택): "둔 수의 점수는 `bestcp − window` 이상 `bestcp` 이하"에 예외를 적음: 같은 수에 `hcheck=demoted`나 `plancheck=overruled` 줄이 있으면 팩이 성향 선택 뒤에 수를 바꾼 것이고, 마지막 `info` 줄의 `score`와 `pv`는 바꾼 수의 것입니다. `style` 줄은 성향 선택의 기록으로 남습니다.
10. 5절(노드와 예산): "보통 수는 허용량을 끝까지 씁니다"가 팩이 한 수를 단계로 나눠도 그대로라는 것(마지막 단계가 나머지를 씀).
11. 2절(`Hash`): MCTS 트리는 `Hash`의 4배까지, 잎 캐시·검증 표·지식형 평가 캐시는 각각 `Hash` 이하, 계획형 팩의 두 표는 합쳐 `Hash` 이하.

### 12.6 이 단계에서 돌리는 양 (장비 부담 제한)

- `cargo`는 `-j 2`, 테스트는 하나씩, 대국 도구는 `--jobs 1`(잠깐은 2).
- 도구마다 `--games 2~8`, `--base-budget 1000~2000` 정도로 끝까지 한 번 돌아 리포트가 나오는지만 봅니다. 대국 수는 구현 담당 하나당 모두 합쳐 200판 안팎입니다. 13절의 판정 대국(지식형 80판, MCTS 80~120판)은 B = 2,000이라 가볍지만 이 수에 들어갑니다.
- **오프닝 모음 확인.** 측정 도구(`cec.measure.Context`)는 오프닝 모음을 마지막으로 검증한 실행 파일의 SHA가 지금 실행 파일과 다르면 시작하지 않습니다. 이 단계의 실행 파일은 매번 바뀌므로 작은 시험 실행에는 `--allow-stale-openings`를 줍니다(리포트에 그렇게 적힙니다). 정식 측정 전에는 엔진 빌드를 고정한 뒤 `python -m cec openings --verify --file <모음> --out <새 파일>`로 새 파일에 다시 검증합니다. 추적되는 모음 파일은 오케스트레이터의 결정 없이 덮어쓰지 않습니다.
- **다른 실행 파일로 돌리기.** 실행 파일 인자가 없는 도구(`m2_repro.py` 등)는 환경 변수 `CEC_ENGINE=<실행 파일>`로 엔진을 바꿉니다(`league/cec/config.py`). 워크트리의 도구는 인자 없이 워크트리의 `engine/target/release/cec-engine`을 씁니다(`config/league.toml`). 본 트리의 `engine/target`은 쓰지 않습니다.
- 예: `.venv/bin/python tools/m3_rates.py --families human --games 4 --base-budget 1000 --jobs 1 --allow-stale-openings --db <스크래치>/rates.sqlite --report <스크래치>/rates.md`.

### 12.7 정식 측정의 계산량 어림

(병합 뒤 메모: 리그 B는 30,000이고 오프닝 모음은 871개입니다. B 30,000에서 매 수 심판인 판은 CPU 약 20.7초였습니다(`reports/m2-band.md`). 아래 표는 B 20,000 기준이므로 정식 측정 전에 다시 어림합니다.) 마일스톤 2에서 잰 속도(표준 선수 초당 120만~170만 노드, B = 20,000)로 어림한 값입니다. 매 수 심판인 판은 약 23초, 필요할 때만 심판을 부르는 판은 약 4초로 잡았습니다. 다른 가문의 초당 노드 수가 알파베타의 절반이면 선수 몫이 두 배가 됩니다. 구현 뒤 `tools/m3_engine_checks.py`가 가문별 초당 노드 수를 내면 다시 계산합니다.

| 측정 | 판 수 | CPU 시간 어림 |
|---|---:|---:|
| 환율 곡선(0.25~4배, 적응형 연결) | 약 8,800 | 12~24시간 |
| 가문 균형(1배, 0.5배·2배, 만점) | 12,000 | 15~25시간 |
| 시험 리그(매 수 심판) | 840 | 5~8시간 |
| 가문 구별 | 포지션 2,000 × 15선수 | 1시간 미만 |
| 성향 검증 | 24,000 | 25~40시간 |
| 성향 손실 | 16,000~28,000 | 18~40시간 |
| 민감도 표(새 가문 4개) | 38,400 이상 | 40~70시간 |
| 재능 검증과 한계 측정(가문 4개) | 가문당 약 6,000 | 100~150시간 |
| 안정성(가문당 5,000판), 재현성 | 약 21,600 | 25~35시간 |

합계는 300시간 안팎입니다. 환율 곡선은 가문마다 이웃 4쌍 × 400판, 시험 대국 5 × 40판, 연결 400판으로 2,200판이고, 0.5배·2배 확인용 알파베타 이웃 대진 800판이 한 번 더 듭니다. 경계에 걸쳐 판 수를 늘리면 더 듭니다. 이 표는 리포트 앞에 적을 "예상 CPU 시간"의 출발점입니다.

- 시험 리그는 쌍마다 오프닝 4개를 씁니다. 병합 뒤 오프닝 모음은 871개라(B 30,000 심판으로 확인) 리그 전체에서 겹치지 않게 배정할 수 있습니다.
- 속도 조건(정규 리그 720판 3시간)은 마일스톤 4의 일이지만, 지식형과 MCTS의 초당 노드 수와 환율의 곱이 크면 위험합니다(14절).

## 13. 구현 순서

명세의 순서(인간형, 지식형, MCTS, 계획형)를 따르고, 단계마다 테스트, 작은 점검, 알파베타 동일성 관문을 통과한 뒤 다음으로 갑니다.

1. **공통 부품 떼어 내기**(3절): 동작 변경 없음. `TreePolicy`와 `AlphaBetaTree`, `evaluate_with`와 `NoExtra`, `common::*`, `gives_check`, `searchmoves`, `Family::static_eval`을 넣습니다(`searchmoves`만 의도한 출력 변경). **관문: 전체 묶음**(3.13절). 이 단계만 따로 커밋할 수 있게 둡니다.
2. **인간형**: `select.rs`(싼 점수, 후보, 체크 한도), `human_negamax`, 루트 메이트 막이, 팩(검산은 `finish`). 공통 묶음과 5.10절. **관문: 빠른 묶음.**
3. **지식형**: `eval/heavy.rs`와 평가 테스트, `knowledge_negamax`(단계 정렬), 루트 정렬(`prepare_root`), 평가 캐시, 팩. **관문: 빠른 묶음.** 그다음 **판정 대국**(아래).
4. **MCTS**: `common::scale`과 표 생성기, 트리와 메모리 한도, 고르기, 잎, 올리기, 루트 판단과 대체 수, 성향 선택, 팩(몫이 있는 루트 미리 검증), 손잡이(7.17절). **관문: 빠른 묶음.** 그다음 **판정 대국**(아래).
5. **계획형**: `eval/plan.rs`, 계획 고르기와 상태, 판 이어짐, 전치표 비우기, `planner_negamax`, 계획 줄, 팩(계획 검사는 `finish`). **관문: 빠른 묶음.**
6. **실행기와 도구**(12절), `docs/engine-interface.md`(12.5절)와 README 갱신. **관문: 전체 묶음**과 `speed` 구역.

**단계마다 돌릴 것:** `cargo test --release -j 2`(테스트는 하나씩), `cargo clippy`, `tools/m3_engine_checks.py --family <가문>`, `tools/m3_engine_checks.py --only identical --quick --ref-engine <기준>`, `abmatch`로 표준 선수 대 표준 알파베타 20~40판(수당 2,000~5,000노드) 정도의 점검. `abmatch`는 가문 인터페이스로 두므로 새 가문도 그대로 쓸 수 있습니다.

**커밋 직전:** 오케스트레이터가 커밋하기 바로 전에 빠른 묶음을 한 번 더 돌리고, 그 결과(기준 커밋, 두 실행 파일의 SHA-256, 다른 줄 0개)를 단계 보고에 붙입니다. 병합 기준점이 바뀌었으면(본 트리 브랜치 위로 옮김) 기준 실행 파일을 다시 만들고 전체 묶음을 돌립니다.

**판정 대국.** 정식 환율 측정이 아니라, 설계를 계속 밀고 갈지 정하는 작은 대국입니다. `tools/m3_gate.py`(12.4절)로 B = 2,000 노드 시계(2026-11-30부터 도구의 기본값은 리그의 30,000이고, 리그 판정이 필요한 선별은 `tools/m3_screen.py`)에서 가문 표준 선수(예산 1배와 4배) 대 알파베타 표준 선수(1배)를 40판씩 둡니다. 40판 득점률의 95% 구간은 대략 ±15%포인트이므로 문턱은 크게 벌어진 경우만 잡습니다.

| 가문 | 대국 | 계속 | 손잡이를 먼저 맞춤 | 멈추고 사용자에게 물음 |
|---|---|---|---|---|
| 지식형(3단계 뒤) | 1배, 4배 각 40판 | 4배 득점률 30% 이상(약 −150 Elo보다 나음) | 30% 미만: `KN_ORDER_NODES = PvAndAll`, `KN_ORDER_MIN_DEPTH = 3`, 둘 다를 4배 40판씩 두어 가장 나은 것을 고름 | 손잡이를 맞춰도 4배가 30% 미만이면 4단계로 가기 전에 보고하고 15절 질문 8을 묻습니다 |
| MCTS(4단계 뒤) | 세는 법 (A)로 1배, 4배 각 40판, 세는 법 (B)로 4배 40판 | (A) 4배 득점률 30% 이상 | 9~30%(약 −400~−150 Elo): 7.17절의 손잡이를 이 차례로 4배 40판씩 시험(이어 쓰기, 펼칠 때 자식 평가, 섞는 비율 300, `MCTS_C_PUCT`·`MCTS_FPU_REDUCTION`을 절반과 두 배로)하고 나은 것만 남김 | 두 세는 법 모두 4배가 9% 미만(약 400 Elo 넘게 뒤짐)이면 곧바로 15절 질문 2와 7을 묻습니다. 계획형(5단계)은 그동안 계속 만들고, MCTS는 "설계 재검토 대기"로 둡니다 |

- 판정 대국의 결과(득점률, 구간, 고른 손잡이 값)는 이 문서의 해당 표(6.3절, 7.17절)와 단계 보고에 적습니다. 이 대국은 12.6절의 대국 수 안에 듭니다.
- 세는 법 (B)의 대국은 사용자가 질문 7을 정하는 데 쓸 자료입니다. 정해지기 전까지 코드의 기본값은 (A)이고, 환율 곡선은 결정 뒤에만 잽니다.

## 14. 위험

1. **MCTS의 강도 차이.** 신경망 없는 평균 MCTS는 같은 노드의 알파베타보다 500~800 Elo 약할 수 있습니다. 마일스톤 2의 기울기(예산 두 배에 80~300 Elo, 알파베타는 약 167)로는 환율 4배(두 배 두 번)가 160~600 Elo만 메웁니다. 가장 큰 단일 요인은 노드 세는 법입니다: 세는 법 (A)는 트리를 다시 내려가는 수를 세므로 노드의 절반 이상이 내려가기에 들 수 있고, (B)는 플레이아웃마다 1노드입니다. 이 결정은 모든 MCTS 측정을 바꾸므로 환율 곡선 전에 사용자가 정합니다(15절 질문 7). 그 밖의 손잡이(트리 이어 쓰기, 펼칠 때 자식 평가, 섞는 비율 평균 30% 쪽, 사전 확률, FPU와 탐험 상수, 확장 폭)는 7.17절에 처음부터 넣어 두고, 4단계 직후 판정 대국(13절)에서 고릅니다. 판정 대국에서 400 Elo 넘게 뒤지면 곧바로 사용자에게 묻습니다. 그래도 4배에서 100 Elo 밖이면 명세대로 탐색 설계를 고칩니다. 가장 가까운 안은 팩 1단계의 얕은 검증(깊이 1)을 보통 기능으로 내리는 것이고, 명세의 팩 표 문장을 바꿔야 합니다(15절 질문 2).
2. **지식형의 강도 차이.** 평가 정렬은 자르는 포지션에서 차단 수 하나를 위해 합법수 35개쯤을 들어가 평가합니다. 단계 정렬(6.3절)로 줄였지만, 알파베타가 수당 20,000노드에서 중반 깊이 4~7을 읽는 데(`reports/m2-search.md`) 지식형이 2~3수 얕으면, 예산 두 배에 약 167 Elo(`reports/m2-alphabeta.md`)인 기울기로 환율 4배가 그 차를 메우지 못할 수 있습니다. 무거운 항목 12개와 단계 + 4가 얼마나 보탤지는 재 보기 전에는 모릅니다. 손잡이는 `KN_ORDER_MIN_DEPTH`, `KN_ORDER_NODES`, 무거운 항목의 수입니다. **멈춤 규칙:** 3단계 직후, MCTS와 계획형을 만들기 전에 판정 대국(13절)을 하고, 4배에서 득점률이 30%에 못 미치면 손잡이를 맞춘 뒤에도 못 미칠 때 사용자에게 묻습니다(15절 질문 8).
3. **노드 무게와 속도.** 지식형은 무거운 평가와 평가 정렬 때문에 노드당 시간이 알파베타의 2~4배일 수 있습니다. 환율이 1보다 크면 시간은 곱으로 늘어 속도 조건을 위협합니다. MCTS도 트리 관리 비용이 있습니다. 가문별 초당 노드 수를 검사 도구의 `speed` 구역이 내고, 시험 리그에서 판당 시간을 잽니다.
4. **환율의 방향을 모릅니다.** 인간형은 체크와 잡는 수를 끝까지 읽어 전술은 강하고 조용한 수를 놓치므로, 같은 노드에서 알파베타보다 강할 수도 약할 수도 있습니다. 알파베타 0.5배보다도 강하면 환율이 0.5 아래이므로 곡선에 0.25배 점을 둡니다(12.4절). 지식형은 평가가 좋고 깊이가 얕습니다. 환율 0.25~4 안에 드는지는 곡선을 재야 압니다.
5. **가문 구별.** 인간형, 지식형, 계획형은 알파베타와 같은 평가와 탐색 부품을 씁니다. 계획형은 계획 항목과 가산점이 작으면 알파베타와의 일치율이 70%를 넘거나, 알파베타 0.5배 대 2배 일치율보다 10%포인트 낮지 않을 수 있습니다. 손잡이는 `PLAN_EVAL_PERMILLE`, `PLAN_ROOT_BONUS_CP`, 계획 수 정렬입니다. 지식형은 무거운 항목과 정렬, 인간형은 K가 손잡이입니다.
6. **성향 손실과 성향 검증.** 알파베타에서도 성향이 수를 바꾸는 빈도가 5~8%였습니다. MCTS는 후보 조건(방문 수 바닥)에 따라 빈도가 크게 달라질 수 있고, 지식형은 얕은 탐색이라 평가 가중치의 몫이 커서 손실이 더 클 수 있습니다.
7. **민감도 표의 효과 없는 칸.** MCTS의 기억력(트리 Node 한도와 잎 캐시. 한도가 표준 예산에서는 닿지 않아 큰 예산에서만 작용할 수 있음), 지식형의 시야(평가 정렬 뒤 한도), 모든 가문의 오프닝 지식과 멘탈이 40 Elo에 못 미칠 수 있습니다. 명세대로 그 가문에서 연결을 다시 설계하고, 두 번 해도 안 되면 "효과 없음"으로 적습니다. MCTS 기억력의 첫 손잡이는 `MCTS_TREE_NODES_PER_ENTRY`입니다.
8. **재능 목표.** 각 가문의 만점 선수 대비 +250, +600은 예산 배율과 팩으로 맞춥니다. MCTS와 계획형의 팩이 알파베타 팩만큼 강하지 않으면 3차 각성에서 32배 상한에 걸릴 수 있습니다. 반대로 MCTS 팩의 알파베타 검증이 커지면 각성 MCTS의 수가 알파베타 만점 선수와 더 비슷해져 "자기 가문과 일치율이 가장 높다"를 깰 수 있습니다. 루트 미리 검증을 허용량의 1/4로, 트리 안 검증을 절반으로 묶은 것(7.14절)이 이 위험을 줄입니다. 큰 예산에서 트리가 `Hash`의 4배 한도에 닿으면 3차 각성 MCTS가 덜 강해질 수 있으므로, 한계 측정(예산 32배)에서 `treefull` 비율을 함께 적습니다.
9. **계획의 흔들림.** 적합도가 비슷한 계획 둘 사이를 오가면 계획 유지 길이가 짧아집니다. `PLAN_KEEP_BONUS`와 주기가 손잡이입니다. 계획이 바뀔 때마다 전치표를 비우므로(8.7절) 계획이 자주 바뀌면 계획형이 조금 약해집니다.
10. **공통 부품 떼어 내기와 뒤 단계의 숨은 차이.** 표를 공유하는 방식(알파베타의 오프닝 지식 표), 줄 순서, `last_score` 갱신 시점, 정책 기본 구현의 인라인 여부가 조금만 달라도 출력이나 속도가 바뀝니다. 3.13절의 관문을 단계마다 돌려 출력 차이를 잡고, `speed` 구역이 속도 차이를 잡습니다.
11. **`--family`의 심판 동작 변경.** 마일스톤 2 측정 데이터의 재개와 섞이지 않게, 이 변경 뒤의 실행은 새 실행 이름과 새 DB를 씁니다.
12. **메모리.** 리그는 프로세스 여러 개(선수 둘 × 동시 판 수, 심판)를 함께 띄웁니다. MCTS 프로세스 하나가 `Hash` 16에서 트리 64MiB와 캐시·표 32MiB까지 쓸 수 있으므로, `--jobs 3`이면 최악에 약 600MB입니다. 장비 메모리에 비해 크면 `MCTS_TREE_HASH_MULT`를 낮춥니다(결과가 바뀌므로 측정 전에 정합니다).

## 15. 열린 질문과 명세 문장 제안

2026-11-30 사용자 결정(`reports/m3-decisions.md`, 모두 추천대로)으로 질문 1(14명), 3(조용한 후보 2~8개에 잡는 수·퀸 승급과 조용한 체크(트리 안은 앞의 3개)를 더함), 4(받아들임), 7((A))이 닫혔습니다. 명세 문장 제안 1의 (A)와 3·4·5·7·8·9는 명세 원본에 넣었습니다(결정 문서 13절 8·1·4·5·13·12·7번). 질문 2·8·9는 결정 4·6·11의 선별 결과에 따르고, 제안 2·6은 그 뒤에 다시 봅니다(13절 6·3번). 질문 5는 성향 검증 뒤, 질문 6은 결정 4의 손잡이 K에서 다룹니다.

**선별 결과 반영(2026-11-30, 명세 원본 rev 94).** 질문 2와 8이 닫혔고 질문 9는 다시 여쭐 일입니다. 제안 2는 결정 문서 13절 6번의 문안으로 명세(성향 > 후보 고르기)에 넣었습니다. 숫자(최다 방문의 1/4, 방문 8)는 재설계와 환산표 뒤에도 그대로라(`MCTS_ROOT_FLOOR_PERMILLE` 250, `MCTS_STYLE_MIN_VISITS` 8) 바꾸지 않았습니다. 제안 6은 받지 않았습니다. 결정 6 (b) 뒤 평가 몫이 61.5%라 명세 L130을 그대로 둡니다(6.10절). 2층(C, R1)을 쓰지 않았으므로 명세 L33·L128·L220·L226도 그대로입니다(13절 14번). 계획형 루트 가산점은 결정 7로 50센티폰이 되어 명세 L118의 숫자를 "초기값 0.5폰"으로 고쳤습니다. 계획형 팩 문장(L229, 13절 11번)은 결정 11이 다시 여쭐 일이라 고치지 않았습니다.

**결정 11 다시 재기(2026-12-01).** 질문 9가 닫혔습니다. 검사 몫을 모든 단계에서 1/8(125‰)로 줄여 판정선을 넘었으므로 (c)로 가지 않았고, 계획형 팩 문장(L229)은 숫자가 없는 지금 문장 그대로 둡니다(8.8절).

### 열린 질문 (사용자 결정이 필요)

1. **성향 손실 "8명"의 구성.** 명세는 "축 하나만 ±2인 선수와 여섯 축 모두 ±2인 선수 8명"입니다. 축 하나만 ±2인 선수는 부호까지 세면 12명입니다. 이 설계의 도구는 선수 목록을 받습니다. 기본값을 (a) 여섯 축 각각 +2인 6명과 모두 +2, 모두 −2의 2명(8명)으로 할지, (b) 12명 + 2명(14명)으로 할지 정해야 합니다.
2. **(닫힘: 2026-11-30 결정 4, 1층 P(규칙 1)+W(100) 채택, 2층 C·R1은 쓰지 않음, 7.19절) MCTS의 보통 기능 범위.** 환율 4배로도 균형이 안 맞을 때, 얕은 알파베타 검증(깊이 1)을 보통 MCTS에 넣는 것을 허용할지. 명세는 그것을 가문 팩의 일로 적고 있습니다.
3. **인간형 후보 수의 뜻.** "2~8개"를 싼 점수로 고르는 수의 개수로 읽고, 잡는 수·퀸 승급·체크는 그 위에 더했습니다. 전체 후보 수를 2~8개로 묶는 뜻이라면 전술적인 포지션에서 조용한 수가 거의 남지 않습니다.
4. **각성한 다른 가문 선수의 오프닝 지식 수.** 오프닝 지식 탐색은 가문과 무관한 알파베타 심판 탐색이고, 알파베타 팩을 선수의 `pack_level`로 켭니다. 각성한 MCTS 선수의 오프닝 지식 수에도 알파베타 팩이 들어가는 것을 받아들일지.
5. **성향의 셋째 겹.** 인간형의 후보 고르기와 계획형의 계획 고르기에 성향을 넣으면 성향 통계가 더 벌어질 수 있지만 명세의 "두 겹"을 넘습니다. 지금 설계는 넣지 않았습니다. 성향 검증이 27/30에 못 미치면 다시 묻겠습니다.
6. **MCTS 트리를 수 사이에 이어 쓸지.** 지금은 수마다 새로 만들고 잎 캐시만 남깁니다. 이어 쓰기는 손잡이(`MCTS_TREE_REUSE`, 처음에는 끔)로 구현해 두고, 판정 대국에서 이득이 보이면 켜자고 제안하겠습니다. 켜면 판 사이 상태가 커지지만 판 이어짐 확인과 `ucinewgame`으로 지우므로 재현성 규칙은 그대로입니다.
7. **(닫힘: (A), 2026-11-30 결정 3) MCTS의 노드 세는 법(환율 곡선 전에 결정 필요).** (A) 플레이아웃마다 공통 조상에서 잎까지 다시 둔 수를 모두 셈(알파베타가 반복 심화에서 같은 포지션을 다시 들어갈 때마다 세는 것과 같은 방식), (B) 잎에 들어간 수 하나만 셈(트리 안 포지션은 이 탐색에서 처음 들어갈 때 한 번만 센 것으로 봄). 두 안 모두 플레이아웃마다 1노드 이상이라 멈춤 확인은 성립합니다. (B)가 같은 노드에서 더 강하고 환율이 낮아집니다. 이 결정은 모든 MCTS 측정(환율, 균형, 민감도, 재능)을 바꾸므로 나중에 바꾸면 그 측정을 모두 다시 해야 합니다. 4단계 판정 대국에서 두 안을 모두 재서(13절) 그 결과와 함께 묻겠습니다. 결정은 이 문서의 7.10절과 명세 제안 1에 적습니다.
8. **(닫힘: 2026-11-30 결정 6 (b), 평가 몫 61.5%, 6.10절 끝) 지식형 "예산 대부분을 평가에 쓴다"의 읽기.** 단계 정렬(6.3절)은 자르는 포지션에서 평가 정렬을 건너뛰므로, 노드 가운데 평가 정렬의 몫(`evalnodes`)이 "대부분"보다 작아질 수 있습니다. 판정 대국에서 강도 때문에 `PvAndAll`이나 더 높은 `KN_ORDER_MIN_DEPTH`가 필요해지면 그 몫은 더 줄어듭니다. 명세 제안 6("노드의 큰 몫을 자식 포지션의 평가에 쓴다")을 받아들일지, 몫의 하한(예: 수당 노드의 25%)을 둘지 정해야 합니다. 판정 대국 뒤 `evalnodes` 비율과 함께 묻겠습니다.

9. **(닫힘: 2026-12-01 결정 11. 2026-11-30에는 (b)로 고쳐 선별했지만 팩 1 대 팩 0 −45 [−74, −15](400판)로 판정선을 넘지 못했습니다. 사용자가 "검사 몫 1/8로 다시 재기"로 정해 모든 단계의 검사 몫을 125‰로 줄였고, 첫 표본 400판씩 팩 1 −24 [−58, +9], 팩 2 +16 [−16, +48], 팩 3 +17 [−14, +49]와 독립 재현(팩 3 −43 [−77, −9])을 합친 값 팩 1 −23 [−50, +3], 팩 2 +5 [−21, +32], 팩 3 −13 [−36, +10]으로 판정선을 넘었습니다(팩 3은 여유가 작음). (c)로 가지 않았고 명세 L229는 그대로입니다. 8.8절, `reports/m3-planner.md` 12·13절) 계획형 팩의 계획 검사(재능 검증 전에 결정 필요).** 8.8절대로 만든 검사는 계획 탐색에서 허용량의 1/4(3단계 1/3)을 가져가는데, 그 몫으로 하는 계획 없는 탐색은 계획 탐색보다 얕아서 바꾼 수가 나아진 경우와 나빠진 경우가 비슷합니다. 수당 20,000노드 50판에서 팩 2단계가 팩 없음에 −92 [−203, +2]였습니다. (a) 설계 안의 손잡이(검사 몫, 기준, 금지 길이, 상대 계획 몫)로 맞출지, (b) 결정된 포지션에서는 검사를 건너뛰고 그 몫을 계획 탐색에 돌리는 식으로 검사의 뜻을 바꿀지(3.5절 문장도 바뀜), (c) 명세의 팩 문장에 비용을 밝히고 재능 배율로 메울지 정해야 합니다. `reports/m3-planner.md` 10절.

### 명세 문장 제안 (원본 Claude Docs를 먼저 고치고 사본을 다시 내보냄)

1. **엔진 공통 기반 > 노드.** 질문 7의 결정에 따라 둘 가운데 하나를 적음. (A) "MCTS는 트리를 따라 내려가며 둔 수도 노드로 센다. 직전 플레이아웃과 공통인 경로는 다시 두지 않으므로 세지 않는다. 플레이아웃마다 잎에는 다시 들어가므로 적어도 한 노드를 쓴다." (B) "MCTS는 트리 안 포지션을 그 탐색에서 처음 들어갈 때 한 번만 센다. 플레이아웃마다 잎에 들어가는 수 하나는 늘 센다."
2. **(반영: 원본 rev 94, 결정 문서 13절 6번 문안) 선수 > 성향, 후보 고르기.** 끝에 덧붙임: "MCTS는 반복 심화가 없으므로, 방문 수가 최다 방문의 1/4(최소 8) 이상이고 자기 평가가 최선과 후보 폭 이내인 루트 수를 후보로 삼는다. 따로 탐색하지 않는다."
3. **엔진 가문 표, 선택 탐색.** "싼 점수로 조용한 후보수 2~8개(시야)를 골라 깊게 읽는다. 잡는 수, 퀸 승급, 체크는 개수와 상관없이 항상 후보에 넣는다."
4. **경기 운영 > 선수 오프닝 북.** 끝에 덧붙임: "이 탐색은 가문과 상관없이 같다(알파베타 심판 프로필에 선수의 팩 세기)."
5. **엔진 가문 > 가문 구별 검증.** "잡음을 끈"을 "집중력과 멘탈을 20으로 둔(잡음 없음)"으로 밝히고, "기보 16수 이후의 포지션에서 뽑는다(오프닝 지식 수 제외)"와 "차선은 최선 수를 뺀 심판 탐색으로 구한다"를 덧붙임.
6. **(받지 않음: 결정 6 (b) 뒤 평가 몫 61.5%라 명세 L130을 그대로 둠) 엔진 가문 표, 지식형.** "예산 대부분을 평가에 쓴다"를 "노드의 큰 몫을 자식 포지션의 평가(수 정렬)에 쓰고, 판단 항목이 많은 무거운 평가 함수로 얕게 탐색한다. 깊이는 고정이 아니라 예산에서 나온다"로.
7. **엔진 가문 > 계획형의 계획 목록.** 여덟 계획의 이름(킹사이드 공격, 퀸사이드 폰 전진, 중앙 돌파, 약한 폰 공략, 열린 파일 장악, 교환 후 엔드게임, 전초기지 확보, 수비 정비)과 "4수마다, 또는 계획이 성립하지 않으면 바로 다시 고른다"를 적음.
8. **검증과 완료 조건 > 성향 손실.** 질문 1의 결정대로 선수 구성을 적음.
9. **엔진 가문 > 가문별 예산 환율.** "예산 0.5·1·2·4배" 뒤에 "(같은 예산의 알파베타보다 0.5배에서도 강한 가문은 0.25배 점을 더한다)"를 덧붙이고, 알파베타와 곡선을 잇는 방법(득점률이 50%에 가장 가까운 점에서 400판)을 적음. 지금 설계는 늘 0.25배를 잽니다(12.4절). 판 수가 늘 뿐 명세의 판정과는 어긋나지 않으므로, 문장을 고치지 않아도 설계를 바꿀 필요는 없습니다.

## 16. 검토 지적 처리

적대적 검토(2026-11-29)의 지적 16개를 모두 따져 보았습니다. 맞다고 본 지적은 설계를 바꿨고, 고친 방법이 제안과 다르거나 제안의 일부를 받지 않은 경우는 아래 "받지 않은 부분"에 이유를 적었습니다.

| 번호 | 지적(심각도) | 처리 | 고친 곳 |
|---|---|---|---|
| 1 | 알파베타 동일성을 1단계 뒤 한 번만, 고정 커밋과 대조함(치명) | 받음. 관문을 단계마다(빠른 묶음)와 처음·끝(전체 묶음), 커밋 직전마다 돌림. 기준은 병합 기준점이고 옮길 때마다 다시 만듦. `id name` 판 번호와 `available:` 목록을 정규화. 대조 묶음에 한 프로세스 여러 판, 도중의 `setoption`, `Hash=1`, 낮은 노드 시계, `go nodes 0`·`1`, `DrawScore`와 무승부 회피 ≠ 0, 반복·50수 직전 포지션을 더함. `CEC_ENGINE`과 `--allow-stale-openings`를 적음. 실행 중 `TreeKind` 분기 대신 타입 매개변수 `Searcher<T: TreePolicy>`, 평가도 `evaluate_with<X: EvalExtra>`로 바꿔 알파베타 코드에 노드마다의 분기가 늘지 않게 함 | 1절, 3.11~3.13절, 12.6절, 13절 |
| 2 | MCTS 센티폰→Q 표가 1,844센티폰에서 평평해짐(치명) | 받음. Q_MAX 1,000,000, ±1,000센티폰까지 로지스틱(800,000까지), 그 바깥은 `EVAL_LIMIT`까지 직선. 평가 범위 전체에서 순증가하고 왕복이 정확함. 탐험·FPU·검증 상수를 새 눈금으로 다시 정함. 순증가·왕복 테스트와 이기는 종반 마무리 테스트를 더함 | 7.2절, 7.5절, 7.14절, 7.16절 |
| 3 | 인간형·계획형 팩이 수를 바꿀 자리가 드라이버에 없고 성향 창 규칙을 깸(중대) | 받음. 성향 선택 뒤의 마무리 갈고리 `finish`를 둠. 쓴 노드는 전체에 들어가고, 바꾸면 마지막 `info` 줄과 `last_score`가 바꾼 수의 것. `style` 줄은 그대로, `hcheck=demoted`·`plancheck=overruled`가 까닭을 알림. 계약 8절과 테스트 10번에 예외를 적음 | 3.4절, 3.7절, 3.10절, 5.8절, 8.8절, 11.1절, 12.5절 |
| 4 | 계획형의 `report_adjust`가 성향 창 규칙을 깸(중대) | 받음(가장 단순한 안). `report_adjust`를 없애고 가산점이 든 점수를 그대로 보고하고 멘탈에도 씀. 가산점은 메이트 점수에 붙지 않음 | 3.10절, 8.5절, 8.11절 |
| 5 | MCTS 트리 메모리에 한도가 없음(중대) | 받음. 회계 바이트 한도(`Hash`의 4배)와 기억력에서 나온 Node 수 한도를 개수로 셈. 가득 차면 Static 잎, 저장하지 않는 잎, 닫힌 포지션으로 계속 탐색해 `= N`을 지킴. 계획형 팩의 두 표는 합쳐 `Hash` 안, 지식형 평가 캐시도 `Hash`로 묶음. 메모리 테스트를 더함 | 7.3절, 7.12절, 7.16절, 6.2절, 8.8절, 12.5절 |
| 6 | MCTS 플레이아웃이 노드 0으로 돌 수 있고 몇몇 잎이 정의되지 않음(중대) | 받음. 플레이아웃마다 잎에 다시 들어가 1노드 이상. 깊이 상한 잎은 Static. ProvenLoss 자식은 `refuted`처럼 다음 Stub을 엶. 방문한 루트 자식이 없을 때의 대체 수를 정함. 플레이아웃 상한은 `1u64 << min(d + 3, 24)` | 4.2절, 7.4~7.8절, 7.11절, 3.12절 |
| 7 | 인간형 팩 1이 노드를 남겨 허용량 규칙과 계약을 깸(중대) | 받음. 검산이 남은 노드를 모두 씀(통과한 수를 한 수씩 더 깊게 다시 검산). 후보 탐색 구간은 허용량 전체의 1/4 | 3.5절, 3.7절, 5.8절 |
| 8 | 지식형 루트 정렬의 노드가 한도 밖에서 들고 `evalnodes` 테스트와 어긋남(중대) | 받음. 루트 정렬을 `run` 안(`prepare_root`)에서 탐색기의 노드 세기로 함. 테스트를 "깊이 1만 마치면 `evalnodes` = 루트 정렬로 들어간 루트 수"로 고침 | 3.11절, 6.3절, 6.9절 |
| 9 | MCTS 루트 미리 검증에 몫이 없음(중대) | 받음. 루트 깊이 1부터의 반복 심화, 상한의 1/4 몫, 마지막으로 끝난 차례의 값만 씀. 트리 안 검증에도 절반 몫을 둠(제안에 없던 보탬) | 7.14절, 7.16절 |
| 10 | 지식형 강도가 위험 목록에 없고 자르는 포지션의 정렬 비용이 큼(중대) | 받음. 단계 정렬(전치표 수, 손해 없는 잡는 수, 그다음에만 평가 정렬), 측정할 손잡이 둘, 위험 2, 3단계 직후 판정 대국과 멈춤 규칙 | 6.3절, 6.4절, 13절, 14절 |
| 11 | MCTS 강도: 노드 세는 법과 명세가 허용하는 손잡이를 측정 전에 정해야 함(중대) | 받음. 탐험·FPU 초기값, 고정소수점 제곱근, 손잡이 표(이어 쓰기, 펼칠 때 자식 평가 등), 세는 법을 사용자 결정으로 올림(질문 7), 4단계 직후 판정 대국 | 7.5절, 7.10절, 7.17절, 13절, 15절 |
| 12 | 환율 도구가 0.5 아래 환율을 못 찾고 알파베타와의 연결이 약함(중대) | 받음. 늘 0.25·0.5·1·2·4배를 잼, 적응형 연결(40판 시험 대국 뒤 50%에 가장 가까운 점에서 400판), 부트스트랩 구간, 구간 전체가 밖일 때만 "범위 밖" | 12.4절, 12.7절, 14절 위험 4, 15절 제안 9 |
| 13 | 오프닝 지식 수의 팩 줄, 심판의 `eval`(경미) | 받음. 팩 줄은 오프닝 지식 수와 심판에 없음, `oppplan`은 오프닝 지식 수에 나오지 않음(상태는 바뀜), `static_eval`은 심판을 먼저 봄, 키·줄 순서 테스트를 팩 3 프로필의 오프닝 지식 수에도 | 3.8절, 3.9절, 3.12절, 11.1절 |
| 14 | 계획형·캐시의 수 사이 상태(경미) | 받음. 판 이어짐 확인(`common::track`)과 `saturating_sub`, 계획이 바뀌면 전치표 비우기, 캐시 열쇠에 선수의 색 | 4.2절, 6.2절, 7.6절, 8.4절, 8.7절, 10절 |
| 15 | 인간형 선택의 구멍: 루트 메이트 막이 없음, 늘 읽는 체크가 트리를 불림(경미) | 받음. 루트 메이트 막이(남은 수를 붙이고 같은 깊이를 다시), 조용한 체크는 앞 3개만 무조건 후보 | 5.3절, 5.4절, 5.10절 |
| 16 | 빠진 테스트 (a)~(i)(경미) | 받음. (a) 11.1절 15번, (b) 11.1절 16번과 7.16절, (c) 7.16절, (d) 7.16절·8.11절·11.1절 19번·`memory` 구역, (e) 11.1절 17번·5.10절·8.11절, (f) 8.11절, (g) 11.1절 18번·7.16절·8.11절, (h) 3.13절·13절, (i) `speed` 구역(12.4절) | 각 절 |

### 받지 않은 부분과 다르게 고친 부분

- **지적 1, 기준 실행 파일 만들기:** 제안대로 병합 기준점을 씁니다. 다만 본 트리의 브랜치 이름이 `main`이 아니어서(`claude/intelligent-bohr-59zmb4`) 식을 "본 트리에 체크아웃된 브랜치"로 적었습니다.
- **지적 1, 커밋 직전의 묶음:** 커밋 직전마다 전체 묶음을 돌리지는 않습니다. 전체 묶음은 2코어로 한 시간 가까이 걸려 단계마다 돌리면 마일스톤 2 측정에 부담이 됩니다. 커밋 직전에는 빠른 묶음, 전체 묶음은 1단계와 6단계 끝, 그리고 병합 기준점이 바뀐 뒤 첫 확인에 돌립니다. 제안이 말한 "단계마다 빠른 묶음, 끝에 전체"와 같은 뜻으로 읽었습니다.
- **지적 2, 탐험 상수:** 제안은 "C_PUCT와 FPU를 새 눈금에 맞춰 다시 정함"이었습니다. 그대로 받았고, 처음 설계에 없던 초기값(1,000,000과 120,000)을 정했습니다. 꺾이는 점의 위치(1,000센티폰, 800,000)는 측정으로 바꿀 수 있는 초기값입니다.
- **지적 5, 가득 찬 트리:** 제안의 "새 잎은 저장하지 않고 평가만"을 받되, 같은 잎을 거듭 고르는 낭비를 막으려고 그 Stub을 FULL로 표시해 다시 고르지 않게 했습니다. 고를 자식이 남지 않은 포지션은 닫힌 포지션으로 자기 첫 잎 값을 다시 씁니다.
- **지적 8, `RootOrder::Evaluated`:** `RootSpec`과 `RootOrder`를 없애고 정책의 갈고리(`init_root`, `prepare_root`)로 바꿨으므로, 같은 일을 `KnowledgeTree::prepare_root`가 합니다. 이름만 다르고 내용은 제안과 같습니다.
- **지적 11, 펼칠 때 자식마다 정지 탐색:** 정지 탐색 대신 정적 평가 한 번(자식마다 1노드)으로 손잡이를 만들었습니다. 자식 35개쯤마다 정지 탐색을 하면 펼치기 한 번이 플레이아웃 여러 번 값이라, 먼저 싼 쪽으로 효과를 보고 효과가 있으면 정지 탐색 판을 손잡이의 둘째 값으로 더하겠습니다.
- **지적 11, 트리 이어 쓰기:** 제안은 "손잡이로 준비"였고 그대로 받았습니다. 초기값은 끔입니다. 판 사이 상태와 메모리 회계가 늘어나므로 판정 대국에서 이득을 본 뒤 켭니다.
- **지적 14, 계획 소금과 전치표 비우기:** 해시에 계획 소금을 섞는 안 대신 계획이 바뀔 때 전치표를 비우는 안을 골랐습니다. 옛 계획의 항목은 어느 쪽이든 새 계획에서 쓰지 못하므로 잃는 정보가 같고, 비우는 쪽은 전치표 열쇠를 만드는 곳을 정책마다 바꿀 필요가 없습니다.
- **지적 15, 체크 연장 횟수 묶기:** 두 안 가운데 "조용한 체크는 앞 3개만 무조건 후보"만 받았습니다. 체크 연장을 묶으면 인간형의 뼈대가 알파베타 `negamax`와 달라지고(체크 연장은 명세의 보통 알파베타 범위입니다), 넓이를 묶는 것만으로 트리가 깊이 비용 없이 불어나는 것을 막을 수 있습니다. 체크가 많은 종반의 깊이 테스트(5.10절)로 확인합니다.
- **지적 7, 명세에 둘째 예외를 넣는 안:** 받지 않았습니다. 노드를 남기는 수가 생기면 그만큼 다음 수로 넘어가 재능 배율을 흐리므로, 검산이 남은 노드를 다 쓰게 하는 쪽을 골랐습니다.

### 독립 검증 뒤 고친 점 (2026-11-29, 구현 검증)

독립 검증자 셋(엔진 견고성, 탐색, 실행기·명세)의 지적을 받아 다음을 바꿨습니다. 지적 전체와 받지 않은 이유, 남은 측정은 `reports/m3-verification.md`에 있습니다.

- **MCTS 루트 판단(7.8절).** 방문 수 하한(최다 방문의 1/4)을 증명된 패배가 아닌 자식 가운데 최다 방문으로 정합니다. 가장 많이 방문한 수가 늦게 진다고 증명되면 나머지 수가 모두 하한 아래가 되어 대체 수(그 진 수)를 두던 결함입니다.
- **MCTS 팩의 검증 몫(7.14절).** 1,024노드마다의 확인 대신, 검증 탐색마다 "트리 안 검증 ≤ 그 수 노드의 50%"를 지키는 노드 한도를 겁니다. 닿으면 끊고(노드는 셈, 값은 버림) 정지 탐색 값을 쓰며 모든 검증 깊이를 1 낮춥니다(최대 3). 남은 몫이 128노드보다 작으면 검증하지 않습니다. 루트 미리 검증이 깊이 1 차례도 끝내지 못하면 그 차례에서 끝낸 루트 자식의 정지 탐색 값을 첫 방문으로 넣습니다. 검증은 합쳐 그 수 노드의 3/4 이하입니다.
- **MCTS 루트의 무승부 주장(7.6절).** 두면 바로 규칙상 무승부가 되는 루트 수의 사전 확률 점수를 1600 이상으로 올립니다.
- **인간형 루트(5.3절).** 조용한 체크는 루트에서 모두 후보입니다(트리 안은 앞 3개 그대로). 두면 바로 규칙상 무승부가 되는 수와, 반수 계수 80 이상에서 계수를 되돌리는 수를 루트 후보에 더합니다.
- **인간형 검산(5.8절).** 주 탐색이 찾은 선수의 메이트(수 수 p)는 `max(d0, p)`부터 검산합니다.
- **계획형 계획 검사(8.8절).** B가 찾은 선수의 메이트는 바꾸지 않고, A의 최선을 B가 고른 수보다 계획이 벌릴 수 있는 최대 차(`PLAN_MAX_BIAS_CP`, 처음 260센티폰, 결정 7 뒤 2 × 360 + 50 = 770센티폰) 넘게 낮게 매겼으면 바꾸지 않습니다. 두면 바로 규칙상 무승부인 루트 수에는 계획 가산점을 주지 않습니다.
- **도구.** `tools/m3_gate.py`, `engine/tests/families.rs`(11.1절 공통 묶음의 UCI 부분), `m3_engine_checks.py`의 `identical`·`speed`·`memory`·`convert`·`families` 구역을 더했습니다. `m2_engine_checks.py --family`는 만들지 않았습니다. 같은 구역(nodes, clock, repeat, referee, seed, talent)을 `m3_engine_checks.py`가 다섯 가문마다 돌리기 때문입니다.
