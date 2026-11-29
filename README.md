# Chess Engine Championship (CEC)

사람이 직접 짠 체스 엔진들(신경망 없음)이 리그전을 벌이는 시뮬레이터입니다.
선수 한 명은 "엔진 계열(family) + JSON 프로필"로 정해지고, 모든 대국은 벽시계 시간이 아니라
**노드 예산 시계**로 진행해서 같은 빌드·프로필·예산·시드면 수와 출력이 비트 단위로 똑같이 재현됩니다.

## 현재 상태: 마일스톤 2 (알파베타 가문, 프로필, 최소 실행기) 구현 완료, 정식 측정 전

- 실행 파일 `cec-engine` 하나 (Rust, 외부 크레이트 없이 표준 라이브러리만 사용)
- 마일스톤 1 엔진 몸체: FIDE 규칙 전체, 비트보드 수 생성, Zobrist 해시, FEN·SAN, perft, UCI와 리그용 확장 명령, 노드 예산 시계
- 평가 함수: 판단 항목 12묶음, 포지션 감각 20단계, 종반 규칙 20개, 성향 가중치
- 알파베타 가문: 반복 심화 알파베타와 보통 기능, 능력치·성향 연결, 성향에 맞는 수 고르기, 오프닝 지식, 재능(각성, 가문 팩 3단계, 약점), 심판 모드
- 경기 실행기 `league/cec` (Python 표준 라이브러리만 사용): 노드 예산 시계, 심판, 기권·무승부 판정, 이벤트 감지, 오프닝 모음 생성, 여러 판 동시 실행, SQLite 기록, PGN 내보내기, Elo
- 마일스톤 2 측정 도구 8종과 검사 도구 3종, 시험 선수 8명과 심판 프로필

남은 것은 마일스톤 2의 정식 측정(안정성, 재현성, 민감도 표, 강도 대역과 B, 심판 검증, 재능 검증)입니다.
나머지 4개 가문(MCTS, 선택 탐색, 지식형, 계획형)은 마일스톤 3에서 추가합니다.

## 버전별 변경 내역

커밋할 때마다 한 항목씩 추가합니다. 버전은 `0.<마일스톤>.<순번>`이고 최신이 위에 옵니다.

### v0.2.1 (2026-11-29) · 측정 전 눈금 조정 작업본

- 포지션 감각의 아래쪽을 올렸습니다. 지식 단계표의 앞쪽 단계가 강도를 너무 많이 갈라서(20 대 1이 +288~+325 Elo, 능력치 한 칸의 상한은 250), 능력치 1~10은 단계표의 6~10단계를 두 칸씩 씁니다. 능력치 10과 20은 그대로라 표준 선수, 만점 선수, 심판의 평가는 바뀌지 않습니다.
- 유리 멘탈 약점을 누그러뜨렸습니다. 멘탈 3과 기준 −0.3폰에서 멘탈 6과 기준 −0.6폰으로 바꿨습니다(전에는 1차 각성 선수가 이 약점 하나로 약 140 Elo를 잃어서 목표 범위 ±50을 깨뜨렸습니다). 명세서 원본에도 초기값으로 넣었고(rev 69), 재능 검증에서 확정합니다.
- 오프닝 모음을 새 실행 파일로 다시 확인했습니다. 240개 모두 남았고 심판 평가는 하나도 바뀌지 않았습니다.
- 다시 돌린 검사: 엔진 테스트 299개, 실행기 테스트 225개, clippy 경고 0건, `tools/m2_engine_checks.py` 691,448개(실패 0건).
- 작업본인 이유는 v0.2.0과 같습니다. 이 빌드로 마일스톤 2의 정식 측정을 시작합니다.

### v0.2.0 (2026-11-29) · 마일스톤 2 구현 작업본

- 평가 함수를 새로 만들었습니다(`engine/src/eval/`). 판단 항목 12묶음, 포지션 감각 1~20 단계표, 종반 규칙 20개(킹+폰 대 킹은 정확한 결과표), 성향 가중치. 마일스톤 1의 간단한 평가는 `eval::simple`로 남아 `baseline` 가문이 그대로 씁니다.
- 알파베타 가문을 추가했습니다(`engine/src/family/alphabeta/`). 능력치 9개와 성향 6축을 탐색에 연결하고, 근소한 후보 가운데 성향에 맞는 수를 고릅니다. 재능 선수의 각성, 가문 팩 3단계, 약점 3가지, 심판 모드, 오프닝 지식(심판 설정으로 8B 탐색)이 들어 있습니다. 새 UCI 옵션은 `BaseBudget`입니다.
- 경기 실행기 `league/cec`를 추가했습니다. 노드 예산 시계, 심판, 기권·무승부 판정, 블런더·희생·역전 감지, 오프닝 모음 생성기, 여러 판 동시 실행과 중단 후 재개, SQLite 기록(스키마 2), PGN 내보내기, Elo와 95% 구간 계산, 스톡피시 연결을 갖췄습니다. 설정 파일은 `config/league.toml`입니다.
- 측정 도구 8종(`tools/m2_*.py`), 검사 도구 3종, 시험 선수 8명과 심판 프로필(`profiles/test/`), 문서 `docs/engine-interface.md`와 `docs/db-schema.md`, 작업본 리포트 `reports/m2-eval.md`, `m2-search.md`, `m2-alphabeta.md`, `m2-verification.md`를 추가했습니다.
- 서로 독립된 검증 4종(엔진 견고성, 탐색과 평가, 실행기, 명세 대조)이 지적 31건(치명 0, 중대 13, 사소 18)을 냈고, 겹치는 것을 합쳐 20가지를 고쳤습니다. 엔드게임 지식 연결 재설계(20 대 1이 +36에서 +104 Elo로), 공격성 축의 수비 쪽 방향, 심판의 답이 `BaseBudget`에 흔들리던 문제, 측정 도구가 다른 설정의 판을 다시 쓰던 문제, 홀수 수와 기준 밖 포지션이 섞였던 오프닝 모음 등입니다. 자세한 내용은 `reports/m2-verification.md`에 있습니다.
- 오프닝 모음 `data/openings-provisional.json`을 알파베타 심판으로 다시 만들었습니다(240개, 4·6·8수, 모두 심판 평가 ±0.5폰 이내).
- 명세서를 고쳤습니다(원본 rev 68, `docs/spec-v2.md` 다시 내보냄). 재능의 예산 배율 초기값(2차 1배와 팩 2단계, 3차 2배와 팩 3단계), 보통 알파베타의 범위, 평가값의 기준(둘 차례 쪽), 교환 성향은 평가 가중치를 바꾸지 않음, 후보 탐색 시점, 희생과 멘탈의 정의, 오프닝 지식 탐색을 저장하지 않음, 임시 오프닝 모음 800개 이상 등입니다. 설정 파일의 재능 배율도 같은 값으로 바꿨습니다.
- 다시 돌린 검사: 엔진 테스트 298개, 실행기 테스트 225개, clippy 경고 0건, `tools/rules_cases.py` 78,809개, `tools/uci_conformance.py` 38,260개, `tools/m2_engine_checks.py` 662,793개, `tools/m2_runner_checks.py` 11개 구역 262개. 모두 실패 0건입니다.
- 작업본인 이유: 마일스톤 2의 정식 측정(안정성 5,000판과 스톡피시 1,000판, 재현성, 민감도 표, 강도 대역과 B, 심판 검증, 재능 검증과 한계 측정)을 아직 하지 않았습니다. 포지션 감각 20 대 1이 기준 250 Elo를 넘는 것(+288)과 유리 멘탈 약점이 지나치게 큰 것(약 −140 Elo)은 그 측정에서 함께 정합니다.
- 바로잡음: v0.1.6에 "윈도우 실행 미확인"이라고 적었지만, GitHub 자동 검사에서 ubuntu-latest와 windows-latest 모두 빌드와 테스트가 통과한 것을 확인했습니다.

### v0.1.6 (2026-11-29) · 마일스톤 1 완료

- 엔진 몸체(규칙, 수 생성, UCI, 노드 예산 시계)를 마감했습니다. 독립 검증에서 나온 문제 5건을 모두 고쳤고, 고친 뒤 검사를 전부 다시 돌려 실패가 없습니다.
  - 표준 perft 포지션 6개의 32개 항목이 모두 일치합니다. 시작 포지션 깊이 6은 약 0.6초입니다.
  - python-chess 대조: 무작위 대국에서 합법수, FEN, 종료 판정, 기보 표기 불일치 0건. 손으로 만든 규칙 사례 191개와 해시 키 사례 11개도 모두 통과했습니다.
  - UCI·노드 시계 적합성 검사 36,908개 통과, Rust 테스트 103개 통과.
