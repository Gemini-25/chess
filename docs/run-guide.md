# 실행 가이드

지금 저장소로 할 수 있는 일을 가장 적은 단계로 하는 방법입니다. 화면으로 보는 방법을 먼저 적고, 콘솔 명령은 뒤에 적었습니다.

- 기준: 2026-11-29. 엔진 실행 파일 SHA-256 `1aba7068…`(리눅스 빌드, 마일스톤 3 병합 뒤), 오프닝 모음 `data/openings-provisional.json`(871개). 모음이 바뀌면 데모 결과와 측정 시간이 조금 달라집니다.
- 마일스톤 3 병합 전 실행 파일(`53da1f63…`)로 확인한 내용도 그대로 맞습니다. 두 실행 파일은 알파베타·기본 가문·심판의 출력이 한 줄도 다르지 않습니다(README v0.3.0). 다만 예전 실행 파일로 시작한 측정 실행은 빌드가 바뀌어 이어지지 않습니다(11절).
- 확인한 환경: 리눅스 4코어(다른 측정이 함께 돌던 장비), Python 3.13.18과 3.11.18, rustc 1.97.0.
- "확인함"이라고 적은 것은 이 환경에서 실제로 돌려 본 것입니다. 윈도우용 `.cmd`·`.ps1` 은 GitHub Actions의 윈도우 장비에서 CI로 돌려 보았습니다(9절). 사람이 쓰는 윈도우 PC(더블클릭, 브라우저)와 macOS에서는 돌려 보지 못했습니다(12절).

## 0. 가장 빠른 길

관전 화면(명세의 마일스톤 5)은 아직 없습니다. 그때까지는 설치와 데모 두 단계를 직접 실행하고, 그다음부터는 브라우저 화면으로 봅니다.

1. 준비물을 설치합니다(2절).
2. 저장소를 받습니다. `git clone <저장소 주소>` 를 쓰거나, GitHub 저장소 화면의 Code → Download ZIP 으로 받아 풉니다.
3. 설치와 데모를 실행합니다.

| 할 일 | 리눅스·macOS (저장소 폴더의 터미널) | 윈도우 |
|---|---|---|
| 엔진 빌드와 점검 | `scripts/setup.sh` | 탐색기에서 `scripts\setup.cmd` 를 더블클릭 |
| 데모 12판과 다시보기 화면 | `scripts/demo.sh` | `scripts\demo.cmd` 를 더블클릭 |

데모가 끝나면 브라우저에 다시보기 페이지가 열립니다. 판 목록, 판, 수순, 심판 평가 그래프, 순위표가 한 화면에 나옵니다. 같은 판의 PGN 파일도 옆에 생깁니다.

명령을 읽는 법:

- 이 가이드의 명령은 리눅스·macOS 형식이고, 저장소 폴더에서 실행합니다. 옵션의 상대 경로는 지금 폴더 기준입니다.
- 윈도우의 명령 프롬프트나 PowerShell에서는 `scripts/이름.sh` 대신 `scripts\이름.cmd` 를 씁니다(예: `scripts\demo.cmd --games 24`). `.cmd` 는 같은 이름의 `.ps1` 을 PowerShell 실행 정책을 바꾸지 않고 실행합니다. 옵션 없이 실행하면(더블클릭) 끝난 뒤 키를 누를 때까지 창이 남습니다.
- 경로의 `/` 는 윈도우에서 `\` 로 써도 됩니다. 쉼표 목록(`--steps repro,stability`)은 그대로 씁니다.
- 스크립트마다 `--help` 를 붙이면 옵션이 나옵니다.

## 1. 지금 할 수 있는 것

판을 화면으로 보는 방법은 세 가지입니다.

| 방법 | 무엇을 하나 | 필요한 것 |
|---|---|---|
| 다시보기 페이지 (`scripts/view.sh`, 데모가 자동으로 만듦) | 저장된 판을 브라우저에서 한 수씩 봅니다. 선수 평가, 심판 평가, 이벤트, 순위표가 함께 나옵니다 | 브라우저. 서버와 네트워크는 필요 없습니다 |
| PGN 파일 | 체스 프로그램이나 온라인 분석 보드에서 엽니다 | 아무 체스 GUI |
| 엔진을 체스 GUI에 등록 | 프로필을 골라 그 선수와 두거나, 두 선수를 GUI에서 맞붙입니다 | UCI 엔진을 받는 체스 GUI |

다시보기 페이지는 이 가이드와 함께 `scripts/` 에 넣은 임시 도구입니다. 명세의 관전 화면을 대신하지 않습니다. 실행기와 엔진 코드는 건드리지 않고, 데이터베이스를 읽기 전용으로 열어 HTML 파일 하나를 씁니다.

| 하고 싶은 일 | 명령 | 절 |
|---|---|---|
| 설치와 점검 | `scripts/setup.sh` | 3 |
| 몇 판 두고 화면으로 보기 | `scripts/demo.sh` | 4 |
| 저장된 판을 화면으로 보기 | `scripts/view.sh --db 파일 --open` | 5 |
| 체스 GUI에서 프로필과 두기 | GUI에 `cec-engine` 등록 | 6 |
| 원하는 대진을 콘솔에서 두기 | `scripts/cec.sh play`, `batch`, `pgn` | 7 |
| 마일스톤 2 정식 측정 | `scripts/m2-measure.sh` | 8 |
| 마일스톤 3 측정 (새 가문) | README의 "마일스톤 3 측정 도구" 절, 순서는 `reports/m3-verification.md` 7절. 사용자 결정이 먼저라 아직 한 번에 돌리는 스크립트는 없습니다 | - |
| 테스트와 검사 | `scripts/check.sh` | 9 |

## 2. 준비물

| 준비물 | 쓰는 곳 | 설치 |
|---|---|---|
| Rust 툴체인 (stable) | 엔진 빌드 | https://rustup.rs 의 안내대로 설치합니다. 리눅스는 C 링커가 먼저 필요합니다(`sudo apt install build-essential`). macOS는 `xcode-select --install`. 윈도우는 rustup-init.exe(또는 `winget install Rustlang.Rustup`)이고, 설치 중 안내하는 Visual Studio Build Tools(C++)도 설치합니다 |
| Python 3.11 이상 | 실행기와 모든 스크립트. 표준 라이브러리만 씁니다(`tomllib` 때문에 3.10 이하는 안 됩니다) | 데비안 12·우분투 24.04: `sudo apt install python3 python3-venv`. 우분투 22.04는 3.10이라 `sudo apt install python3.11 python3.11-venv` (스크립트가 `python3.11` 을 찾아 씁니다). macOS: `brew install python`. 윈도우: python.org 설치 파일("Add python.exe to PATH" 켜기) 또는 `winget install Python.Python.3.13` |
| Stockfish | 정식 측정의 `bcal` 과 `stockfish-external` 두 단계. 리그, 데모, GUI에는 필요 없습니다 | 리눅스 `sudo apt install stockfish` (`/usr/games/stockfish`). macOS `brew install stockfish` (`/opt/homebrew/bin/stockfish`, 인텔 Mac은 `/usr/local/bin/stockfish`). 윈도우는 stockfishchess.org 에서 받은 실행 파일 |
| python-chess | 개발용 검사 도구(9절의 전체 검사)와 `stockfish-external`. 리그와 데모에는 필요 없습니다 | `scripts/setup.sh` 가 `.venv` 에 넣습니다(`chess==1.11.2`) |
| 디스크 | 정식 측정 전체의 기보가 1 GB 안쪽입니다 | |

여기서 쓴 판: rustc 1.97.0, Python 3.13.18과 3.11.18, Stockfish `/usr/games/stockfish`, python-chess 1.11.2. 위 설치 명령 중 리눅스 apt 외의 것(brew, winget)은 여기서 실행해 보지 않았습니다.

Stockfish 경로는 `config/league.toml` 의 `[stockfish] path` 에, 또는 환경 변수 `CEC_STOCKFISH` 에 적습니다. 전체 경로가 가장 확실합니다. `stockfish` 처럼 프로그램 이름만 적으면 PATH에서 찾고, 그 밖의 상대 경로는 저장소 루트 기준으로 읽습니다. 윈도우 경로는 TOML에서 슬래시로 쓰거나(`"C:/tools/stockfish/stockfish.exe"`) 작은따옴표로 씁니다(`'C:\tools\stockfish\stockfish.exe'`). 큰따옴표 안의 역슬래시는 이스케이프로 읽혀서 틀립니다.

## 3. 설치: setup

```
scripts/setup.sh
```

하는 일:

1. Python 3.11 이상을 찾습니다. 순서는 `CEC_PYTHON`, `.venv`, `python3`·`python3.11` 등입니다(윈도우는 `py -3.14` ~ `py -3.11` 도 찾습니다). `CEC_PYTHON` 을 주었는데 쓸 수 없으면 다른 것을 찾지 않고 멈춥니다.
2. `engine/` 에서 `cargo build --release` 를 실행합니다. 결과는 `engine/target/release/cec-engine` (윈도우는 `cec-engine.exe`)입니다.
3. 저장소의 `.venv` 를 만들고 python-chess를 넣습니다. 네트워크를 쓰는 단계는 이것 하나뿐입니다.
4. 점검: 엔진이 `uci`/`isready` 에 답하는지 보고, 실행기로 B 1,000의 한 판(standard 대 all5, 매 수 심판)을 둡니다.
5. Stockfish가 설정한 경로에 있는지 알려 줍니다.

| 옵션 | 뜻 |
|---|---|
| `--no-dev` | `.venv` 와 python-chess를 건너뜁니다. 네트워크를 쓰지 않습니다. 리그, 데모, 다시보기, GUI용 엔진은 그대로 됩니다 |
| `--skip-build` | 빌드하지 않고 있는 실행 파일을 씁니다 |
| `--skip-smoke` | 점검을 건너뜁니다 |

- 다른 스크립트는 python-chess를 지금 쓰는 Python과 저장소의 `.venv` 에서만 찾습니다. python-chess를 다른 가상환경에 넣었다면 `CEC_PYTHON` 에 그 Python의 경로를 줍니다.
- `CARGO_TARGET_DIR` 를 쓰는 환경에서는 실행 파일이 설정 파일의 경로에 생기지 않습니다. 스크립트는 그 실행에서만 `CEC_ENGINE` 을 맞춰 주고 그 사실을 알립니다. 실행기를 직접 쓸 때는 셸에서 `CEC_ENGINE` 을 같은 경로로 설정합니다.
- 윈도우에서 체스 GUI나 측정이 `cec-engine.exe` 를 쓰는 중이면 빌드가 그 파일을 바꾸지 못해 실패합니다. 그 프로그램을 닫고 다시 실행합니다.
- 이미 `.venv` 가 있으면 그대로 쓰고 python-chess만 확인합니다. pip가 없는 가상환경(파이썬 패키지 도구 uv로 만든 것)에는 `ensurepip` 로 pip를 넣고, 그것도 안 되면 `uv pip install` 을 씁니다. 이 두 갈래는 실행해 보지 않았습니다.

확인함: 새로 받은 저장소에서 14~17초(빌드 10초)에 끝났고, 빌드한 실행 파일의 SHA-256은 위 기준값과 같았습니다. 점검 대국은 `result: 1-0 (adjudication_resign, 19 plies)` 였습니다. 두 번째 실행은 1~2초입니다.

## 4. 맛보기: demo

```
scripts/demo.sh                              # 12판, B 2,000, data/demo/ 에 저장하고 브라우저로 엶
scripts/demo.sh --games 24                   # 더 많이 (끝난 판은 다시 두지 않음)
scripts/demo.sh --base-budget 30000          # 리그 예산. 한 판에 CPU 약 20초
scripts/demo.sh --out ~/cec-demo --no-open   # 다른 폴더, 브라우저를 열지 않음
```

시험 선수 여섯 쌍(standard 대 attacker, all15 대 all5, materialist 대 standard, perfect 대 awakened2, attacker 대 materialist, perfect 대 all15)이 같은 오프닝에서 색을 바꿔 한 판씩 둡니다. 오프닝은 설정 파일의 모음에서 앞에서부터 씁니다. 심판이 매 수 평가하므로(`every_move`) 블런더·희생·역전 이벤트와 정확도 손실이 기록됩니다.

| 옵션 | 기본값 | 뜻 |
|---|---|---|
| `--games N` | 12 | 판 수. 두 판(같은 쌍, 색만 바꿈)마다 다음 오프닝을 쓰고, 13판째부터는 여섯 쌍을 새 오프닝으로 다시 돕니다 |
| `--base-budget B` | 2000 | 기준 예산(수당 노드). 리그 값은 30000 |
| `--jobs N` | 논리 코어 수 − 1 | 동시 경기 수 |
| `--out 폴더` | `data/demo` | 저장 폴더 |
| `--referee` | `every_move` | `on_demand` 나 `off` |
| `--seed S` | 2026 | 실행 시드 |
| `--no-open` | | 브라우저를 열지 않습니다 |

만드는 파일(`<run>` 은 `demo-b2000-175e3048` 꼴의 실행 이름):

| 파일 | 내용 |
|---|---|
| `demo.sqlite` | 기보 데이터베이스(구조는 `docs/db-schema.md`) |
| `<run>.html` | 다시보기 페이지(5.1절) |
| `<run>.pgn` | PGN(5.2절) |
| `jobs-<run>.json` | 실행기에 넘긴 작업 목록. 7절 작업 파일의 예입니다 |
| `.gitignore` | 저장소 안에 스크립트가 새로 만든 폴더(또는 빈 폴더)에만 씁니다. 그 폴더 전체를 git이 무시합니다. 이미 파일이 있는 폴더에는 쓰지 않습니다 |

- 지우거나 덮어쓰는 기록은 없습니다. 다시 실행하면 끝난 판은 건너뛰고 모자란 판만 둡니다. PGN과 HTML은 데이터베이스에서 매번 다시 만듭니다.
- 실행 이름에는 B, 심판 방식, 시드, 프로필 내용, 오프닝, 엔진 실행 파일의 요약값이 들어갑니다. 이 중 하나가 바뀌면 같은 파일 안에 새 실행이 생깁니다. 그래서 엔진을 다시 빌드한 뒤에도 그대로 돌릴 수 있습니다.
- 브라우저는 윈도우와 macOS에서, 리눅스에서는 화면(`DISPLAY` 나 `WAYLAND_DISPLAY`)이 있을 때만 엽니다.
- 화면이 없는 장비(서버, 원격 접속)에서는 페이지 주소만 알려 줍니다. HTML 파일 하나에 모든 것이 들어 있고 밖의 파일이나 네트워크를 쓰지 않으므로, 그 파일을 브라우저가 있는 컴퓨터로 복사해서 엽니다(예: `scp 장비:chess/data/demo/demo-b2000-175e3048.html .`).

확인함(`--jobs 2`, 빈 폴더): 12판이 14초에 끝났고 끝에 이 요약이 나왔습니다. 다시 실행하면 12판을 모두 건너뛰고, HTML과 PGN은 바이트 단위로 같았습니다.

```
Points:
  attacker      3.0 / 4
  perfect       3.0 / 4
  all15         2.0 / 4
  awakened2     1.0 / 2
  materialist   1.5 / 4
  standard      1.5 / 4
  all5          0.0 / 2
