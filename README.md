# Chess Engine Championship (CEC)

사람이 직접 짠 체스 엔진들(신경망 없음)이 리그전을 벌이는 시뮬레이터입니다.
선수 한 명은 "엔진 계열(family) + JSON 프로필"로 정해지고, 모든 대국은 벽시계 시간이 아니라
**노드 예산 시계**로 진행해서 같은 빌드·프로필·예산·시드면 수와 출력이 비트 단위로 똑같이 재현됩니다.

## 현재 상태: 마일스톤 1 (엔진 본체)

- 실행 파일 `cec-engine` 하나 (Rust, 외부 크레이트 없이 표준 라이브러리만 사용)
- FIDE 규칙 전체: 캐슬링, 앙파상, 승급, 체크메이트, 스테일메이트, 50수 규칙, 3회 반복, 기물 부족
- 비트보드 수 생성, Zobrist 해시, FEN 입출력, SAN 출력, perft
- UCI 프로토콜과 리그용 확장 명령, 노드 예산 시계
- 계열 인터페이스(`Family` 트레이트)와 첫 구현 `baseline` (반복 심화 알파베타 + 정지 탐색)

나머지 계열(알파베타, MCTS, 선택 탐색, 지식형, 계획형)과 리그 진행기는 다음 마일스톤에서 추가합니다.

## 버전별 변경 내역

커밋할 때마다 한 항목씩 추가합니다. 버전은 `0.<마일스톤>.<순번>`이고 최신이 위에 옵니다.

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
    family/             계열 구현 (지금은 baseline 하나)
  tests/                통합 테스트 (perft, 규칙, UCI, 실제 프로세스 구동)
tools/
  perft_report.py       perft 검증 보고서 생성 (표준 라이브러리만 사용)
  oracle_check.py       python-chess 와 규칙 교차 검증 (개발용)
  gen_magics.rs         매직 비트보드 상수 생성기 (개발용, 한 번만 실행)
reports/
  m1-perft.md           마일스톤 1 perft 보고서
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

규칙 전체를 python-chess 와 비교하는 개발용 검사는 다음과 같이 실행합니다.

```
.venv/bin/python tools/oracle_check.py --games 300
```

python-chess 는 개발할 때만 쓰는 검증 도구이고, 제품 실행에는 필요하지 않습니다.

## UCI 옵션

| 이름 | 종류 | 기본값 | 설명 |
|---|---|---|---|
| `Hash` | spin (MB, 1~1024) | 16 | 계열이 쓰는 해시 테이블 크기 |
| `NodeClock` | check | false | true 면 `wtime/btime/winc/binc` 를 밀리초가 아니라 노드 수로 해석 |
| `DrawScore` | spin (-10000~10000) | 0 | 엔진 자신의 관점에서 본 무승부의 가치 (센티폰) |
| `Seed` | string (u64 십진수) | 0 | 유일한 난수 원천 |
| `Profile` | string | 비어 있음 | JSON 프로필 파일 경로 또는 `{` 로 시작하는 인라인 JSON |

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
| `eval` | `eval <둘 차례 쪽 관점의 정적 평가값(센티폰)>` |

## 노드 예산 시계

- 노드 1개 = 탐색이 들어간 위치 1개 (주 탐색과 정지 탐색의 모든 `make_move`).
- `go nodes N` 은 절대 상한입니다. 보고되는 노드 수는 N 을 넘지 않고, N 이 1 이어도 합법 수를 돌려줍니다.
- `NodeClock=true` 이면 한 수에 `남은 노드/30 + 증가분*3/4` (1 이상, 남은 노드 이하) 만큼을 상한으로 씁니다.
  이 모드에서는 벽시계를 전혀 보지 않습니다.
- `bestmove` 바로 앞의 `info` 줄에 그 탐색이 쓴 정확한 노드 수가 들어 있습니다.