- 고친 것: 한도 없는 `go`는 스스로 끝남, `stop`은 바로 앞의 탐색만 멈춤, `quit`과 입력 끝이 앞선 명령을 버리지 않음, 승급이 많은 포지션에서 정지 탐색이 끝나지 않던 문제, 출력이 끊기면 즉시 멈춤.
- 검증 보고서 `reports/m1-verification.md`를 추가하고 perft 보고서를 다시 만들었습니다.
- 아직 확인하지 못한 것: 윈도우에서의 실제 실행. CI 설정은 있지만 실행 결과를 확인하지 못했습니다.

### v0.1.5 (2026-11-29)

- 엔진 몸체의 독립 검증 4종이 끝났습니다. 규칙 결함은 나오지 않았고, 프로토콜 가장자리의 사소한 문제를 고치는 중인 작업본입니다.
- 한도 없는 `go`가 끝없이 탐색하는 경우, 대기 중인 명령과 `stop`·`quit`의 순서 처리, 승급이 많은 포지션에서 정지 탐색이 길어지는 문제를 손보고 있습니다.
- 규칙 예외 사례 검사 도구 `tools/rules_cases.py`를 추가했습니다(손으로 만든 사례 191개와 추가 perft).

### v0.1.4 (2026-11-29)

- 명세서 v2 개정: 5개 관점(산수·일관성, 엔진 실현성, 검증 가능성, 리그 규칙, v1 대비 누락)의 검토에서 확인된 지적을 반영했습니다.
- 세대교체(은퇴, 신인, 재능 주사위, 각성)를 1단계의 마일스톤 7로 당기고, 2단계는 훈련과 성장만 남겼습니다. 마일스톤은 8개가 됐습니다.
- 재능 등급의 강도를 다시 정했습니다. 1차 각성은 만점 선수(능력치 모두 20)와 같고, 2차는 +250, 3차는 +600 Elo입니다.
- 새 절 "설정과 시드", "세대교체", "용어 풀이"를 추가했습니다.
- 기준 예산 B를 정하는 절차, 성향에 맞는 수를 고르는 방식, 오프닝 북, 동점·아마겟돈·올스타 규칙, 측정 규칙과 완료 조건을 구체화했습니다.

### v0.1.3 (2026-11-29)

- README에 이 "버전별 변경 내역"을 추가했습니다.
- 작업 규칙 파일 `CLAUDE.md`를 추가했습니다. 커밋할 때마다 변경 내역을 갱신한다는 규칙이 들어 있습니다.

### v0.1.2 (2026-11-29)

- python-chess 대조 검사 도구 `tools/difftest.py`를 갱신했습니다. 엔진 몸체의 독립 검증이 진행 중입니다.

### v0.1.1 (2026-11-29)

- 명세서 v2 갱신: 천재 등급의 목표 강도를 천재 +150, 괴물 +350, 전설 +600 Elo로 정하고, 약점 규칙을 능력치 고정 방식으로 단순화했습니다.
- 명세서 v2 갱신: 심판 프로필(능력치 20), 신인 보호 3시즌, 시즌 Elo의 가상 무승부 2판을 추가했습니다.
- 검증 도구 작업본 추가: `tools/difftest.py`(python-chess와 규칙 대조), `tools/uci_conformance.py`(UCI·노드 시계 적합성).

### v0.1.0 (2026-11-29)

- 명세서 v2 사본 `docs/spec-v2.md` 추가: v1 검토 권고와 "천재의 탄생" 규칙을 반영했습니다.
- 엔진 몸체 작업본 추가: 규칙, 수 생성, FEN·SAN, perft, UCI와 리그용 확장 명령, 노드 예산 시계, 계열 인터페이스와 `baseline` 계열.
- perft 리포트 도구와 `reports/m1-perft.md`, Ubuntu·Windows CI 설정 추가.

## 디렉터리 구조

```
engine/                 Rust 크레이트 (패키지 이름 cec-engine)
  src/                  규칙, 수 생성, UCI, 노드 시계, 계열 인터페이스
    family/             계열 구현: baseline (마일스톤 1 기준점), alphabeta (리그용 알파베타 가문),
                        common (가문 공용 부품), human (인간형), knowledge (지식형), mcts (MCTS 직관파),
                        planner (계획형)
    eval/               평가 함수 (마일스톤 1 간단판과 리그용 전체 평가, 지식형의 무거운 항목, 계획형의 계획)
  tests/                통합 테스트 (perft, 규칙, UCI, 실제 프로세스 구동, 알파베타·인간형·지식형·MCTS·계획형 가문)
    data/tactics.epd    전술 문제 40개 (스톡피시로 고르고 확인한 것)
  examples/             개발용 대국 도구 (abmatch: 프로필 두 개의 맞대결, evalmatch: 평가 비교)
tools/
  perft_report.py       perft 검증 보고서 생성 (표준 라이브러리만 사용)
  difftest.py           python-chess 와 무작위 대국 대조 (개발용)
  uci_conformance.py    UCI 프로토콜·노드 시계 적합성 검사 (개발용)
  rules_cases.py        손으로 만든 규칙 예외 사례와 추가 perft (개발용)
  oracle_check.py       python-chess 와 규칙 교차 검증, 간단판 (개발용)
  gen_magics.rs         매직 비트보드 상수 생성기 (개발용, 한 번만 실행)
  m2_*.py               마일스톤 2 측정 도구 8종 (아래 "측정 도구" 참고). --family 로 다른 가문도 잼
  m3_*.py               마일스톤 3 측정 도구 (환율, 가문 균형, 시험 리그, 가문 구별, 성향, 계획형 통계, 시험 선수)
  m2_engine_checks.py   알파베타 가문의 UCI 견고성·재현성·노드 장부 검사 (개발용)
  m2_runner_checks.py   실행기 검사: 예산, 판정, 엔진 오류, 이벤트, 재개, 측정 도구 (개발용)
  m2_search_probe.py    탐색과 평가 점검: 메이트, 대칭, 종반, 맞대결 (개발용)
  m2_tactics.py         전술 문제 모음을 스톡피시로 만들고 다시 확인 (개발용)
league/
  cec/                  경기 실행기 (Python 표준 라이브러리만 사용)
  tests/                실행기 테스트 (unittest)
config/league.toml      설정 파일 (B, 환율, 판정·이벤트 기준, 경로)
profiles/test/          시험 선수 8명과 심판 프로필 (JSON)
profiles/m3/            새 가문(human, knowledge, mcts, planner)의 시험 선수 8명씩과 시험 리그 명단 (tools/m3_profiles.py 가 만듦)
data/
  openings-provisional.json  임시 오프닝 모음
  m2/                   측정 도구의 SQLite 파일 (git 에 올리지 않음)
  m3/                   마일스톤 3 측정 도구의 SQLite 파일과 가문 구별 포지션·답 (git 에 올리지 않음)
docs/
  spec-v2.md            명세서 사본
  engine-interface.md   엔진 인터페이스 (프로필, 옵션, info string, 예산 규칙, 심판, 가문 팩). 실행기의 기준 문서
  db-schema.md          경기 기록 데이터베이스 구조
  m3-families.md        마일스톤 3 가문 설계 (공통 부품, 인간형, 지식형, MCTS, 계획형)
reports/
  m1-perft.md           마일스톤 1 perft 보고서
  m1-verification.md    마일스톤 1 검증 보고서 (검증 도구별 결과와 고친 문제)
  m2-search.md          마일스톤 2 알파베타 탐색 보고서 (보통 기능, 능력치 연결, 점검 대국)
  m2-alphabeta.md       마일스톤 2 알파베타 가문 보고서 (성향 선택, 재능과 약점, 가문 팩, 강도 점검)
  m2-eval.md            마일스톤 2 평가 함수 보고서 (묶음, 포지션 감각 단계표, 엔드게임 규칙)
  m2-verification.md    마일스톤 2 검증 보고서 (검증자 넷의 지적, 고친 것, 남은 것)
  m3-human.md           마일스톤 3 인간형 가문 보고서
  m3-knowledge.md       마일스톤 3 지식형 가문 보고서
  m3-mcts.md            마일스톤 3 MCTS 가문 보고서 (구현, 능력치·성향·팩 연결, 시험, 점검 대국, 약점)
  m3-planner.md         마일스톤 3 계획형 가문 보고서 (구현, 능력치·성향·팩 연결, 시험, 점검 대국, 약점)
.github/workflows/ci.yml  Ubuntu / Windows 빌드와 테스트
```