Confirmed events: blunder 13, reversal 3, sacrifice 1
```

## 5. 결과를 화면으로 보기

### 5.1 다시보기 페이지: view

관전 화면(5.4절)의 데이터베이스는 `--spoilers` 를 붙여야 엽니다.

```
scripts/view.sh --db data/demo/demo.sqlite --open
scripts/view.sh --db data/m2/band.sqlite --run band-aae09b664d --open
```

두 번째 줄의 `data/m2/band.sqlite` 는 8절의 측정을 돌린 장비에만 있습니다(`*.sqlite` 는 git에 올라가지 않습니다). 실행 이름은 `--run` 을 틀리게 주면 나오는 목록에서 고릅니다.

- 결과는 HTML 파일 하나입니다. 기본 위치는 `data/view/<데이터베이스 이름>[-<실행 이름>].html` 이고, 그 폴더는 git이 무시합니다. `--out 파일.html` 로 바꿀 수 있습니다.
- `--max-games N` (기본 500)은 최근 판 몇 개를 넣을지 정합니다. 판당 약 9 KB입니다.
- 페이지는 만든 때의 사진입니다. 그 뒤에 저장된 판을 보려면 다시 만듭니다. 데이터베이스는 읽기 전용으로 열므로 측정이 쓰는 중인 파일도 열 수 있습니다.

화면 구성과 조작(화면의 글자는 영어입니다):

- 왼쪽: 순위표(Games, Points, %, Loss = 심판 기준 수당 정확도 손실, 폰 단위)와 판 목록. 순위표는 이 페이지에 들어 있는 판만 셉니다. `--run` 을 주지 않으면 데이터베이스의 모든 실행이 섞입니다. 선수 이름을 누르면 그 글자가 검색 칸(Filter)에 들어가 그 선수의 판이 남습니다(글자가 포함된 이름도 남습니다). 검색 칸에는 선수, 결과, 종료 사유, 실행 이름을 넣을 수 있습니다.
- 가운데: 판, 마지막 수 표시, 단추(처음, 이전, 다음, 끝, Play 자동 재생, Flip 판 뒤집기), 지금 수의 설명(선수 평가와 깊이, 사용 노드, 오프닝 지식 수 여부, 심판 평가, 정확도 손실, 이벤트), 심판 평가 그래프(누르면 그 수로 갑니다).
- 오른쪽: 종료 사유, 실행·작업 이름, B, 시드, 심판 방식, 엔진 빌드, 이벤트 목록(누르면 그 수로 갑니다), 수순과 수마다의 심판 평가.
- 키: ←/→ 한 수, Home/End 처음과 끝, 스페이스 자동 재생, F 판 뒤집기.
- 주소 끝에 `#3` 을 붙이면 목록의 3번째 판, `?ply=20` 을 함께 붙이면(`x.html?ply=20#3`, `x.html#3?ply=20` 둘 다 됩니다) 그 판의 20번째 수에서 시작합니다.
- 평가는 모두 백 기준이고 단위는 폰입니다. 메이트는 `#+3` 처럼 적습니다.