## 빌드

```
cd engine
cargo build --release
```

결과물은 `engine/target/release/cec-engine` (Windows 에서는 `cec-engine.exe`) 입니다.

## 테스트

```
cd engine
cargo test --release                 # 기본 테스트 (perft 는 약 500만 노드 이하 깊이까지)
cargo test --release -- --ignored    # 깊은 perft (시작 위치 깊이 6 등)
```

## perft 보고서

```
cd engine && cargo build --release && cd ..
python tools/perft_report.py --date 2026-11-29
```

`reports/m1-perft.md` 에 위치별·깊이별 기댓값, 측정값, 일치 여부(O/X), 시간, 초당 노드 수가 기록됩니다.
`--oracle` 옵션을 붙이면 python-chess 로 기댓값도 교차 검증합니다 (개발용 가상환경 `.venv` 필요).

## 검증 도구

릴리스 바이너리를 UCI 로 구동해서 python-chess 와 대조하는 개발용 검사입니다.
모두 저장소 루트에서 실행하고, 실패가 하나라도 있으면 종료 코드가 0 이 아닙니다.

```
.venv/bin/python tools/difftest.py --games 3000 --jobs 3   # 무작위 대국을 매 수마다 대조
.venv/bin/python tools/uci_conformance.py                  # UCI 프로토콜, 노드 시계, 견고성
.venv/bin/python tools/rules_cases.py                      # 규칙 예외 사례 191개와 추가 perft
```

결과 요약은 `reports/m1-verification.md` 에 있습니다.
python-chess 는 개발할 때만 쓰는 검증 도구이고, 제품 실행에는 필요하지 않습니다.

## 경기 실행기 (마일스톤 2 작업본)

`league/cec` 는 엔진 두 개와 심판 프로세스를 UCI 로 붙여 노드 예산 시계로 한 판을 두고, 결과를 SQLite 에 남기는
Python 패키지입니다. 실행에는 표준 라이브러리만 씁니다 (Python 3.11 이상). 명령은 `league/` 디렉터리에서 실행합니다.
설정은 `config/league.toml` 한 파일이고, 데이터베이스 구조는 `docs/db-schema.md` 에 있습니다.

### 한 판 두기

```
cd league
../.venv/bin/python -m cec play --white ../profiles/test/standard.json --black ../profiles/test/perfect.json \
    --opening 0 --seed 1 --referee every_move
```

수마다 선수 평가, 깊이, 사용 노드, 남은 예산, 심판 평가, 정확도 손실을 한 줄씩 찍고, 끝나면 결과와 종료 사유,
감지한 이벤트(블런더, 희생, 역전)를 보여줍니다.

- `--referee` 는 `every_move`(매 수 심판, 리그 방식), `on_demand`(선수 쪽 판정 조건이 맞은 수에서만), `off` 중 하나입니다.
- `--opening N` 은 오프닝 모음의 N 번째 포지션, `--fen` 은 직접 준 포지션에서 시작합니다. 둘 다 없으면 체스 시작 배치입니다.
- `--base-budget` 으로 B 를 바꾸고, `--db 파일 --run 이름` 을 주면 그 판을 SQLite 에 저장합니다.
- 시험 프로필의 가문은 `alphabeta` 입니다. `--family X` 는 선수의 가문만 바꾸고, 심판은 언제나 알파베타 심판 프로필입니다.
  심판의 가문까지 바꾸려면 `--referee-family X` 를 따로 줍니다(알파베타가 없는 빌드를 시험할 때 `--family baseline --referee-family baseline`).

### 여러 판 동시에 두기

작업 목록을 JSON 파일로 주면 작업 프로세스 여러 개가 나눠 둡니다. 선수는 프로필 파일 경로나 프로필 내용으로 적습니다.

```
[
  {"job_id": "demo/0001", "white": "profiles/test/standard.json", "black": "profiles/test/all15.json",
   "opening": {"fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"}, "seed": 11},
  {"job_id": "demo/0002", "white": "profiles/test/all15.json", "black": "profiles/test/standard.json",
   "opening": {"fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"}, "seed": 12}
]
```

```
cd league
../.venv/bin/python -m cec batch jobs.json --db ../data/demo.sqlite --run demo --jobs 3
```

- 같은 `--run` 이름으로 다시 실행하면 끝난 판(`job_id`)은 건너뛰고 나머지만 둡니다.
- 실행 하나는 만들 때의 설정에 묶입니다. 기준 예산, 환율, 재능 배율, 판정 기준이 다른 설정으로 같은 실행을 열거나,
  `job_id` 는 같은데 내용(프로필, 예산 배율, 시드 등)이 다른 작업을 넣으면 건너뛰지 않고 오류로 멈춥니다.
  다른 조건의 판이 한 실행에 섞이는 일을 막기 위해서입니다. 그럴 때는 실행 이름이나 파일을 새로 정합니다.
- 프로필에는 `family` 가 꼭 있어야 하고 값은 모두 범위 안이어야 합니다. 엔진이 고쳐 읽어야 하는 프로필은 두기 전에 거부합니다.
- 실행기만 강제로 꺼도(`kill -9`) 작업 프로세스와 엔진 프로세스가 남지 않습니다.
- 판은 작업 내용과 시드만으로 정해지므로 `--jobs` 가 1 이든 3 이든 저장되는 기보가 같습니다.
- `--jobs` 를 생략하면 CPU 코어 수 − 1 입니다.
- 엔진 실행 파일이 바뀐 채로 같은 실행을 이으려 하면 멈춥니다 (`--allow-build-change` 로 풀 수 있음).

### 오프닝 모음 만들기

```
cd league
../.venv/bin/python -m cec openings --count 240 --seed 2026 --jobs 2      # data/openings-provisional.json
../.venv/bin/python -m cec openings --count 1200 --seed 2026 --out ../data/openings.json
../.venv/bin/python -m cec openings --verify                               # 지금 심판으로 다시 확인
```

체스 시작 배치에서 4, 6, 8수(백·흑이 2~4번씩)를 심판 평가가 최선과 0.3폰 이내인 수 가운데 시드로 골라 두고, 같은 포지션을 빼고,
마지막 포지션의 심판 평가가 ±0.5폰 이내인 것만 남깁니다. 후보 수 하나하나와 마지막 포지션을 모두 심판 예산(8B 노드)으로 평가합니다.
중간에 꺼도 이어서 만들고, `--jobs` 와 무관하게 같은 모음이 나옵니다.

- 오프닝 모음은 그것을 만든 심판에게만 유효합니다. 엔진 빌드가 바뀌면 `--verify` 로 마지막 포지션을 다시 평가해서
  ±0.5폰을 벗어난 것을 뺍니다(240개에 약 1분). 200개 아래로 줄면 새로 만들어야 합니다.
- 측정 도구는 지금 심판(가문과 엔진 실행 파일)으로 만들거나 확인하지 않은 모음에서는 실행을 거부합니다
  (`--allow-stale-openings` 로 풀 수 있고, 그러면 리포트 머리에 그 사실이 적힙니다).

### PGN 으로 내보내기

```
cd league
../.venv/bin/python -m cec pgn --db ../data/demo.sqlite --run demo --out demo.pgn
```

저장된 판을 PGN 으로 씁니다. 수마다 선수 평가/깊이, 사용 노드, 심판 평가가 주석으로 붙습니다 (`--no-comments` 로 뺌).

### 측정 도구

모두 저장소 루트에서 실행합니다. 공통 옵션은 `--games`(판 수), `--jobs`(동시 경기 수, 기본 3), `--seed`, `--base-budget`,
`--family`, `--db`, `--report` 이고, 끊겼다 다시 실행하면 끝난 판을 건너뜁니다. 결과는 `reports/m2-*.md` 에 한국어 리포트로 남고,
기보는 `data/m2/*.sqlite` 에 쌓입니다.

- **설정이 바뀌면 새로 둡니다.** 도구의 실행 이름에는 설정(B, 환율, 재능 배율, 판정 기준, 심판), 실행 시드, 가문 지정,
  오프닝 모음의 요약값이 붙습니다. 같은 설정으로 다시 돌리면 이어서 두고, 설정을 바꿔 돌리면 예전 판을 읽지 않고 새로 둡니다.
- **판 수 늘리기(명세의 측정 규칙).** Elo 기준이 걸린 대진은 95% 구간이 기준선에 걸치면 판 수를 두 배씩, 최대 1,600판까지 늘립니다.
  한 대진에서 오프닝을 두 번 쓰지 않으므로 오프닝 240개로는 480판이 한계이고, 그 한계에서도 걸쳐 있으면 "판정 보류"로 적습니다.

| 도구 | 재는 것 | 리포트 |
|---|---|---|
| `tools/m2_stability.py` | 무작위 프로필 자체 대국에서 불법수·크래시·응답 없음·예산 부족패·내부 오류, 수마다의 노드 장부. 기본 5,000판(완료 조건) | `reports/m2-stability.md` |
| `tools/m2_stockfish_external.py` | 외부 UCI 도구(python-chess)로 스톡피시와 둔 판의 불법수·크래시·응답 없음. 고정 노드, 고정 깊이, 수당 시간, 실제 시계를 돌아가며 씀. 기본 1,000판 | `reports/m2-stockfish-external.md` |
| `tools/m2_repro.py` | 같은 판을 두 번, 동시 1판과 3판, 심판을 켠 판과 끈 판에서 수·평가값·노드가 같은지 | `reports/m2-repro.md` |
| `tools/m2_bcal.py` | B 사다리마다 표준 선수의 스톡피시 환산 Elo, 1900 에 가장 가까운 B | `reports/m2-bcal.md` |
| `tools/m2_sensitivity.py` | 능력치별 1 대 20, 1 대 10, 10 대 20 의 Elo 차 (400판, 1 대 20 의 구간이 40 이나 250 에 걸치면 1,600판까지) | `reports/m2-sensitivity.md` |
| `tools/m2_band.py` | 매 수 심판으로 무승부율, 판당 블런더·희생·역전 수, 정규 리그 720판 예상 시간 | `reports/m2-band.md` |
| `tools/m2_referee.py` | 심판 대 만점 선수의 승점, 판정된 판을 그 판의 심판끼리 끝까지 두었을 때 뒤집히는 수 (서로 다른 판으로 기권 500건, 무승부 200건을 채워야 판정) | `reports/m2-referee.md` |
| `tools/m2_talent.py` | 간판 성향을 켠 각성 프로필의 만점 선수 대비 Elo (사다리 측정), `--calibrate` 로 목표에 맞는 예산 배율 찾기 | `reports/m2-talent.md` |

```
.venv/bin/python tools/m2_stability.py --jobs 3                     # 5,000판. 빌드를 바꾼 뒤의 재확인은 --games 500
.venv/bin/python tools/m2_stockfish_external.py --jobs 2            # 1,000판
.venv/bin/python tools/m2_repro.py --games 100 --jobs 3
.venv/bin/python tools/m2_bcal.py --b-list 5000,10000,20000,40000 --games 200
.venv/bin/python tools/m2_sensitivity.py --games 400
.venv/bin/python tools/m2_band.py --games 240
.venv/bin/python tools/m2_referee.py --games 200
.venv/bin/python tools/m2_talent.py --games 400
.venv/bin/python tools/m2_talent.py --calibrate 2 --games 200
```

### 마일스톤 3 측정 도구

나머지 네 가문(`human` 인간형, `knowledge` 지식형, `mcts` 직관파, `planner` 계획형)을 위한 도구입니다. 틀은 마일스톤 2 도구와 같습니다:
이어서 돌리기, 설정 요약값이 붙은 실행 이름, 95% 구간, 기준선에 걸치면 판 수를 두 배씩 최대 1,600판, 한 대진에서 오프닝을 두 번 쓰지 않음,
엔진 빌드 해시·B·환율·판 수가 적힌 한국어 리포트. 가문 목록은 `--families`(쉼표 목록, 또는 `league`)로 주고, 기본값은
`config/league.toml` 의 `[families] league` 입니다. 기록은 `data/m3/`, 리포트는 `reports/m3-*.md` 에 남습니다. 심판은 모든 판에서 알파베타 심판입니다.
설계와 판정 기준은 `docs/m3-families.md` 12절에 있습니다.

| 도구 | 재는 것 | 리포트 |
|---|---|---|
| `tools/m3_rates.py` | 가문마다 표준 선수를 예산 0.25·0.5·1·2·4배로 두고 이웃끼리 400판, 알파베타 1배와 40판씩 시험 대국 뒤 50%에 가장 가까운 점에서 400판. 모든 판을 한 번에 맞춘 곡선에서 알파베타 1배와 같아지는 배율(제안 환율)과 부트스트랩 95% 구간, 제안 환율로 0.5배·2배에서 예상 차 150 이내인지. 설정에 붙일 `[budget.exchange_rate]` 블록을 출력(설정은 고치지 않음) | `reports/m3-rates.md` |
| `tools/m3_balance.py` | 가문별 표준 선수가 쌍마다 400판, 가문별 Elo 의 최고와 최저 차 100 이내. 예산 0.5배·2배와 만점 선수는 150 이내 (`--mult 0.5`, `--mult 2`, `--level perfect` 로 하나만) | `reports/m3-balance.md` |
| `tools/m3_league.py` | 시험 리그 15명(가문 5 × 능력치 5·10·15), 쌍마다 흑백 2판 × 오프닝을 바꿔 4라운드(840판), 리그 판정과 매 수 심판. 무승부율 15~40%, 판당 확정 이벤트 1~4건, 정규 리그 720판 예상 시간, 가문별·선수별 성적 | `reports/m3-league.md`, 기보 `data/m3/league.sqlite` |
| `tools/m3_distinct.py` | `--build`: 시험 리그 기보에서 판마다 4개 이하, 기보 16수 이후 포지션 2,000개를 고정(합법수 하나와 심판 최선·차선 2폰 이상 차이는 뺌). `--run`: 잡음 없는 가문별 표준 선수의 0.5·1·2배 수를 모아 가문 쌍 10개의 일치율 70% 이하, 같은 가문 0.5배 대 2배 일치율보다 10%포인트 이상 낮은지. `--awakened`: 각성 선수가 자기 가문 만점 선수와 가장 많이 일치하는지. 계획형 통계 포함 | `reports/m3-distinct.md` |
| `tools/m3_style.py` | 가문과 축마다 +2·−2 선수가 다섯 가문의 표준 선수와 80판씩, 명세 표의 통계가 기대한 방향으로 p < 0.01 인 조합이 30개 중 27개 이상인지. `--loss`: 성향 손실 선수(기본 8명, `--loss-set both` 면 14명)가 같은 가문 성향 0 선수에게 잃는 Elo 50 이내 | `reports/m3-style.md`, `reports/m3-style-loss.md` |
| `tools/m3_plans.py` | 저장된 기보에서 계획형의 계획 유지 길이, 계획별 쓰임, 판당 계획 변경, 계획에 맞는 수의 비율 (판정 없음) | `reports/m3-plans.md` |
| `tools/m3_profiles.py` | `profiles/m3/` 의 시험 선수와 시험 리그 명단을 만들거나(`--write`) 생성기와 같은지 확인(`--check`) | |

```
.venv/bin/python tools/m3_rates.py --jobs 3                       # 네 가문의 환율 곡선
.venv/bin/python tools/m3_balance.py --jobs 3                     # 1배, 0.5배, 2배, 만점 선수
.venv/bin/python tools/m3_league.py --jobs 3                      # 시험 리그 840판
.venv/bin/python tools/m3_distinct.py --build --run --awakened --jobs 3
.venv/bin/python tools/m3_style.py --jobs 3
.venv/bin/python tools/m3_style.py --loss --jobs 3
.venv/bin/python tools/m3_plans.py
```

마일스톤 2 도구는 `--family` 로 가문마다 돌립니다. 새 가문을 주면 기본 DB 는 `data/m3/<도구>.sqlite`, 리포트는 `reports/m3-<도구>-<가문>.md` 입니다.

```
.venv/bin/python tools/m2_sensitivity.py --family human --games 400      # 가문별 민감도 표
.venv/bin/python tools/m2_talent.py --family mcts --games 400            # 가문별 재능 검증 (--calibrate 로 배율 맞추기)
.venv/bin/python tools/m2_stability.py --family planner --jobs 3         # 가문당 5,000판
.venv/bin/python tools/m2_stability.py --families league --games 500     # 판마다 양쪽 가문도 뽑음 (가문당 조건에는 세지 않음)
.venv/bin/python tools/m2_repro.py --family knowledge --games 100
.venv/bin/python tools/m2_stockfish_external.py --family human --jobs 2
.venv/bin/python tools/m2_referee.py --family mcts --skip-flips          # 심판 대 그 가문의 만점 선수 200판
```