확인함: 데모 데이터베이스(12판)와 `band.sqlite`(7.1 MB, 240판)의 사본으로 페이지를 만들었습니다. band 페이지는 2.1 MB였고 0.3~0.5초에 만들어졌습니다. 헤드리스 Chrome으로 그려 보고, 키 입력, 단추·수·판 목록·이벤트·선수 이름 누르기, 검색 칸을 스크립트로 눌러 기대한 판과 수로 옮겨 가는 것과, 주소의 `#3`·`?ply=20` 처리를 확인했습니다. 순위표 값은 SQL로 센 승점과 같았습니다. 다른 브라우저와 윈도우에서는 열어 보지 않았습니다.

### 5.2 PGN을 체스 프로그램에서 보기

데모는 `data/demo/<run>.pgn` 을 이미 만듭니다. 다른 데이터베이스는 이렇게 내보냅니다(7절의 `scripts/cec.sh`).

```
scripts/cec.sh pgn --db data/demo/demo.sqlite --out data/demo/all.pgn
```

- `--run 이름` 은 그 실행만, `--run` 과 `--job` 을 함께 주면 한 판만 씁니다. `--job` 만 주면 그 작업 이름을 가진 판을 실행마다 하나씩 씁니다. `--no-comments` 는 수마다 붙는 주석을 뺍니다.
- 주석은 `{+0.31/9 20000n ref +0.25}` 꼴입니다: 둔 선수의 평가/깊이, 사용 노드, 심판 평가. 오프닝 지식 수는 노드 대신 `book` 이 붙습니다.
- 오프닝 포지션에서 시작한 판에는 `SetUp`, `FEN` 태그가 있습니다. 체스 프로그램은 이 태그로 시작 포지션을 놓습니다.

여는 곳(둘 다 여기서 시험해 보지 않았습니다):

- 무료 체스 GUI(예: Arena, Cute Chess, En Croissant, SCID vs. PC)의 PGN 열기.
- PGN 텍스트를 붙여 넣는 온라인 분석 보드(예: lichess의 PGN 가져오기).

확인함: 데모의 12판과 band의 240판을 내보내 python-chess로 읽었고, 오류 없이 모든 수가 합법으로 놓였습니다.

### 5.3 SQLite와 리포트

데이터베이스 구조는 `docs/db-schema.md` 에 있습니다. SQLite를 다루는 GUI 프로그램(예: DB Browser for SQLite)으로 열면 표를 그대로 볼 수 있습니다(시험해 보지 않음). 명령으로는 Python 3.12 이상의 `python3 -m sqlite3` 이 편합니다(윈도우 `py -m sqlite3`, 3.11에는 없습니다).

```
# 실행별 결과와 종료 사유
python3 -m sqlite3 data/demo/demo.sqlite "SELECT r.name, g.result, g.termination, COUNT(*) FROM games g JOIN runs r ON r.id = g.run_id GROUP BY 1, 2, 3;"

# 선수별 수당 정확도 손실(센티폰, 심판 기준)
python3 -m sqlite3 data/demo/demo.sqlite "SELECT CASE WHEN m.side = 'w' THEN g.white_name ELSE g.black_name END AS player, COUNT(m.loss_cp), ROUND(AVG(m.loss_cp), 1) FROM moves m JOIN games g ON g.id = m.game_id WHERE m.loss_cp IS NOT NULL GROUP BY player ORDER BY 3;"
```

측정 리포트는 `reports/m2-*.md` 에 한국어로 남습니다. 각 리포트 머리에 엔진 빌드, B, 판 수, 오프닝 모음이 있습니다.

### 5.4 관전 화면: watch (작업본)

마일스톤 5의 관전 화면 1부 작업본입니다. 대회 관리자(마일스톤 4) 전이라서, 지금 있는 시험 선수로 만든 **시범 리그**를 생중계합니다. 설계는 `docs/m5-spectator.md` 입니다.

| 할 일 | 윈도우 | 리눅스·macOS |
|---|---|---|
| 시범 리그 관전 (처음이면 만들고, 있으면 이어서) | `scripts\watch.cmd` 더블클릭 | `scripts/watch.sh` |
| 맛보기 (6명, B 2,000, 따로 된 파일) | `scripts\watch.cmd --quick` | `scripts/watch.sh --quick` |
| 새 시범 리그 | `--new` 를 붙임 | `--new` 를 붙임 |

- 켜면 터미널에 이 PC의 주소(`http://127.0.0.1:8765/`)와 폰용 주소, 그리고 터미널이면 QR 코드를 찍고 PC 브라우저를 엽니다(`--no-open` 이면 열지 않음). 첫 화면의 "시범 리그 시작"을 누르면 방송이 시작됩니다.
- 폰은 PC와 같은 와이파이에서 폰용 주소를 열거나 QR을 비춥니다. 화면의 "접속" 탭에 주소와 QR, 안 될 때 할 일이 있습니다. 처음 켤 때 윈도우가 묻는 "Python 네트워크 접근 허용"에서 개인 네트워크를 허용해야 합니다.
- 제어(시작, 일시정지·재개, 다음 라운드로, 다음 대회로, 관전·고속 모드, 다시 시도, 서버 끄기)는 서버를 켠 PC에서만 됩니다. 폰에서도 제어하려면 `config/screen-local.toml`(git이 무시)에 `[screen]` 과 `password = "..."` 를 적습니다.
- 보는 화면(보이는 페이지)이 하나도 없으면 방송이 멈추고, 화면이 생기면 이어 갑니다. 껐다 켜면 방송 위치에서 이어집니다.
- 기록은 `data/watch/exhibition.sqlite`(맛보기는 `quick.sqlite`, git이 무시)에 남습니다. 리그는 만들 때의 설정과 엔진 실행 파일에 묶여서, 엔진을 다시 빌드하면 `--new` 로 새 리그를 만들어야 합니다.
- 이 파일은 아직 방송하지 않은 판의 결과도 담고 있어서, 5.1절의 다시보기 페이지와 `pgn` 내보내기는 `--spoilers` 를 붙여야 만듭니다.
- 끄기: 터미널에서 Ctrl+C, 또는 "제어" 탭의 "서버 끄기"(이 PC에서만). `watch.cmd` 창에서 Ctrl+C를 누르면 서버가 꺼진 뒤 cmd가 "Terminate batch job (Y/N)?"를 묻습니다. 어느 쪽을 눌러도 됩니다.
- 옵션: `--db`, `--divisions 1`, `--base-budget`(새 리그를 만들 때만), `--jobs`, `--host 127.0.0.1`(이 PC에서만), `--port`, `--mode fast`, `--autostart`. 전체 목록은 `scripts/watch.sh --help`.
- 계산 시간: 기본 시범 리그(20명, 360판)는 B 30,000에서 한 라운드(20판)에 동시 2판이면 3~5분을 계산합니다(4코어 개발 장비에서 360판을 고속 모드로 두니 라운드당 평균 약 200초, 모두 59분 37초). 맨 처음에는 1라운드 계산을 기다리고, 그다음부터는 한 라운드를 방송하는 동안 다음 라운드를 계산합니다. 느리면 `--divisions 1` 이나 `--quick` 을 쓰세요.

화면(위 막대의 탭):

| 탭 | 내용 |
|---|---|
| 생중계 | 연출기가 고른 판(라운드 소개, 경기 전 카드, 진행, 경기 후 카드, 라운드 정리의 순위). 보드, 심판 평가 막대와 평가 그래프, 두 선수 칸(예산 게이지, 읽는 중인 수순, 계획형의 계획), 해설, 기보(누르면 그 포지션을 잠깐 보임), 이번 라운드의 판. 다른 판을 고르면 그 판에 머물고 "자동 연출로"로 돌아옵니다 |
| 다중 보드 | 라운드의 대진마다 작은 보드. 누르면 그 판의 생중계로 갑니다 |
| 순위표 | 부별 순위(승점, 동점 가름, 실시간 Elo, 최근 5판, 구역 색)와 크로스테이블. 방송이 끝난 판만 셉니다 |
| 다시보기 | 방송이 끝난 판의 목록(라운드, 선수, 해설 종류로 거름). 화살표 키, 밀기, 단추로 한 수씩 보고, 재생은 방송과 같은 쉼으로 둡니다(1배, 2배, 4배) |
| 선수 | 선수 한 명의 능력치(레이더), 성향, 전적, 시즌 순위, 레이팅 추이, 스타일 통계, 상대 전적과 라이벌, 최근 판, 대표 경기. 방송이 끝난 판만 셉니다 |
| 도전 | 리그 선수를 골라 직접 둡니다. 기물을 갈 칸으로 끌어다 놓거나(PC는 마우스, 폰은 손가락), 기물을 누르고 갈 칸을 누릅니다. 갈 수 없는 칸에 놓으면 제자리로 돌아갑니다. 승급이면 보드 위에 기물 고르기가 뜹니다. 한 번에 한 판이고 시작한 화면만 둡니다. 끝나면 PGN을 내려받습니다. 리그 기록에는 들어가지 않습니다 |
| 제어 | 진행 제어 (이 PC에서만) |
| 접속 | 폰용 주소와 QR, 안 될 때 할 일 |