작게 시험할 때는 `--games 2 --max-games 2 --base-budget 300 --jobs 1 --allow-stale-openings` 처럼 판 수 상한도 함께 주고,
`--db <스크래치>/x.sqlite --report <스크래치>/x.md` 로 정식 기록과 따로 둡니다. `m3_distinct.py --build` 와 `m3_plans.py` 는
한 DB 에 이름이 맞는 실행이 둘 이상이면 섞지 않고 멈춥니다(실행 이름을 정확히 주거나, 시험에서만 `--pool-runs`).
판정 대국(설계 13절)은 `tools/m3_gate.py`(예: `--families mcts --games 40`), 가문별 초당 노드·메모리·종반 마무리·알파베타 동일성은
`tools/m3_engine_checks.py --only speed,memory,convert,identical --ref-engine <병합 기준점 빌드>` 입니다.
`--max-games` 를 주지 않으면 2판짜리 대진도 구간을 모르므로 판 수 늘리기 규칙에 따라 오프닝이 허락하는 데까지 늘어납니다.
`tools/m3_distinct.py` 의 차선 탐색은 엔진의 `go searchmoves` 가 필요합니다. 지원하지 않는 빌드로 시험할 때만 `--allow-no-searchmoves` 를 줍니다.

### 명세에서 실행기가 구체화한 부분

명세서에 글로만 적힌 규칙 가운데 실행기가 정해서 구현한 세부입니다. 값은 모두 `config/league.toml` 에 있습니다.

- **기권 판정:** 수마다 "심판 평가가 한쪽 5폰 이상 유리하고, 불리한 쪽이 마지막으로 낸 자기 평가도 3폰 이상 불리"인지 보고, 10수 연속이면 후보가 됩니다.
- **무승부 판정:** 그 판의 81번째 수부터 세기 시작해 20수 연속이면 후보가 됩니다. 가장 빠른 판정은 100번째 수입니다.
  수 번호는 오프닝 수순을 포함해 체스 시작 배치에서 셉니다(오프닝 FEN 의 수 번호에서 읽습니다). 500수 상한도 같습니다.
- **재확인:** 후보가 되면 그 포지션을 심판 예산의 8배로 다시 탐색합니다. 조건이 깨지면 연속 수 세기를 0 에서 다시 시작합니다.
- **심판 `off`:** 심판 프로세스는 합법수와 종료 판정만 맡고 평가하지 않습니다. 평가가 없으므로 기권·무승부 판정도 하지 않습니다.
- **엔진 오류:** 불법수와 예산 초과는 즉시 패배입니다. 응답 없음, 크래시, 노드 수가 빠진 응답은 같은 시드로 한 번 다시 두고, 또 나면 패배입니다. 심판 쪽이 두 번 실패하면 그 판은 기록하지 않고 다음 실행 때 다시 둡니다.
  엔진이 `info string internal error ...` 를 내고도 합법수를 답하면 판은 계속 두되 엔진 오류(`internal_error`)로 기록하고, 안정성 검사는 이것도 오류로 셉니다.
- **수당 실제 시간 상한:** 30초 + (그 수에 쓸 수 있는 최대 노드 ÷ 초당 2만 노드) 입니다.
- **희생:** 기물 합은 "직전 2수 동안 기물 변화가 없는 포지션"끼리 비교하고, 심판 평가가 0.2폰 넘게 떨어지지 않으면 유지된 것으로 봅니다. 상대가 승급해서 생긴 차이는 희생으로 세지 않습니다.
  체크메이트로 끝난 포지션은 바로 비교 지점으로 칩니다. 퀸을 내주고 다음 수에 메이트를 내는 희생도 그래서 잡힙니다.
  심판이 이미 내다본 손실도 희생이 아닙니다. 갇힌 기물이 몇 수 뒤에 잡히면 기물 합은 줄고 평가는 그대로라서 명세의 글자대로는 희생이 되는데, 실제 대국에서 잡힌 희생 후보 대부분이 이런 경우였습니다. 그래서 희생 수 직전의 심판 평가가 그쪽 기물 합보다 "잃은 기물의 절반" 넘게 낮았으면 뺍니다(`sacrifice_priced_in_permille`).
- **정확도 손실:** 메이트 평가 때문에 평균이 튀지 않도록 심판 평가를 ±10폰으로 자른 뒤 뺍니다.
- **심판 프로세스:** 탐색을 시킬 때마다 `ucinewgame` 을 먼저 보내 표를 비웁니다.
- **심판의 가문 팩:** 2차 각성 이상인 선수가 낀 판에서는 심판이 항상 팩을 켭니다. 세기는 그 차수의 기본값(2차 2단계, 3차 3단계)과 선수 자신의 팩 세기 중 큰 값입니다.
- **간판 성향:** 각성 선수의 프로필은 `profiles.apply_signature_style` 로 만듭니다. 절댓값이 가장 큰 성향 축을 같은 부호의 ±2.00 으로 올리고(같으면 축 순서가 앞인 것), 원래 성향은 `base_personality` 에 남깁니다. 축이 모두 0 이면 올리지 않습니다.

### 실행기 테스트

```
cd league
../.venv/bin/python -m unittest discover -s tests
```

단위 테스트(예산, 시드, Elo 계산, 판정과 이벤트 규칙, 저장)와, `baseline` 가문으로 실제 대국을 두는 통합 테스트입니다.
`tests/test_verification.py` 는 마일스톤 2 검증에서 나온 지적마다 하나씩 둔 재발 방지 테스트입니다.
`tests/test_m3.py` 는 마일스톤 3 실행기와 도구의 테스트입니다(가문 목록, 계획 줄과 계획 통계, 성향 통계와 검정, 환율 계산과 부트스트랩,
가문 구별 일치율, 시험 리그 대진표, 그리고 `alphabeta`·`baseline` 가문으로 아주 작게 돌리는 m3 도구 전부).
엔진 실행 파일이 없으면 통합 테스트는 건너뜁니다. 다른 실행 파일로 시험하려면 환경 변수 `CEC_ENGINE` 에 경로를 넣습니다.

## UCI 옵션

| 이름 | 종류 | 기본값 | 설명 |
|---|---|---|---|
| `Hash` | spin (MB, 1~1024) | 16 | 계열이 쓰는 해시 테이블 크기 |
| `NodeClock` | check | false | true 면 `wtime/btime/winc/binc` 를 밀리초가 아니라 노드 수로 해석 |
| `DrawScore` | spin (-10000~10000) | 0 | 엔진 자신의 관점에서 본 무승부의 가치 (센티폰) |
| `Seed` | string (u64 십진수) | 0 | 유일한 난수 원천 |
| `Profile` | string | 비어 있음 | JSON 프로필 파일 경로 또는 `{` 로 시작하는 인라인 JSON |
| `BaseBudget` | spin (100~100000000) | 20000 | 리그의 기준 예산 B (수당 노드 수). 알파베타 가문이 선수의 표 크기와 오프닝 지식 탐색의 상한(8B)을 여기서 정합니다 |

프로필에서 범위를 벗어난 값은 범위 안으로 자르고(64비트에 담기지 않는 정수도 마찬가지), 형식이 틀린 값은 기본값으로 바꿉니다.
그때마다 `info string profile: abilities.vision 25 clamped to 20` 같은 줄로 알립니다.
JSON 자체가 깨졌거나 `family` 가 없는 가문이면 `info string profile error: ...` 를 내고 이전 프로필을 그대로 씁니다.

## 리그용 UCI 확장 명령

`d` 와 `perft` 를 빼면 모두 명령 이름으로 시작하는 한 줄로 답합니다.

| 명령 | 응답 |
|---|---|
| `d` | 사람이 읽는 판 그림, `fen ...`, `key <해시>` |
| `fen` | `fen <현재 위치의 FEN>` |
| `legal` | `legal <사전순으로 정렬한 합법 수들>` (없으면 `legal` 만) |
| `status` | `status <ongoing\|checkmate\|stalemate\|draw_insufficient\|draw_50move\|draw_repetition>` |
| `san` | `san <기준 위치부터 둔 모든 수의 SAN>` |
| `perft N`, `go perft N` | 루트 수별 `<수>: <개수>` 줄들, 빈 줄, `Nodes searched: <합계>` |
| `eval` | `eval <둘 차례 쪽 관점의 정적 평가값(센티폰)>`. 프로필의 성향은 둘 차례 쪽 선수의 것으로 봅니다 |

## `go`, `stop`, `quit` 의 동작

- 한도가 빠진 `go` 는 스스로 끝납니다.
  - `NodeClock=true` 인데 `nodes`, 둘 차례 쪽 시계, `depth`/`mate`, `infinite` 가 모두 없으면
    노드 예산이 0 인 것으로 보고 탐색 없이 합법 수를 바로 답합니다 (`movetime` 은 이 모드에서 무시).
  - 벽시계 모드에서 상대 쪽 시계만 온 경우에는 남은 시간이 0 인 것으로 보고 최소 시간(1 ms)만 씁니다.
  - `go infinite` 와, 벽시계 모드에서 아무 한도도 없는 `go` 만 `stop` 이 올 때까지 탐색합니다.
  - `go mate N` 은 깊이 2N 탐색으로 처리합니다.
- `stop` 은 그 줄 바로 앞에 읽은 `go`/`perft` 하나만 멈춥니다. 대기열에 있는 더 앞의 명령은 그대로 실행됩니다.
- `quit` 과 입력의 끝(EOF)은 앞서 읽은 명령을 버리지 않습니다. 순서대로 마저 실행한 뒤 끝납니다.
  다만 그 뒤로는 `stop` 을 보낼 수 없으므로 엔진이 남은 일을 **노드 수로** 제한합니다.
  시간이 아니라 노드 수라서 같은 스크립트는 언제 돌려도 같은 출력을 냅니다.

  | 입력이 끝난 방식 | 탐색 한 번 | perft 한 번 |
  |---|---|---|
  | `quit` | 1,048,576 노드 | 67,108,864 노드 |
  | EOF (`quit` 없이 끝남) | 1,048,576 노드 | 268,435,456 노드 |

  자기 노드 한도가 1,048,576 이하인 탐색은 영향을 받지 않습니다.
  한도에 걸리면 `info string input ended: ...` 또는 `info string perft aborted: input ended ...` 로 알립니다.
  더 큰 작업은 결과(`bestmove`, `Nodes searched`)를 받을 때까지 입력을 열어 두면 됩니다
  (`tools/perft_report.py` 가 그렇게 합니다). 한 수의 허용량이 1,048,576 노드를 넘는 대국도 마찬가지입니다.
- 출력 쪽 파이프가 닫히면(읽는 쪽이 사라지면) 하던 일을 즉시 멈춥니다.

## 노드 예산 시계

- 노드 1개 = 탐색이 들어간 위치 1개 (주 탐색과 정지 탐색의 모든 `make_move`).
- `go nodes N` 은 절대 상한입니다. 보고되는 노드 수는 N 을 넘지 않고, N 이 1 이어도 합법 수를 돌려줍니다.
- `NodeClock=true` 이면 남은 예산에서 한 수의 상한을 정합니다. 이 모드에서는 벽시계를 전혀 보지 않습니다.
  - `baseline`: `남은 노드/30 + 증가분*3/4` (1 이상, 남은 노드 이하). 마일스톤 1 규칙 그대로입니다.
  - `alphabeta`: `min(남은 노드, 남은 노드/k + 증가분)`, k = 30 + 7.5 × 예산 습관 (습관 −2 는 15, 0 은 30, +2 는 45).
- `bestmove` 바로 앞의 `info` 줄에 그 탐색이 쓴 정확한 노드 수가 들어 있습니다.

## 알파베타 가문 (마일스톤 2 작업본)

프로필의 `"family": "alphabeta"` 로 고르는 리그용 가문입니다. `baseline` 은 기준점으로 그대로 남아 있습니다.

- 실행기가 기준으로 삼는 문서는 `docs/engine-interface.md` 입니다. 프로필, 옵션, `info string` 키, 예산 규칙, 심판 사용법이 모두 거기 있습니다.
- 설계와 측정값은 `reports/m2-search.md` (보통 기능과 능력치)와 `reports/m2-alphabeta.md` (성향 선택, 재능, 가문 팩)에 있습니다.

### 프로필

값은 모두 정수입니다. 없는 항목은 기본값(능력치 10, 성향 0)을 씁니다.

```json
{"name": "선수 이름", "family": "alphabeta",
 "abilities": {"calc": 10, "vision": 10, "focus": 10, "mental": 10, "opening": 10,
               "endgame": 10, "positional": 10, "memory": 10, "diligence": 10},
 "personality": {"aggression": 0, "materialism": 0, "structure": 0,
                 "trade": 0, "contempt": 0, "budget_habit": 0},
 "talent": {"stage": 0, "pack_level": 0, "flaw": "none", "style_window_cp": 20},
 "referee": false,
 "eval_weights": {"mobility": 1000}}
```

- 능력치는 1~20, 성향은 −200~200(−2.00~+2.00의 100배), `eval_weights` 는 평가 묶음별 배율(천분율)입니다.
- `talent.stage` 가 1 이상이면 능력치가 모두 20인 것처럼 둡니다. 약점(`flaw`)만 남습니다:
  `glass_mental`(멘탈 6, 자기 평가 −60 센티폰부터 흔들림), `endgame`(엔드게임 지식 3), `budget_binge`(예산 습관 −2).
- `"referee": true` 는 심판입니다. 능력치 20, 성향·잡음 없음, 무승부 0점이고, 탐색마다 표를 비웁니다. 표 크기도 노드 한도에서 나옵니다.
  그래서 답은 (기보를 포함한 포지션, 노드 한도, `pack_level`)만으로 정해집니다. `Seed`, `DrawScore`, `BaseBudget` 은 보지 않습니다.
  `Hash` 가 "노드 한도 ÷ 2"칸보다 작을 때만 답이 `Hash` 에 따라 달라지므로(기본 16MB 는 약 210만 노드까지 괜찮음) `Hash` 는 리그 안에서 고정합니다.
- `calc` 은 실행기가 예산에 곱하는 값이라 엔진은 읽지 않습니다. `diligence` 도 1단계에서는 쓰지 않습니다.

### 능력치가 바꾸는 것

| 능력치 | 엔진에서 바뀌는 것 |
|---|---|
| 시야 `vision` | 한 포지션에서 살펴보는 조용한 수의 개수. 20이면 전부 보고, 낮을수록 순서가 뒤인 조용한 수를 아예 보지 않습니다. 10 미만이면 킬러 수도 하나만 기억합니다 |
| 집중력 `focus` | 평가값과 루트 후보 점수에 섞는 잡음의 크기. 20이면 없습니다. 잡음은 (시드, 선수의 색, 포지션 해시)로 정해져서 같은 판은 똑같이 재현됩니다 |
| 멘탈 `mental` | 직전 자기 평가가 −150 센티폰 이하이거나 남은 예산이 그 판 기본분의 20% 미만일 때 더해지는 잡음. 20이면 없습니다 |
| 기억력 `memory` | 전치표와 히스토리 표의 크기. 1이면 B/64칸, 20이면 4B칸이고 그 사이는 로그 눈금입니다 (`Hash` 옵션이 상한) |
| 오프닝 지식 `opening` | 자기 차례 0~8번 동안 심판 설정과 8B 노드로 찾은 수를 예산 소모 없이 둡니다 |
| 포지션 감각 `positional` | 평가 함수에서 켜지는 판단 항목과 정밀도. 지식 단계표(1~20단계)에서 10~20은 같은 단계, 1~10은 6~10단계를 두 칸씩 씁니다 |
| 엔드게임 지식 `endgame` | 아는 종반 규칙의 수(20개 중). 10보다 낮으면 종반 평가도 일부만 씁니다. 1은 종반을 중반처럼 평가하고, 10부터 전부 씁니다 |

- 그 판의 기본분은 `ucinewgame` 뒤 첫 `go` 에 온 자기 쪽 남은 예산으로 봅니다.
- 흔들리는 수에는 `info string tilt=score`(또는 `budget`, `score+budget`) 줄이 붙습니다.
- 무승부 회피(`contempt`)는 무승부 가치를 옮깁니다. +2면 무승부를 −30 센티폰으로, −2면 +30 센티폰으로 보고, 여기에 `DrawScore` 옵션을 더합니다.

### 오프닝 지식으로 둔 수

실행기는 판마다 `position fen <오프닝 FEN> moves <둔 수들>` 로 포지션을 주므로, 자기 차례 번호는 기보 길이 ÷ 2 입니다.
이 번호가 오프닝 지식이 정한 수(오프닝 1은 0번, 10은 4번, 20은 8번)보다 작으면 오프닝 지식 탐색을 합니다.
이때 `bestmove` 앞의 출력은 다음과 같습니다. 마지막 `info` 줄의 노드 수가 0이라 예산에서 빠지지 않습니다.