- 해설은 규칙으로 만든 한국어 문장입니다(`league/cec/commentary/templates_ko.toml`). 한 판 안에서 같은 문장을 두 번 쓰지 않습니다.
- 브라우저 검사(개발용, node와 Playwright가 있는 장비): `node tools/m5_browser_checks.js --check all --out 폴더`. 작은 맛보기 리그(B 1,000, 동시 2판)로 서버를 켜서 연출기, 결과 숨김, 화면(PC, iPhone 13, Pixel 7 흉내), 지연, 다시 켜기, 도전(누르기와 끌어 놓기)을 확인하고 화면 사진을 남깁니다. `--check challenge,screens` 처럼 일부만 돌릴 수 있습니다.
- 해설 측정(개발용): 기본 시범 리그를 고속 모드로 끝까지 두고 서버가 스스로 꺼지게 한 뒤(`--exit-when-done`, 측정·시험용 옵션), 두 도구를 돌립니다. 이 장비에서 리그는 동시 2판으로 59분 37초, 스톡피시 검사는 동시 2개로 5분쯤 걸렸습니다.

  ```
  scripts/watch.sh --no-open --autostart --assume-viewer --mode fast --jobs 2 --db 파일 --exit-when-done
  python3 tools/m5_events.py --db 파일 --report 리포트.md
  python3 tools/m5_sfcheck.py --db 파일 --jobs 2 --report 리포트.md
  ```

  `m5_events.py` 는 해설 이벤트 열한 종류를 세고 한 판 안의 같은 템플릿·같은 줄·같은 문장과 `skipped` 를 검사합니다. 데이터베이스를 읽기만 하지만 방송하지 않은 판까지 세므로, 리그가 도는 중에는 `--spoilers` 를 붙여야 돕니다. 해설 템플릿을 고친 뒤에는 `--remake 사본` 으로 저장된 판의 해설을 지금 템플릿으로 다시 만든 사본을 검사합니다(방송실은 방송한 판의 글을 바꾸지 않으므로). `m5_sfcheck.py` 는 확정된 블런더·희생 100건을 설정 `[stockfish]` 의 스톡피시로 다시 봅니다(90건 이상이면 통과, `--sample` 을 바꾸면 그 90%). 둘 다 규칙이 깨지면 종료 코드 1, 잘못 불렀거나 스톡피시가 없으면 2입니다.

1부 작업본에서 아직 없는 것: 기록실(마일스톤 6 뒤), 대회 화면(마일스톤 4와 함께). 확인한 것과 못 한 것은 `reports/m5-spectator.md`·`reports/m5-commentary.md`, 구현하면서 바꾼 것은 `docs/m5-spectator.md` 22~25절에 있습니다.

- 서버가 죽거나 창을 닫은 뒤 바로 다시 켜도 됩니다(죽은 서버의 박동은 이어받음). 같은 데이터베이스로 두 번 켜면 두 번째는 켜지지 않고 첫 번째 화면을 엽니다.

## 6. 엔진을 체스 GUI에 넣기

### 등록

1. 엔진을 빌드합니다(3절). 실행 파일은 `engine/target/release/cec-engine`, 윈도우에서는 `engine\target\release\cec-engine.exe` 입니다.
2. GUI에서 새 UCI 엔진으로 이 파일을 등록합니다.
3. 엔진 옵션 `Profile` 에 선수를 넣습니다. 프로필 파일의 전체 경로(예: `C:\chess\profiles\test\attacker.json`)나 `{` 로 시작하는 JSON 한 줄입니다. 경로에 공백이 있어도 됩니다.
4. 나머지 옵션은 아래 표대로 둡니다.

| 옵션 | GUI에서 둘 값 | 이유 |
|---|---|---|
| `Profile` | 위 3번 | 비워 두면 `baseline` 가문(마일스톤 1의 기준점 엔진)으로 둡니다. GUI에 기본값이 `<empty>` 로 보이면 그 글자를 지우고 넣습니다 |
| `NodeClock` | false (기본값) | GUI는 시계를 밀리초로 보냅니다. true로 하면 그 숫자를 노드 수로 읽어서 60초가 6만 노드가 됩니다. 실행기 전용입니다 |
| `BaseBudget` | 20000(기본값) 또는 리그와 같은 30000 | 선수의 표 크기와 오프닝 지식 탐색의 상한(8 × BaseBudget 노드)을 정합니다. 시계를 바꾸지는 않습니다 |
| `Hash` | 16 (기본값) | 상한일 뿐이고 실제 표 크기는 기억력 능력치와 `BaseBudget` 이 정합니다 |
| `DrawScore` | 0 | 아마겟돈용입니다 |
| `Seed` | 아무 수 | 집중력·멘탈 잡음의 원천입니다. 같은 시드와 같은 노드 한도면 같은 수를 둡니다 |

선수: `profiles/test/` 의 standard(능력치 모두 10), all5, all15, perfect(모두 20), attacker(공격성 +2), materialist(물질 집착 +2), awakened2, awakened3(각성 선수), referee(심판). 새 가문의 같은 선수들은 `profiles/m3/<가문>/` 에 있습니다. 탐색 방식은 프로필의 `family`(alphabeta, human, knowledge, mcts, planner)가 정합니다. 프로필 형식은 `docs/engine-interface.md` 4절에 있습니다.

프로필 경로는 영문, 숫자, 공백으로만 된 경로가 안전합니다. 엔진은 경로를 UTF-8로 읽으므로, GUI가 한글 경로를 다른 문자 코드로 보내면 파일을 읽지 못합니다. 이때 엔진은 멈추지 않고 `baseline` 으로 둡니다. GUI의 엔진 출력 창에 `info string profile error: cannot read ...` 나 `info string family=baseline` 이 보이면 다른 경로나 인라인 JSON을 씁니다.

### 강도에 대해

리그에서 선수의 강도는 노드 예산으로 정해집니다. 선수가 한 수에 쓰는 평균 노드는 B(30,000) × 계산 능력치 배율입니다. 배율은 calc 1에서 0.7, 10에서 1, 20에서 1.4이고(`config/league.toml` 의 `[budget.calc]`), 각성 선수는 그 몇 배입니다. `scripts/cec.sh play` 가 끝에 찍는 `budgets: white 기본분+수당` 의 기본분을 60으로 나누고 수당을 더하면 수당 평균입니다.

- GUI의 실제 시계로 두면 엔진은 시간이 허락하는 만큼 읽습니다. 이 장비에서는 초당 약 150만 노드라서, 1초만 써도 리그의 한 수보다 약 50배 많이 읽습니다. 그래서 GUI에서 만나는 선수는 리그의 같은 선수보다 훨씬 강합니다.
- 리그와 비슷한 강도로 두려면 GUI가 지원할 때 "수당 노드 수" 제한을 그 선수의 평균으로 줍니다(standard는 `go nodes 30000`, perfect는 약 42,000, all5는 약 24,600).
- 오프닝 지식이 있는 포지션에서는 GUI의 제한과 관계없이 8 × BaseBudget 노드까지 읽고 `nodes 0` 으로 보고합니다(`info string book=1 realnodes=...`). 리그에서도 같습니다.

### 엔진끼리 두는 것을 GUI로 보기

지금 GUI에서 판이 두어지는 것을 실시간으로 보는 방법은 이것뿐입니다. 같은 실행 파일을 이름을 달리해 두 번 등록하고(예: "CEC standard", "CEC attacker"), 각각 `Profile` 을 다르게 준 뒤 GUI의 엔진 대 엔진 대국(또는 토너먼트)을 수당 노드 제한으로 엽니다. 이 방법은 실제 GUI에서 해 보지 않았습니다.

### 확인한 UCI 명령

엔진을 Python 스크립트로 GUI처럼 띄워 표준 입출력으로 보냈습니다(프로필 standard).

- `uci` 에 옵션 6개와 `uciok`. `setoption name Profile value ...` 는 파일 경로(공백 포함), 인라인 JSON 모두 `isready` 뒤 `readyok` 이고 오류 줄이 없었습니다. 없는 파일은 `info string profile error: cannot read ...` 뒤 `readyok` 이고 이전 프로필을 그대로 씁니다.
- `position startpos moves e2e4` 뒤의 `go` 는 오프닝 지식 수(`book=1`, `nodes 0`)로 0.05~0.2초 안에 답했습니다.
- 16수 뒤 포지션: `go wtime 60000 btime 60000 winc 1000 binc 1000` 은 2.4초에 깊이 9, `go movetime 500` 은 0.47초, `go depth 6` 은 정확히 깊이 6, `go nodes 20000` 은 정확히 2만 노드였습니다.
- `go infinite` 는 `stop` 전에는 `bestmove` 를 내지 않고 `stop` 직후 냅니다. 탐색 중의 `isready` 에는 바로 답합니다. `go movetime 50`, `go wtime 300 btime 300` 은 27 ms, 8 ms였습니다.
- `quit` 은 탐색 중에도 종료 코드 0입니다. 같은 시드면 두 프로세스가 같은 수를 둡니다.

실제 체스 GUI 프로그램에 등록해 두어 보지는 않았습니다. GUI가 `info string` 줄을 보여 주면 `style=...`, `book=1 realnodes=...` 같은 엔진의 설명이 함께 보입니다.

## 7. 콘솔에서 한 판 두기, 여러 판 두기