```
info string family=alphabeta
info string stop=nodes
info string style=best window=20 candidates=2 depth=5
info string book=1 realnodes=160000
info depth 8 score cp 26 nodes 0 nps 0 time 148 pv e2e4 e7e5 ...
bestmove e2e4
```

`book` 줄은 항상 마지막 `info` 줄 바로 앞에 옵니다. 오프닝 지식 수에도 성향 선택이 있으므로 `style` 줄이 함께 나옵니다.

### 성향에 따른 수 선택

심판이 아닌 모든 탐색은 끝에 성향으로 수를 고릅니다.

- 탐색 도중 "최선과 0.2폰 이내"인 루트 수(후보)를 따로 다시 탐색해 점수를 확인합니다. 이 노드도 예산에서 나갑니다.
  성향이 모두 0인 선수도 같은 탐색을 하므로 비용은 누구에게나 같습니다.
- 후보 탐색은 그 수 예산의 앞쪽 1/4에서 끝난 반복에서만 합니다. 그 뒤의 더 깊은 반복에서 창 밖으로 밀려난 후보는 지웁니다.
- 최선 수와 남은 후보 가운데 성향 적합도가 가장 높은 수를 둡니다. 적합도가 같으면 최선 수를 둡니다.
- 자기 평가가 ±2폰을 넘거나 메이트가 보이면 선택을 끄고 최선을 둡니다.
- 수마다 `info string style=...` 줄이 붙습니다.
- 성향은 평가 가중치도 바꿉니다. 공격성만은 자기 쪽 항목과 상대 쪽 항목을 반대로 움직입니다: +2 면 자기가 거는 킹 공격 1.5배·자기 킹에 걸린 공격 0.5배,
  −2 면 그 반대라서 자기 킹 안전을 더 무겁게 봅니다. 그래서 탐색은 루트에서 둘 차례인 쪽을 그 선수로 삼아 트리 전체를 평가합니다.

```
info string style=best window=20 candidates=3 depth=5                        후보 3개, 최선을 둠
info string style=pick window=20 candidates=3 depth=5 best=g1f3 bestcp=34    최선(g1f3) 대신 후보를 둠
info string style=off reason=score                                           자기 평가가 ±2폰 밖이라 끔
```

### 재능과 가문 팩

- `talent.stage` 가 1 이상이면 능력치가 모두 20처럼 동작하고, 근소한 후보 폭이 차수에 따라 25, 30, 35 센티폰으로 넓어집니다.
- 약점은 각성 중에만 작용합니다. `glass_mental` 은 멘탈 6과 기준 −60 센티폰, `endgame` 은 엔드게임 지식 3, `budget_binge` 는 예산 습관 −2 입니다.
- 간판 성향(가장 큰 성향 축을 ±2 로 올리기)은 실행기가 프로필을 만들 때 넣습니다 (`league/cec/profiles.py` 의 `apply_signature_style`).
- `talent.pack_level` 1~3 은 가문 팩을 켭니다. 보통 알파베타에 없는 가지치기, 연장, 수 정렬을 세 단계로 더해 같은 노드로 더 깊이 읽습니다.
  0 이면 보통 탐색과 완전히 같습니다. 단계별 기능과 측정값은 `docs/engine-interface.md` 12절과 `reports/m2-alphabeta.md` 에 있습니다.
- 심판도 프로필의 `pack_level` 을 따릅니다. 2차 각성 이상인 선수가 낀 판에서는 실행기가 심판의 값을 올립니다(2차면 2 이상, 3차면 3).
- 팩의 가지치기는 이미 결정된 포지션(정적 평가 ±10폰 이상)에서는 정적 평가에 기대는 규칙을 끄고, 상대의 마지막 기물을 잡는 수는 정지 탐색에서 건너뛰지 않습니다.
  이긴 포지션의 짧은 메이트와 마지막 기물을 따는 수를 놓치지 않기 위해서입니다.

### 개발용 맞대결 도구

프로필 두 개를 엔진 안에서 바로 맞붙여 점수와 Elo 차를 냅니다. 심판과 기록 없이 강도만 빠르게 볼 때 씁니다.

```
cd engine
cargo run --release --example abmatch -- \
    --a '{"family":"alphabeta","abilities":{"vision":20,"opening":1}}' \
    --b '{"family":"alphabeta","abilities":{"vision":1,"opening":1}}' \
    --games 200 --nodes 20000 --threads 2
```

- `--nodes N` 대신 `--clock B` 를 주면 노드 예산 시계(기본분 30B, 추가분 B/2)로 둡니다.
- `--nodes-a N`, `--nodes-b N` 은 한쪽의 수당 노드만 바꿉니다 (예산 4배, 16배 비교).
- `--skip K` 는 K번째 오프닝부터 씁니다. 긴 맞대결을 여러 번에 나눠 돌릴 때 씁니다.
- `--no-swap` 은 오프닝마다 한 판만, A가 먼저 두게 합니다(종반 마무리 확인용). `--print-games` 는 판마다 결과를 찍습니다.
- `cargo run --release --features tuning --example abmatch -- ...` 로 빌드하면 개발용 옵션이 더 생깁니다.
  `--pack-mask L=MASK` 는 가문 팩 L단계의 기능 묶음을 비트 마스크로 바꾸고, `--no-style-choice` 는 성향 선택만 끕니다.
  `--mcts KEY=VALUE` 는 MCTS 가문의 손잡이(`count=rewalk|leafonly`, `reuse=0|1`, `expand=0|1`, `mix=<천분율>`, `cpuct=<n>`, `fpu=<n>`)를 바꿉니다.
  `tuning` 기능은 리그용 빌드에는 넣지 않습니다.

### 전술 문제 모음

`engine/tests/data/tactics.epd` 에 2수·3수 메이트 18개와 기물을 따는 문제 22개가 있습니다.
스톡피시 16으로 후보를 고른 뒤 다시 확인했고, 이 엔진이 푼 문제만 고른 것이 아닙니다.
메이트 문제는 양쪽의 모든 수를 직접 따져서 정답 수가 맞는지 확인하고, 기물 문제는 스톡피시 깊이 18로 확인합니다.

```
.venv/bin/python tools/m2_tactics.py verify engine/tests/data/tactics.epd   # 다시 확인 (약 1분 30초)
.venv/bin/python tools/m2_tactics.py build --out 새파일.epd                   # 새로 만들기
```

## 인간형 가문 (마일스톤 3 작업본)

프로필의 `"family": "human"` 으로 고르는 선택 탐색(섀넌 B형) 가문입니다. 루트 아래 포지션마다 수를 두지 않고 매기는 싼 점수로
조용한 수 몇 개만 골라 깊게 읽습니다. 잡는 수, 퀸 승급, 조용한 체크 앞 3개, 전치표 수는 항상 읽고, 고르지 않은 조용한 수는 보지 않습니다.
그래서 같은 노드로 알파베타보다 깊이 읽고, 싼 점수가 낮게 본 조용한 수(조용한 방어, 조용한 결정타)를 놓칩니다.

- 시야가 조용한 후보 수 K를 정합니다: 시야 1은 2개, 10은 5개, 20은 8개이고 루트는 K + 2개입니다.
- 평가 함수, 정지 탐색, 루트의 후보 탐색과 성향 선택, 오프닝 지식 수, 심판, 재능 규칙은 알파베타 가문과 같은 부품을 씁니다.
- 후보가 모두 메이트를 당하면 버린 수를 더 읽습니다(트리 안과 루트 모두). 보지 않은 수 때문에 없는 메이트를 보고하지 않기 위해서입니다.
- 가문 팩: 1단계는 성향 선택 뒤에 고른 수를 상대의 모든 응수에 대해 검산하고(허용량의 12.5%), 2단계는 버린 후보를 얕게 다시 보고, 3단계는 둘을 강화합니다.
- `info string hsel=<평균 후보 수 × 10> hroot=<루트 수>/<합법수>` 와 (팩 1단계 이상) `info string hcheck=ok|demoted ...` 줄이 붙습니다.
- 계약은 `docs/engine-interface.md` 16절, 설계는 `docs/m3-families.md` 5절, 구현과 점검 결과는 `reports/m3-human.md` 에 있습니다.

```
cd engine
cargo run --release --example abmatch -- \
    --a '{"family":"human","abilities":{"opening":1}}' \
    --b '{"family":"alphabeta","abilities":{"opening":1}}' \
    --games 100 --nodes 20000
```

## 지식형 가문 (마일스톤 3 작업본)

프로필의 `"family": "knowledge"` 로 고르는 가문입니다. 평가 항목이 많은 무거운 평가와, 자식 포지션에 들어가 평가한 값으로 수를
정렬하는 얕은 알파베타를 씁니다. 정렬을 위해 들어간 포지션도 노드로 세므로 예산의 큰 몫이 평가에 들어가고, 깊이는 고정이 아니라
반복 심화가 예산 안에서 닿는 곳까지입니다. 수를 고르는 판단은 평가가 하고, 깊은 전술은 놓칩니다.

- 평가: 기존 12묶음을 지식 단계 `min(20, ladder_step(포지션 감각) + 4)`로 쓰고, 항목 12개(폰 섬, 킹 근접, 룩 연결, 지켜지지 않은 기물,
  킹 수비 기물, 약한 칸, 중앙 장악, 비숍 대각선, 핀, 묶인 기물의 활동성, 교환 위협, 안전한 폰 전진)를 기존 묶음에 더합니다.
  포지션 감각 1은 2개, 10은 7개, 20은 12개를 켭니다. 성향 배율과 `eval_weights` 는 더한 항목에도 묶음을 통해 작용합니다.
- 탐색: 깊이 2 이상의 포지션은 전치표 수, 손해 없는 잡는 수를 먼저 읽고, 둘 다 베타를 넘지 못했을 때만 남은 수를 하나씩 두고
  평가해 그 순서로 읽습니다. 시야의 조용한 수 한도는 이렇게 정렬한 목록에 겁니다. 루트 수는 첫 반복 전에 같은 방법으로 한 번 정렬합니다.
- 평가 캐시(`Hash` 로 크기가 정해지고 최대 1MiB)는 시간만 아끼고 결과는 바꾸지 않습니다. `ucinewgame` 이 지웁니다.
- 가문 팩: 1단계는 정지 탐색에서 처음 2수 동안 손해 없는 조용한 체크를 읽고, 2단계는 평가 정렬을 깊이 3 이상으로 줄여 깊이를 더하고
  역 퓨틸리티와 합법수 하나인 응수 연장을 더하며, 3단계는 되잡기 연장, 정지 탐색 조용한 체크 3수, 더 가파른 늦은 수 줄이기를 더합니다.
- `info string evalnodes=<정렬을 위해 평가한 노드>` 줄이 붙습니다. `eval` 은 무거운 평가이고, `eval trace` 는 항목마다
  `trace heavy <이름> white <mg/eg> black <mg/eg>` 줄을 더합니다.
- 계약은 `docs/engine-interface.md` 17절, 설계는 `docs/m3-families.md` 6절, 구현과 점검 결과는 `reports/m3-knowledge.md` 에 있습니다.

```
cd engine
cargo run --release --example abmatch -- \
    --a '{"family":"knowledge","abilities":{"opening":1}}' \
    --b '{"family":"alphabeta","abilities":{"opening":1}}' \
    --games 100 --nodes 20000
```

## MCTS 가문 (마일스톤 3 작업본)

프로필의 `"family": "mcts"` 로 고르는 몬테카를로 트리 탐색(직관파) 가문입니다. 정수만 씁니다. 루트부터 트리 통계(PUCT)로
내려가 처음 보는 포지션에 들어가면, 그 포지션을 알파베타의 정지 탐색과 평가로 값을 매기고 펼칩니다. 값은 승률 꼴 정수 Q
(±1,000,000)로 바꿔 올려 보내고, 올려 보낼 때 평균과 최선값을 반씩 섞습니다(평균 몫은 30% 아래로 내리지 않습니다).
메이트에 닿으면 수가 증명되고, 루트가 증명되면 탐색이 끝납니다.

- 시야가 넓이를 정합니다: 연 자식 수가 시야 1에서 대략 2 + 0.5√방문, 10에서 3 + √방문, 20에서 6 + 2.5√방문입니다.
- 기억력은 트리의 Node 수 한도(`8 × table_entries`)와 잎 캐시 크기를 정합니다. 트리는 회계 크기로 `Hash` 의 4배 안에 둡니다.
- 평가 함수, 오프닝 지식 수, 심판, 재능 규칙은 알파베타 가문과 같습니다. 성향 선택은 방문 수가 많은 루트 수 가운데서 합니다.
- 가문 팩: 새 자식을 얕은 알파베타로 검증해 전술 실수를 거르고(1단계 깊이 1, 2단계 2, 3단계 3), 첫 플레이아웃 전에 루트 수를
  모두 얕게 읽어 둡니다(허용량의 1/4 안).
- `info string playouts=<n> treenodes=<n> walknodes=<n> treebytes=<n> treefull=<0|1>` 와 (팩 1단계 이상)
  `info string verifynodes=<n> rootverify=<깊이>` 줄이 붙습니다. `go depth d` 는 플레이아웃 2^(d+3)개입니다.
- 같은 노드의 알파베타보다 크게 약합니다(수당 20,000노드에서 수백 Elo). 룩 대 킹 종반을 자주 50수 무승부로 놓칩니다.
  자세한 것은 `reports/m3-mcts.md` 에 있습니다.
- 계약은 `docs/engine-interface.md` 18절, 설계는 `docs/m3-families.md` 7절, 구현과 점검 결과는 `reports/m3-mcts.md` 에 있습니다.

```
cd engine
cargo run --release --example abmatch -- \
    --a '{"family":"mcts","abilities":{"opening":1}}' \
    --b '{"family":"alphabeta","abilities":{"opening":1}}' \
    --games 100 --nodes 20000
```

## 계획형 가문 (마일스톤 3 작업본)

프로필의 `"family": "planner"` 로 고르는 가문입니다. 자기 수마다 포지션을 보고 계획 여덟 가지(킹사이드 공격, 퀸사이드 폰 전진,
중앙 돌파, 약한 폰 공략, 열린 파일 장악, 교환 후 엔드게임, 전초기지 확보, 수비 정비) 가운데 하나를 고르거나 계획 없음으로 두고,
4수마다(계획이 성립하지 않으면 바로) 다시 고릅니다. 탐색은 알파베타이고 계획을 세 가지로 우대합니다.

- 계획의 진척(최대 ±120센티폰)을 평가 항목으로 더합니다. 계획형 쪽 색으로 고정되고, 이미 결정된 포지션(±1,000센티폰 이상)에는 더하지 않습니다.
- 계획에 맞는 조용한 수를 수 정렬에서 킬러 바로 뒤에 둡니다. 그래서 시야의 조용한 수 한도 안에 계획 수가 남습니다.
- 계획에 맞는 루트 수에 20센티폰을 더합니다. 보고하는 점수, 성향 선택, 멘탈이 보는 점수에 이 가산점이 들어 있습니다(계획형의 주관).
- 계획이 바뀌면 탐색 전에 전치표를 비웁니다. 계획 상태는 색마다 따로 두고, 판이 이어지지 않으면(되무르기, 다른 포지션) 지웁니다.
- 가문 팩: 1단계는 성향 선택 뒤 남은 노드(허용량의 1/4)로 계획 없는 탐색을 해서, 고른 수가 그 탐색의 최선보다 60센티폰 넘게
  나쁘면 그 최선을 두고 계획을 4수 동안 금지합니다. 2단계는 상대의 계획도 같은 규칙으로 골라 상대 진척의 절반을 평가에서 빼고,
  3단계는 검사 몫 1/3, 기준 40센티폰, 상대 진척 전부, 다시 고르는 주기 2수입니다.
- 오프닝 지식 수와 심판 탐색은 다른 가문과 같습니다. `eval` 은 계획 항목이 없는 알파베타 평가입니다.
- 모든 수에 `info string plan=<이름> plantarget=<목표> planage=<n> planchange=<0|1> planfit=<0|1>` 줄이 붙고(관전 화면의 현재
  계획), 팩 1단계 이상의 보통 수에는 `info string plancheck=kept|overruled oppplan=<상대 계획>` 줄이 붙습니다. 계획 유지 길이와
  계획에 맞는 수의 비율은 `tools/m3_plans.py` 가 저장된 기보에서 계산합니다.
- 계약은 `docs/engine-interface.md` 19절, 설계는 `docs/m3-families.md` 8절, 구현과 점검 결과는 `reports/m3-planner.md` 에 있습니다.

```
cd engine
cargo run --release --example abmatch -- \
    --a '{"family":"planner","abilities":{"opening":1}}' \
    --b '{"family":"alphabeta","abilities":{"opening":1}}' \
    --games 100 --nodes 20000
```