실행기의 명령(`python -m cec`)은 `scripts/cec.sh` 로 씁니다. 스크립트가 Python을 찾아 `league/` 를 모듈 경로에 넣으므로, `.venv` 가 없어도(`setup --no-dev`) 되고 저장소 폴더에서 바로 됩니다. 상대 경로는 지금 폴더 기준이고, 프로필 경로는 거기서 못 찾으면 저장소 루트 기준으로 찾습니다.

### 한 판

```
scripts/cec.sh play --white profiles/test/standard.json --black profiles/test/attacker.json --opening 0 --seed 1 --base-budget 2000 --db data/demo/play.sqlite --run try
```

- 수마다 한 줄(선수 평가, 깊이, 노드, 남은 예산, 심판 평가, 정확도 손실)을 찍고, 끝에 결과, 예산, 이벤트를 보여 줍니다.
- `--db` 를 주면 저장합니다. 실행 이름은 `--run`(기본 `play`), 판 이름은 `--job-id`(기본 `game`)입니다. 같은 실행에 같은 판 이름이 있으면 두기 전에 `error: job 'game' already exists in run 'try'; give another --job-id or --run` 으로 멈추므로, 두 번째 판부터는 `--job-id` 를 바꿉니다.
- 그 밖의 옵션은 `--referee`, `--fen`, `--openings`, `--tournament`, `--armageddon`, `--quiet` 입니다.

확인함(B 2,000): `result: 1-0 (adjudication_resign, 38 plies)`, `event: ply 18 blunder by b`, `stored in data/demo/play.sqlite (run 'try')`.

### 여러 판: 작업 파일

작업 파일은 작업의 JSON 목록(또는 `{"jobs": [...]}`)입니다. 작업 하나가 한 판입니다.

```json
[
  {"job_id": "try/0001", "white": "profiles/test/standard.json", "black": "profiles/test/attacker.json",
   "opening": {"fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"}, "seed": 11},
  {"job_id": "try/0002", "white": "profiles/test/attacker.json", "black": "profiles/test/standard.json",
   "opening": {"fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"}, "seed": 12,
   "referee_mode": "on_demand"}
]
```

| 키 | 뜻 |
|---|---|
| `job_id` | 실행 안에서 하나뿐인 이름. 없으면 `job/000000` 꼴로 붙습니다 |
| `white`, `black` | 프로필 경로, 프로필 JSON, 또는 `{"profile": {...}, ...}` 선수 명세 |
| `opening` | `{"fen": "...", "id": 번호}`. 없으면 체스 시작 배치 |
| `seed` | 경기 시드. 없으면 (실행 시드, 실행 이름, `job_id`)에서 만듭니다 |
| `referee_mode` | `every_move`(기본, 설정 파일), `on_demand`, `off` |
| `tournament`, `armageddon`, `base_budget` | 대회 배수 이름, 아마겟돈 여부, 이 판의 B |

전체 목록은 `league/cec/game.py` 머리의 설명에 있습니다. 위 내용을 `data/demo/jobs.json` 으로 저장했다면:

```
scripts/cec.sh batch data/demo/jobs.json --db data/demo/batch.sqlite --run try --jobs 2 --base-budget 2000
scripts/view.sh --db data/demo/batch.sqlite --open
scripts/cec.sh pgn --db data/demo/batch.sqlite --run try --out data/demo/try.pgn
```

확인함: `2 played, 0 skipped (already stored), 0 failed, 2.0s`, 다시 실행하면 `0 played, 2 skipped`, PGN 2판.

결과가 가는 곳과 재개:

- 판은 `--db` 의 SQLite 파일에, `--run` 이름의 실행 아래 저장됩니다.
- 같은 `--run` 으로 다시 실행하면 끝난 `job_id` 는 건너뜁니다. 끊겼다가 이어도 기록이 같습니다.
- 실행은 만들 때의 설정에 묶입니다. B 같은 설정을 바꿔 같은 실행을 열면 멈춥니다(11절).

## 8. 마일스톤 2 측정

### 8.1 단계와 예상 시간

정식 측정은 8.2절의 `scripts/m2-measure.sh` 로 돌립니다. 단계 하나만 돌리려면 `scripts/m2-measure.sh --steps 단계`(아래 표의 첫 칸)를 씁니다. 표의 둘째 칸은 그 단계가 실행하는 도구와 인자입니다.

| 단계 | 도구와 인자 | 판 수 | CPU 시간(추정) | 8코어(동시 7판) | 4코어(동시 3판) | 출력 |
|---|---|---|---|---|---|---|
| `openings` (확인) | `cec openings --verify --min-count 800` | 포지션 800~960개 | 약 3분(프로세스 하나) | 약 3분 | 약 3분 | 오프닝 모음의 `meta` |
| `openings` (필요할 때 생성) | `cec openings --count 960 --seed 2026` | 960개 | 약 10~15시간 | 약 1.5~2시간 | 약 3.5~5시간 | `data/openings-960.json`, 진행분 `.partial` |
| `repro` | `m2_repro.py --games 100` | 100판 × 4번 | 약 0.8시간 | 약 15분 | 약 25분 | `reports/m2-repro.md`, `data/m2/repro.sqlite` |
| `stability` | `m2_stability.py` | 5,000 | 약 8시간 | 약 1.2시간 | 약 2.7시간 | `reports/m2-stability.md` |
| `stockfish-external` | `m2_stockfish_external.py` (동시 2판 고정) | 1,000 | 약 1~1.5시간 | 약 30~45분 | 약 30~45분 | `reports/m2-stockfish-external.md`, `data/m2/stockfish-external-*.jsonl` |
| `band` | `m2_band.py --games 240` | 240 | 1.4시간(측정값) | 약 12분 | 약 30분 | `reports/m2-band.md` |
| `sensitivity` | `m2_sensitivity.py --games 400` | 9,600 (늘리면 약 19,000까지) | 약 12~24시간 | 약 1.7~3.5시간 | 약 4~8시간 | `reports/m2-sensitivity.md` |
| `talent` | `m2_talent.py --games 400 --limit` | 약 11,000~12,000 (예산 2~32배 판 포함) | 약 30~60시간(가장 불확실, 상한 아님) | 약 4~9시간 | 약 10~20시간 | `reports/m2-talent.md` |
| `referee` | `m2_referee.py --games 200` | 200 + 재생 700 | 약 1.5~6시간 | 약 15분~1시간 | 약 30분~2시간 | `reports/m2-referee.md` |
| `bcal` (끝남, 기본 단계 아님) | `m2_bcal.py --b-list 5000,10000,20000,40000 --games 200` | 800 | 4.26시간(측정값) | 약 40분 | 약 1.4시간 | `reports/m2-bcal.md` |
| 합계(기본 단계, 오프닝 생성 제외) | | | 약 55~100시간 | 약 8~16시간 | 약 19~35시간 | |

시간은 추정입니다. 이렇게 구했습니다.

- 기준은 여기서 잰 값입니다. 강도 대역 판(B 30,000, 매 수 심판)은 판당 CPU 20.7초에 76수였고, B 측정 800판은 CPU 4.26시간이었습니다.
- 다른 도구의 판당 비용은, 각 도구를 B 1,000으로 몇 판씩 둔 기록(8.2절의 `--quick`)에서 판당 노드 수(선수, 심판, 오프닝 지식 탐색)를 강도 대역 판과 견준 비율로 구했습니다. 예: 안정성 판은 강도 대역 판의 0.28배라서 판당 약 5.8초입니다.
- 범위가 있는 칸은 판 수 늘리기 규칙(95% 구간이 기준선에 걸치면 판 수를 두 배씩, 최대 1,600판)에 따라 달라집니다. 재능 검증은 예산 배율이 큰 판(한계 측정은 32배까지)이 많고 늘리기 규칙도 걸려서, 위 값을 넘을 수 있습니다.
- 벽시계 시간은 CPU 시간을 동시 경기 수로 나눈 값입니다. 다른 일을 함께 하면 더 걸립니다(여기서는 판 하나의 벽시계 시간이 CPU 시간의 1.6배였습니다).
- 동시 경기 수의 기본값은 논리 코어 수 − 1입니다. 하이퍼스레딩이 있는 PC(예: 8코어 16스레드)는 기본이 15가 되므로, 표처럼 `--jobs` 를 물리 코어 수 − 1로 주기를 권합니다.
- 재현성의 A 실행(100판)은 일부러 작업 프로세스 하나로 두므로 코어 수와 관계없이 약 9분이 걸립니다.
- 오프닝 생성: B 20,000으로 960개를 만든 실행(3,657번 시도, 작업 3개)이 벽시계 약 3.4시간 걸렸습니다(다른 측정과 함께 돈 4코어 장비). 작업 하나로 치면 약 10시간이고, B 30,000은 노드가 1.5배라서 약 15시간입니다. 장비가 붐볐던 만큼을 빼면 CPU 약 10시간이므로 10~15시간으로 적었습니다.

도구를 직접 돌릴 때는 저장소 폴더에서 `.venv/bin/python tools/m2_repro.py --games 100 --jobs 3` 처럼 Python으로 실행합니다(윈도우 `.venv\Scripts\python.exe`, `.venv` 가 없으면 `python3`). 도구 파일에는 실행 권한이 없습니다.

### 8.2 한 번에: m2-measure

```
scripts/m2-measure.sh --dry-run                    # 계획과 끝난 단계만 보여 줌
scripts/m2-measure.sh --jobs 7                     # 남은 정식 측정 전부 (8코어 PC)
scripts/m2-measure.sh --steps repro,stability      # 이 단계만
scripts/m2-measure.sh --redo band                  # 끝난 단계를 다시 (저장된 판은 건너뜀)
scripts/m2-measure.sh --quick --out /tmp/m2q       # 모든 단계를 장난감 크기로
```

정식 모드는 리포트를 새로 씁니다:

- 단계가 돌면 그 단계의 `reports/m2-*.md` 를 새로 씁니다. git에 올라간 파일이므로 `git status` 에 바뀐 것으로 나옵니다. 예전 리포트를 남기려면 먼저 커밋하거나 복사해 둡니다.
- 지금 `reports/m2-band.md` 와 `reports/m2-bcal.md` 는 240개 모음으로 잰 것입니다. 측정 도구의 실행 이름에는 오프닝 모음의 요약값이 들어가므로, `band` 단계는 지금 모음으로 처음부터 다시 둡니다(CPU 약 1.4시간).
- `bcal` 은 기본 단계에 없습니다. `--steps bcal` 이나 `--steps all` 은 스톡피시 800판(CPU 4.26시간)을 다시 두고, B = 30,000의 근거인 `reports/m2-bcal.md` 를 바꿉니다. 스톡피시의 약화 모드가 무작위라서 그 판들은 같은 결과로 다시 나오지 않습니다. B를 다시 잴 때만 돌립니다.

순서와 이유:

1. `openings`: 오프닝 모음을 확인합니다. 모든 단계가 이 모음을 씁니다.
   - 설정의 모음(`config/league.toml` 의 `[openings] file`, 또는 `--openings 파일`)이 800개 이상이고 지금 실행 파일과 지금 B(심판 노드 8B)로 만들었거나 확인한 것이면 그대로 씁니다. 2026-11-29 현재 `data/openings-provisional.json` 이 이 상태라서 이 단계는 바로 끝납니다.
   - 확인이 안 된 모음이면 `data/m2/logs/openings-verify.json` 으로 확인한 뒤, 800개 이상 남을 때만 원래 파일을 바꿉니다. 모자라면 원래 파일은 그대로 두고 멈춥니다. 그때는 새 모음을 만들어(8.1절 둘째 줄) `--openings` 로 줍니다.
   - 800개보다 적은 모음이면 `data/openings-960.json` 을 쓰고, 없으면 960개를 새로 만듭니다. 새로 만든 모음은 그 자리에서 확인된 것으로 칩니다. 만들기는 `.partial` 파일로 이어서 합니다. 이때 설정 파일은 바꾸지 않으므로, 새 모음을 리그의 모음으로 삼으려면 `[openings] file` 을 직접 바꿉니다.
   - 측정 도구도 같은 것을 봅니다: 모음을 만든(확인한) 실행 파일, 심판 가문, 그리고 모음의 `meta` 에 적힌 심판 노드(`verified_final_nodes`, 확인한 적이 없으면 `final_nodes`)가 설정 파일 B의 8배인지입니다. `--base-budget` 으로 다른 B에서 두는 도구도 리그의 모음을 쓰므로 설정 파일의 B를 기준으로 봅니다.
2. `repro`, `stability`, `stockfish-external`: 엔진과 실행기가 믿을 만한지 먼저 봅니다. 여기서 문제가 나와 엔진을 고치면 강도 측정은 모두 다시 해야 하기 때문입니다.
3. `band`, `sensitivity`, `talent`: 강도 측정입니다. `talent` 는 `--limit` 을 함께 주어 재능 사다리와 한계 측정을 한 번에 합니다.
4. `referee`: 마지막입니다. 다른 데이터베이스(`data/m2/*.sqlite`, `data/m3/*.sqlite`)에서 기권·무승부 판정이 난 판을 뽑아 끝까지 다시 두므로, 앞 단계의 판이 많을수록 좋습니다. 무승부 판정은 지금 판정 기준(두 선수 ±1폰, 16수)으로 둔 판만 셉니다.

동시 경기 수: `--jobs` 를 주지 않으면 논리 코어 수 − 1입니다. `stockfish-external` 은 한 판에 엔진 둘을 띄우고 실제 시계 판도 있어서 언제나 2판씩 둡니다.

재개, 기록, 종료 코드:

- 도구마다 끝난 판을 건너뜁니다. 그 위에 스크립트가 단계마다 `data/m2/logs/<단계>.done` 을 남기고, 다음 실행에서는 명령, 엔진 실행 파일, 오프닝 모음이 같으면 그 단계를 건너뜁니다. `--jobs` 만 바뀐 것은 같은 것으로 봅니다(재현성은 작업 프로세스 수가 실행 이름에 들어가므로 다르게 봅니다).
- 판정(도구의 종료 코드): 0 통과, 1 실패 또는 부분 실행(리포트를 봅니다), 3 오류 없이 판 수만 모자람, 2 설정 오류. 강도 대역, 민감도, B 측정은 값과 관계없이 0을 돌려주므로 "finished (read the report)" 로 적습니다.
- 실패나 부분 실행으로 끝난 단계도 `.done` 이 남고, 다음 실행에서는 그 판정을 다시 보여 주며 건너뜁니다. 저장된 판이 같으므로 다시 돌려도 판정은 같습니다. 엔진이나 설정을 고친 뒤 다시 재려면 `--redo 단계` 를 줍니다.
- 리포트가 새로 쓰이지 않았으면 오류로 보고 `.done` 을 남기지 않습니다. 한 단계가 오류로 끝나도 다음 단계로 갑니다.
- 끝에 요약표를 찍습니다. 스크립트의 종료 코드는 0(모두 통과), 1(오류가 난 단계가 있음), 3(오류는 없지만 실패, 부분 실행, 건너뛴 단계가 있음)입니다. 빠른 점검은 부분 실행이 정상이라 오류가 없으면 0입니다.
- 단계마다의 출력은 `data/m2/logs/<단계>.log` 에 이어 붙입니다. 이 폴더는 git이 무시합니다. Ctrl+C로 끊어도 되고, 다시 실행하면 이어 둡니다.
- 엔진을 다시 빌드하면 `openings` 단계가 새 실행 파일로 모음을 다시 확인합니다. 그 뒤 도구들이 예전 빌드의 판이 든 실행을 이으려다 멈출 수 있으므로, 먼저 `data/m2/*.sqlite` 를 다른 이름으로 옮겨 둡니다(11절의 빌드 변경).

Stockfish가 필요한 단계는 `stockfish-external` 과 `bcal` 입니다. 설정한 경로에 파일이 없으면 이렇게 알리고 건너뜁니다. `stockfish-external` 은 python-chess도 필요하고, 없으면 `needs python-chess` 로 건너뜁니다.

```
stockfish-external  skipped   Stockfish not found at /nonexistent/stockfish; give its full path in [stockfish] path of config/league.toml (or CEC_STOCKFISH)
```

빠른 점검 `--quick --out 폴더`:

- 모든 단계를 B 1,000과 몇 판으로, 동시 2판 이하로 돌립니다(재현성 2판 × 4, 안정성 6판, 스톡피시 4판, 강도 대역 6판, 민감도 시야 한 칸 2판씩, 재능 1차 각성·유리 멘탈 하나와 한계 사슬 2판씩, 심판 2판과 재생 몇 판, `bcal` 은 B 500·1,000).
- `--out` 아래에만 씁니다: 설정 파일과 시험 프로필의 사본, 오프닝 8개짜리 모음(만들고 다시 확인), 데이터베이스, 리포트, 로그. `data/m2/` 와 `reports/` 는 건드리지 않습니다.
- `--out` 은 새 폴더나 빈 폴더, 또는 예전 빠른 점검이 만든 폴더(`.cec-m2-quick` 표시 파일이 있음)여야 합니다. 다른 파일이 있는 폴더, 파일, 저장소의 `data/m2`·`reports`·`.git` 등의 안은 거부합니다.
- 리포트의 판정은 판 수가 모자라므로 "부분 실행" 이 정상입니다. 명령과 경로가 맞는지 보는 용도입니다.

확인함: 빈 폴더로 `--quick --out` 을 돌려 8단계가 67초에 모두 `done` 이었고(동시 경기 2), 다시 실행하니 모든 단계를 건너뛰었습니다. `--redo band` 는 그 단계만, `--steps bcal` 은 7~8초였습니다. 정식 모드는 `--dry-run` 과, Stockfish를 없앤 `--steps bcal`(건너뜀, 종료 코드 3)만 돌려 보았습니다. 이때 `data/m2/` 와 `reports/` 에는 아무것도 생기지 않았습니다. 확인이 모자라는 경우는 설정의 B를 1,000으로 바꿔 재현했습니다: 871개 중 712개만 남아 멈췄고(9초), `data/openings-provisional.json` 은 바뀌지 않았습니다.

### 8.3 명세의 확인 항목과 명령

- 재현성의 "윈도우와 리눅스에서도 같은지": 두 장비에서 같은 커밋과 같은 오프닝 모음으로 `scripts/m2-measure.sh --steps repro` 를 돌리고, 두 `reports/m2-repro.md` 의 `전체 지문(A)` 줄을 견줍니다. 빠른 점검 크기에서는 CI가 이미 견줍니다: 윈도우 작업이 로그에 찍은 지문 `9e45b63d…` 가 이 리눅스 장비의 빠른 점검 값과 같았고, `cec.cmd play`(시드 1, B 2,000)의 수순과 데모 4판의 결과도 리눅스와 같았습니다. 윈도우 실행 파일은 SHA-256이 달라서 그쪽에서는 `openings` 단계가 먼저 모음을 다시 확인합니다(그 파일의 `meta` 가 바뀝니다).
- "빌드가 바뀌면 perft, 규칙 대조, 재현성, 가문당 500판 안정성을 다시 돌린다": 순서대로 `scripts/check.sh --only perft-report,rules-cases`, `scripts/m2-measure.sh --steps repro`, `.venv/bin/python tools/m2_stability.py --games 500 --jobs 3 --db data/m2/stability-500.sqlite --report reports/m2-stability-500.md` 입니다. 그 전에 예전 빌드의 `data/m2/repro.sqlite` 를 다른 이름으로 옮겨 둡니다(11절의 빌드 변경). 안정성 500판은 정식 5,000판 리포트를 덮지 않도록 다른 이름으로 씁니다.

## 9. 검사와 테스트: check

```
scripts/check.sh                       # 빠른 검사
scripts/check.sh --full                # 전체 검사
scripts/check.sh --only runner-tests   # 이 단계만 (쉼표 목록)
scripts/check.sh --full --keep-going   # 실패해도 끝까지
```

| 단계 | 명령 | 모드 | 여기서 걸린 시간 |
|---|---|---|---|
| `cargo-test` | `cargo test --release` (engine/) | 빠름, 전체 | 566개(무시 10개, 2026-11-30 결정 반영 뒤). `-j 2` 로 처음 빌드 포함 약 3분 반. 선별 빌드는 `cargo test --release --features tuning --target-dir target/tuning` 로 따로 돌립니다(같은 566개) |
| `clippy` | `cargo clippy --release --all-targets -- -D warnings` (설치돼 있을 때만) | 빠름, 전체 | 3~4초, 다시 1초 미만. 경고 0건 |
| `runner-tests` | `python -m unittest discover -s tests` (league/) | 빠름, 전체 | 50초쯤, 521개(2026-12-01 해설 측정 도구, 도전 끌어 놓기와 두 검증 반영 뒤. python-chess 가 없으면 4개를 건너뜀, 스톡피시가 없으면 1개를 더 건너뜀) |
| `mcts-tables` | `tools/gen_mcts_tables.py --check` (MCTS 점수 눈금 표가 엔진 소스와 같은지) | 빠름, 전체 | 1초 미만 |
| `perft-report` | `tools/perft_report.py --out <로그 폴더>/m1-perft.md` | 전체 | 3~4초, 32개 모두 일치 |
| `rules-cases` | `tools/rules_cases.py` | 전체 | 38초, 78,809개 |
| `uci-conformance` | `tools/uci_conformance.py` | 전체 | 105~107초, 약 36,100개 |
| `difftest` | `tools/difftest.py --games 3000` | 전체 | 207~241초(`--jobs 2`), 불일치 0건 |
| `engine-checks` | `tools/m2_engine_checks.py` | 전체 | 132~155초, 678,281개 |
| `runner-checks` | `tools/m2_runner_checks.py` | 전체 | `determinism` 구역을 뺀 나머지 477~481초, 247개(윈도우에서 돌리는 6구역만은 453초, 101개). `determinism` 구역은 따로 75초, 15개 |
| `m3-engine-checks` | `tools/m3_engine_checks.py` (다섯 가문의 견고성, 재현성, 노드 장부. 예전 실행 파일과 견주는 `compat` 구역은 건너뜀) | 전체 | 마일스톤 3 병합 뒤 752,601개(예전 실행 파일을 준 실행 기준). 시간은 이 스크립트로 재지 않았습니다 |
| `m3-runner-checks` | `tools/m3_runner_checks.py` (마일스톤 3 실행기 검사, 대국 없음) | 전체 | 1초 미만, 75개 |

- 빠른 검사 전체는 처음 2분 40초~3분 10초, 다시 돌리면 1분 20초였습니다.
- 전체 검사의 도구들은 python-chess가 필요합니다(없으면 `skipped`).
- `--jobs` 는 도구가 함께 띄우는 엔진 수이고 기본은 논리 코어 수 − 1, 최대 3입니다. `runner-checks` 에는 이 값이 가지 않습니다. 그 도구의 `determinism` 구역은 작업 프로세스 1, 2, 3개로 같은 판을 두어 견주므로 잠깐 3판을 동시에 둡니다.
- 로그는 단계마다 임시 폴더의 새 `cec-check-…` 폴더에 남고, 끝에 경로를 알려 줍니다(지우지 않으므로 가끔 지웁니다). `--logs 폴더` 로 바꿀 수 있습니다. perft 보고서도 이 폴더에 쓰므로 `reports/m1-perft.md` 는 바뀌지 않습니다.
- `cargo` 는 `engine/target` 에 빌드합니다. 다른 측정이 같은 실행 파일을 쓰는 중이면, 소스를 고친 뒤 검사를 돌리는 것만으로 실행 파일이 바뀌어 그 측정이 멈춥니다(11절의 빌드 변경). 그럴 때는 `CARGO_TARGET_DIR` 을 다른 폴더로 주고 돌립니다.
- 윈도우에서 `runner-checks` 는 `budget`, `modes`, `stockfish`, `elo`, `openings`, `tools` 구역만 돌립니다. 나머지 구역은 리눅스 전용 기능을 씁니다(11절).
- CI(GitHub Actions의 자동 검사, `.github/workflows/ci.yml`)는 커밋을 올릴 때마다 돕니다. 우분투와 윈도우에서 엔진 빌드, `cargo test --release`, 실행기 단위 테스트를 돌리고, 윈도우에서는 `scripts-windows` 작업이 이 가이드의 스크립트를 실제로 돌립니다: `setup.cmd`, `demo.cmd`(4판), 하위 폴더에서의 `view.cmd`, `cec.cmd play`, PowerShell 7 프롬프트의 `m2-measure.ps1 --quick --steps openings,repro,band`, Windows PowerShell 5.1과 Python 3.11의 `check.ps1 --only runner-tests`, 개발 도구까지 넣는 `setup.cmd`. 데모의 다시보기 페이지와 PGN, 빠른 측정의 리포트는 그 실행의 결과물(artifact)로 받을 수 있습니다.

확인함: 위 시간은 `CARGO_TARGET_DIR` 을 빈 폴더로 주거나 새로 받은 저장소에서 잰 것입니다. 이 장비의 동시 경기 제한 때문에 `scripts/check.sh --full` 을 한 명령으로는 돌리지 않았습니다. `runner-checks` 를 뺀 전체 검사 단계는 `--jobs 2` 로 9분 5초에 통과했고, `runner-checks` 는 `determinism` 구역을 빼고 직접 돌렸습니다. 윈도우용 6구역은 리눅스에서 따로 돌려 101개가 모두 통과했습니다.

## 10. 설정 바꾸기

설정은 `config/league.toml` 한 파일입니다. 사용자가 손댈 만한 값은 다음 넷입니다.

```toml
[budget]
base_budget = 30000                          # B: 표준 선수가 한 수에 쓰는 평균 노드 수

[engine]
path = "engine/target/release/cec-engine"    # 저장소 루트 기준. 윈도우에서도 .exe 없이 두어도 됨

[stockfish]
path = "/usr/games/stockfish"                # 전체 경로나 PATH의 이름 (2절)

[run]
concurrency = 0                              # batch 의 기본 동시 경기 수. 0이면 논리 코어 수 − 1
```

- `base_budget`: 판의 예산(기본분 30B, 수마다 0.5B 추가, 계산 능력치 배율)과 심판 노드(8B)가 여기서 나옵니다. 바꾸면 측정 도구는 예전 판을 읽지 않고 새 실행으로 둡니다. 오프닝 모음도 새 B로 다시 확인해야 합니다(8.2절). 명령마다 바꾸려면 `--base-budget` 을 씁니다.
- `[engine] path`: 윈도우에서는 실행기가 파일이 없을 때 `.exe` 를 붙여 찾습니다(`league/cec/config.py` 147행). 환경 변수 `CEC_ENGINE` 이 있으면 그것이 우선입니다.
- `[stockfish] path`: 환경 변수 `CEC_STOCKFISH` 가 우선입니다. 전체 경로나, PATH에 있는 프로그램 이름으로 씁니다. 윈도우에서는 실행기가 파일이 없을 때 `.exe` 를 붙여 찾습니다.
- `[run] concurrency`: `scripts/cec.sh batch` 에서 `--jobs` 를 생략했을 때만 씁니다. 측정 도구의 `--jobs` 기본값은 이 값과 관계없이 도구마다 2나 3이고, `scripts/m2-measure.sh` 는 `--jobs` 를 직접 넘깁니다.
- 판정 기준(`[adjudication]`), 이벤트 기준(`[events]`), 환율, 재능 배율도 이 파일에 있습니다. 측정 결과를 바꾸므로 측정 중에는 바꾸지 않습니다.

스크립트가 쓰는 환경 변수: `CEC_PYTHON`(쓸 Python), `CEC_ENGINE`, `CEC_STOCKFISH`, `CARGO_TARGET_DIR`.

## 11. 문제 해결

**엔진이 없다.** 스크립트는 `engine binary not found: ...` 로 멈춥니다. 실행기는 이렇게 말합니다.

```
error: cannot start white:standard (/nonexistent/cec-engine): [Errno 2] No such file or directory: '/nonexistent/cec-engine'
```

`scripts/setup.sh` 를 실행하거나 `engine/` 에서 `cargo build --release` 를 합니다. `CARGO_TARGET_DIR` 을 쓰면 `CEC_ENGINE` 도 맞춥니다(3절).

**Python을 못 찾는다, 버전이 낮다.** `Python 3.11 or newer was not found` 가 나오면 3.11 이상을 설치하거나 `CEC_PYTHON` 에 python 실행 파일 경로를 넣습니다. 윈도우에서 `python` 을 치면 Microsoft Store가 열리는 경우는 python.org 설치 파일로 설치하고 "Add python.exe to PATH" 를 켭니다.

**가상환경을 못 만든다.** 데비안·우분투에서는 `sudo apt install python3-venv`(Python 3.11이면 `python3.11-venv`)가 먼저 필요합니다. 또는 `scripts/setup.sh --no-dev` 로 가상환경 없이 씁니다.

**`.ps1` 을 직접 실행하면 막힌다.** 윈도우의 기본 실행 정책이 막는 것입니다. `scripts\이름.cmd` 를 쓰면 됩니다. PowerShell 프롬프트에서 `.ps1` 을 쓰려면 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\demo.ps1` 처럼 실행합니다. 이 방법은 그 명령에만 적용되고 시스템 설정을 바꾸지 않습니다.

**Stockfish가 없다.** `Stockfish not found at /usr/games/stockfish` 는 B 측정과 스톡피시 안정성 측정에서만 나옵니다. 설치한 뒤 `[stockfish] path` 나 `CEC_STOCKFISH` 에 전체 경로를 줍니다. `scripts/m2-measure.sh` 는 이 두 단계만 건너뜁니다.

**오프닝 모음이 오래됐다.** 엔진을 다시 빌드하면 측정 도구가 멈춥니다.

```
error: opening set .../stale-openings.json cannot be used for a measurement: it was last checked with engine binary
0123456789ab..., the binary in use is 53da1f634879.... Check it with `python -m cec openings --verify` (from league/),
generate a new one, or pass --allow-stale-openings to measure anyway
```

`scripts/m2-measure.sh --steps openings` 가 확인을 대신 해 줍니다. 실행기 명령을 직접 쓸 때는 `scripts/cec.sh openings --verify --file 모음 --min-count 800` 입니다. `--out` 을 주지 않으면 확인한 결과를 같은 파일에 씁니다. 남은 수가 `--min-count` 보다 적으면 아무 파일도 쓰지 않고 종료 코드 1로 멈추므로, 쓰는 중인 모음이 줄어들지 않습니다. `--allow-stale-openings` 는 확인 없이 재게 하고 리포트 머리에 그 사실을 적습니다. 정식 측정에는 쓰지 않습니다.

**엔진이 바뀌었다(빌드 변경).** 이미 판이 있는 실행을 다른 실행 파일로 이으려 하면 멈춥니다.

```
error: run 'try' was started with another engine binary (53da1f634879..., now 3e6cf4f9973d...); use a new run name or allow the build change
```

측정 도구의 실행 이름에는 실행 파일이 들어가지 않으므로, 빌드를 바꾼 뒤 같은 도구를 다시 돌리면 이 오류가 납니다. 예전 데이터베이스를 지우지 말고 옮겨 두거나(`data/m2/band.sqlite` → `data/m2/band-old.sqlite`) `--db` 로 새 파일을 줍니다. `--allow-build-change` 는 두 빌드의 판을 한 실행에 섞으므로 정식 측정에는 쓰지 않습니다. 측정이 도는 중에 실행 파일이 바뀌면 그 판은 저장하지 않고 배치가 멈춥니다. 데모는 실행 이름에 실행 파일의 요약값이 있어서 이 문제가 없습니다.

**실행 이름과 재개.** 같은 `--run` 은 같은 설정으로만 이어집니다. B를 바꿔 같은 실행을 열면 다음처럼 멈춥니다.

```
error: run 'try' in .../batch.sqlite was created with another configuration (its base budget is 2000, now 1000;
other settings may differ as well). Games played under different settings are never mixed in one run: use another
run name or another database
```

`job_id` 는 같은데 내용(프로필, 시드, 오프닝 등)이 다른 작업도 멈춥니다(작업 파일의 시드 하나를 바꿔 본 결과).

```
error: run 'try' already holds 1 of these jobs played under other settings (first: 'try/0002'). Stored games are never
reused for a different job: use another run name or another database
```

새 실행 이름이나 새 파일을 씁니다.

**Ctrl+C로 끊었다.** 끝난 판은 판 단위로 저장돼 있습니다. 같은 명령을 다시 실행하면 이어 둡니다. README에 따르면 실행기를 강제로 꺼도(`kill -9`) 작업 프로세스와 엔진 프로세스는 남지 않습니다.

**디스크와 git.** `*.sqlite*` 와 스크립트가 만든 `data/demo/`, `data/view/`, `data/m2/logs/` 는 git에 올라가지 않습니다. `stockfish-external` 이 남기는 `data/m2/stockfish-external-*.jsonl` 도 올라가지 않습니다. 정식 측정이 쓰는 `reports/m2-*.md` 는 바뀐 것으로 보입니다(8.2절).

**윈도우에서 알아 둘 것.** 아래는 코드에서 확인했고 윈도우에서 돌려 보지는 않았습니다.

- 실행기는 윈도우에서 자식 프로세스의 CPU 시간을 알 수 없어 `cpu_ms` 를 비워 둡니다. 강도 대역 리포트의 리그 예상 시간은 그때 벽시계 시간으로 계산합니다.
- `tools/m2_runner_checks.py` 의 `adjudication`, `faults`, `events`, `wire` 구역은 엔진을 `#!/bin/sh` 로 시작하는 `.sh` 파일로 감싸 띄우고(390~396행, 쓰는 곳 638행과 1144행), `determinism` 구역은 `start_new_session`(1591, 1619행), `os.killpg`(1598, 1631행), `signal.SIGKILL`(1624행)을 씁니다. 모두 윈도우에 없으므로 `scripts\check.cmd --full` 은 나머지 6구역만 돌립니다.
- 개발용 `tools/m2_search_probe.py` 와 `tools/m2_tactics.py` 는 Stockfish를 리그와 같은 곳(`CEC_STOCKFISH`, `[stockfish] path`)에서 찾고, 윈도우에서는 엔진 기본 경로에 `.exe` 를 붙입니다. 이 두 도구는 스크립트가 쓰지 않습니다.
- `scripts/.gitattributes` 가 `.sh` 를 LF, `.cmd` 를 CRLF로 받게 하므로, 윈도우에서 받은 저장소를 Git Bash나 WSL에서 써도 `.sh` 가 깨지지 않습니다.

## 12. 이 가이드에서 확인한 것과 못 한 것

확인한 것(리눅스, 새로 받은 저장소 포함):

- `scripts/setup.sh`, `scripts/demo.sh`(Python 3.13과 3.11, 재개, 화면 없는 장비), `scripts/view.sh`, `scripts/cec.sh`(`play`, `batch`, `pgn`, `.venv` 없는 Python), `scripts/m2-measure.sh`(`--quick`, 재실행, `--redo`, `--steps bcal`, Stockfish 없음, 정식 `--dry-run`, 확인 실패 때 모음 보존, 잘못된 `--out` 거부), `scripts/check.sh`(빠른 검사, 전체 검사의 각 단계).
- 잘못된 옵션(없는 파일, 파일을 폴더로 준 것, 빈 `--only`, 없는 실행 이름, 쓸 수 없는 `CEC_PYTHON`)이 추적 정보 없이 한 줄 오류로 멈추는 것.
- 5.3절의 질의, 6절의 UCI 명령, 11절의 오류 메시지.
- 다시보기 페이지를 헤드리스 Chrome으로 그리고 눌러 본 것.

못 한 것:

- 윈도우용 `.cmd`·`.ps1` 은 이 장비에 PowerShell이 없어 GitHub Actions의 윈도우 장비에서만 돌렸습니다(9절의 CI 목록). 거기서 돌리지 않은 것: 더블클릭과 끝의 키 대기, 윈도우에서 브라우저가 열리는 것, `check.cmd --full`, `m2-measure.cmd` 정식 모드, Stockfish가 필요한 단계.
- macOS에서의 실행 전체, brew·winget 설치 명령, 체스 GUI 프로그램과 온라인 분석 보드, Chrome 밖의 브라우저.
- 정식 크기의 측정(시간은 8.1절의 추정입니다), 정식 모드의 오프닝 생성, 가상환경에 pip가 없을 때의 `ensurepip`·`uv` 갈래.
- `tools/m2_runner_checks.py` 의 `determinism` 구역(동시 3판)과, 그것을 포함한 `scripts/check.sh --full` 한 번의 실행.
