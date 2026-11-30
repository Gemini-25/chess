# 경기 기록 데이터베이스 구조

경기 실행기(`league/cec`)가 쓰는 SQLite 파일의 구조입니다. 스키마 버전은 2이고, 정의는 `league/cec/store.py`의 `SCHEMA`에 있습니다.

- 기준 날짜: 2026-11-29
- 버전 2에서 `runs.config_hash`, `games.job_hash`, `games.opening_plies`가 더해졌습니다. 버전 1 파일은 열리지 않습니다(측정을 다시 해야 하는 빌드 변경과 함께 바뀌었습니다).

## 기본 규칙

- **파일 하나:** 실행 하나(측정 도구 하나, 나중에는 리그 하나)가 SQLite 파일 하나를 씁니다. 측정 도구의 기본 위치는 `data/m2/<도구 이름>.sqlite`(알파베타 가문), 마일스톤 3 도구와 새 가문의 측정은 `data/m3/<도구 이름>.sqlite`이고, `*.sqlite*` 파일은 git에 올리지 않습니다.
- **쓰는 곳은 한 군데:** 파일을 연 부모 프로세스만 씁니다. 경기를 두는 작업 프로세스들은 끝난 판의 기록을 부모에게 넘기고, 부모가 판 하나를 트랜잭션 하나로 저장합니다. 저장 방식은 WAL이라서 쓰는 중에도 다른 프로그램이 읽을 수 있습니다(`Store(path, readonly=True)`).
- **판 단위 저장:** 판 하나의 `games`, `moves`, `events`, `errors` 행은 함께 들어가거나 함께 안 들어갑니다. 중간에 꺼도 반쯤 저장된 판은 없습니다.
- **재개:** 같은 실행(`runs.name`) 안에서 `job_id`가 이미 있는 판은 다시 두지 않습니다. 판은 작업 내용(시드 포함)만으로 정해지므로, 끊겼다 이어도 끊지 않은 실행과 같은 기록이 됩니다.
- **다른 설정의 판은 섞이지 않습니다:** 실행 하나는 만들 때의 설정에 묶입니다(`runs.config_hash`). 기준 예산, 환율, 재능 배율, 판정 기준 같은 값이 달라진 설정으로 같은 이름의 실행을 열면 오류로 멈춥니다. 저장된 판은 그 판을 만든 작업의 해시(`games.job_hash`)를 갖고 있어서, `job_id`만 같고 내용이 다른 작업(다른 프로필, 다른 예산 배율, 다른 시드)은 건너뛰지 않고 오류로 알립니다. 측정 도구는 실행 이름 뒤에 설정의 요약값을 붙이므로(`sensitivity-3f9a…`), 설정을 바꿔 다시 돌리면 새 실행이 생깁니다.
- **평가값의 기준:** 모든 평가값은 백 기준 센티폰입니다. 메이트는 `±(32000 − 남은 수)`로 바꿔 넣고, 원래의 메이트 수는 `*_mate` 열에 따로 둡니다(양수면 백이 메이트를 건다).
- **수 번호:** `ply`는 그 판의 시작 포지션(오프닝 FEN)에서 센 번째 수입니다. 이어 두는 판(`prefix_moves`가 있는 판)은 앞 수순 다음 번호부터 기록합니다. 체스 시작 배치에서 센 번호는 `games.opening_plies`를 더하면 됩니다. 무승부 판정의 "80수 이후"와 "최대 500수"는 이 더한 번호로 셉니다.
- **시드:** 0 이상 2^63 미만의 정수입니다(SQLite의 정수 범위에 맞춤).

## 표 목록

| 표 | 내용 |
| --- | --- |
| `meta` | 스키마 버전 |
| `runs` | 실행. 이름, 시드, 그 실행에 쓴 설정 전체의 사본 |
| `profiles` | 프로필 해시로 찾는 프로필 원문 |
| `openings` | 오프닝 모음 |
| `games` | 판마다 한 행 |
| `moves` | 수마다 한 행 |
| `events` | 해설 이벤트(블런더, 희생, 역전) |
| `errors` | 엔진 오류(불법수, 크래시, 응답 없음, 예산 초과, 엔진이 알린 내부 오류) |
| `failures` | 끝내지 못한 작업(심판 오류, 잘못된 작업) |

## meta

| 열 | 뜻 |
| --- | --- |
| `key`, `value` | `schema_version` = `2`. 버전이 다르면 프로그램이 파일을 열지 않습니다 |

## runs

실행은 판을 묶는 단위입니다. 한 파일에 여러 실행을 둘 수 있습니다(예: 재현성 검사의 네 가지 실행).

| 열 | 뜻 |
| --- | --- |
| `id` | 번호 |
| `name` | 실행 이름. 파일 안에서 하나뿐 |
| `purpose` | 용도(도구 이름 등) |
| `run_seed` | 실행 시드. 경기 시드는 (실행 시드, 용도 이름, 번호)에서 계산합니다 |
| `base_budget` | 실행을 만들 때 설정의 기준 예산 B. 판마다의 실제 값은 `games.base_budget`에 있습니다 |
| `config_json` | 실행을 만들 때의 설정 파일 전체(JSON). 명세의 "리그에 고정"에 해당합니다 |
| `config_hash` | 설정 가운데 대국과 판정을 정하는 부분(`budget`, `armageddon`, `talent`, `referee`, `adjudication`, `events`, `engine.hash_mb`)의 SHA-256. 이 값이 다른 설정으로는 같은 실행을 이어 쓸 수 없습니다. 경로, 감시 시간, 동시 경기 수는 들어가지 않습니다 |
| `engine_build`, `engine_binary` | 실행을 만들 때의 엔진 빌드 해시와 실행 파일 SHA-256 |
| `created_at` | 만든 시각(UTC) |

## profiles

| 열 | 뜻 |
| --- | --- |
| `hash` | 프로필 JSON(키를 정렬하고 공백을 뺀 형태)의 SHA-256. `games.white_hash` 등이 이 값을 가리킵니다 |
| `name` | 프로필의 이름 |
| `kind` | `cec`(선수), `referee`(심판), `uci`(스톡피시 같은 외부 엔진) |
| `family` | 가문 이름 |
| `json` | 프로필 원문. 외부 엔진은 실행 명령과 옵션, 수당 노드 수를 적습니다 |

같은 내용의 프로필은 한 번만 저장됩니다. 프로필 해시가 같으면 엔진에 넘긴 프로필이 글자 하나까지 같습니다.

- 실행기는 엔진이 고쳐 읽어야 하는 프로필(범위를 벗어난 값, 형식이 틀린 값, `family`가 없는 프로필)을 대국 전에 거부합니다. 그래서 저장된 프로필은 실제로 둔 프로필입니다.
- 선수를 다른 실행 파일, 추가 UCI 옵션, 노드 시계가 아닌 시계로 띄운 경우에는 그 내용이 프로필의 `runner` 키에 함께 들어가 해시가 달라집니다.
- 각성 선수의 프로필에는 간판 성향을 올리기 전의 성향이 `base_personality`로 들어 있습니다(엔진은 이 키를 읽지 않습니다).

## openings

| 열 | 뜻 |
| --- | --- |
| `set_name` | 모음 이름 |
| `idx` | 모음 안의 번호 |
| `fen` | 시작 포지션 |
| `moves` | 체스 시작 배치에서 이 포지션까지의 수순(UCI 표기) |
| `plies` | 수순의 길이(4, 6, 8: 백·흑이 같은 횟수를 둡니다) |
| `ref_cp` | 심판 평가(백 기준 센티폰) |

지금 측정 도구들은 오프닝을 `data/openings-provisional.json`에서 바로 읽습니다. 이 표는 리그가 오프닝 모음을 데이터베이스에 고정할 때 쓰려고 마련해 둔 자리입니다(`Store.save_openings`, `Store.load_openings`).

## games

| 열 | 뜻 |
| --- | --- |
| `id` | 번호 |
| `run_id`, `job_id` | 실행과 작업 이름. 둘의 조합은 하나뿐이고, 재개할 때 이 조합이 있으면 건너뜁니다 |
| `job_hash` | 그 판을 만든 작업의 해시: 두 선수(프로필, 시계, 예산 배율), 시작 포지션과 앞 수순, 시드, 기준 예산, 대회 배수, 심판 방식과 심판 프로필, 판정 기준, 설정의 `config_hash` 부분. 재개할 때 같은 `job_id`의 작업이 이 값과 다르면 건너뛰지 않고 멈춥니다 |
| `white_hash`, `black_hash` | 프로필 해시 |
| `white_name`, `black_name` | 선수 이름 |
| `opening_fen`, `opening_id` | 시작 포지션과 오프닝 번호 |
| `opening_plies` | 시작 포지션까지 이미 둔 수의 수. FEN의 수 번호와 둘 차례에서 계산합니다(체스 시작 배치면 0) |
| `prefix_moves` | 시작 포지션에서 미리 둔 수순(이어 두는 판에서만) |
| `seed` | 경기 시드 |
| `base_budget` | 이 판의 기준 예산 B |
| `tournament_permille` | 대회 배수(1000이 1배) |
| `white_base`, `white_inc`, `black_base`, `black_inc` | 한 판 예산의 기본분과 수당 추가분(노드). 노드 시계를 쓰지 않는 쪽은 비어 있습니다 |
| `referee_nodes` | 심판이 포지션마다 쓰는 노드 수 |
| `budgets_json` | 예산 계산 내역 전체(환율, 계산력 배율, 재능 배율, 대회 배수, 재확인 예산 등) |
| `referee_mode` | `every_move`(매 수), `on_demand`(선수 쪽 판정 조건이 맞은 수에서만), `off`(끔) |
| `referee_hash` | 심판 프로필의 해시 |
| `adjudication_json` | 이 판에 쓴 판정 기준 |
| `armageddon` | 아마겟돈 규칙이면 1 |
| `result` | `1-0`, `0-1`, `1/2-1/2` |
| `winner` | `w`, `b`, 무승부면 비어 있음 |
| `termination` | 종료 사유. 아래 표 참고 |
| `plies` | 둔 수의 수(앞 수순 포함) |
| `start_fen`, `start_ref_cp` | 대국이 시작된 포지션과 그때의 심판 평가(매 수 심판일 때만) |
| `attempts` | 몇 번 만에 끝났는지. 2면 응답 없음이나 크래시로 한 번 다시 둔 판입니다 |
| `engine_build`, `engine_dirty` | 엔진 빌드 해시(`engine/`을 마지막으로 바꾼 커밋의 앞 12자, 커밋하지 않은 변경이 있으면 `+dirty`)와 그 표시 |
| `engine_binary` | 엔진 실행 파일의 SHA-256. 커밋하지 않은 빌드끼리도 구별됩니다 |
| `white_nodes`, `black_nodes` | 선수가 쓴 노드 합계 |
| `referee_calls`, `referee_nodes_total` | 심판 탐색 횟수와 노드 합계(재확인 포함) |
| `fingerprint` | 두 선수의 수, 평가값, 깊이, 노드, 수순, 남은 예산과 결과·종료 사유를 묶은 해시. 재현성 비교에 씁니다 |
| `player_fingerprint` | 위에서 결과와 종료 사유를 뺀 해시 |
| `referee_fingerprint` | 심판 값과 이벤트를 묶은 해시 |
| `meta_json` | 작업에 붙인 꼬리표(대진 이름, 쌍 번호, 측정 대상이 어느 색인지 등) |
| `adjudication_log` | 판정 후보와 재확인 값의 기록(JSON). `ply`는 시작 포지션에서 센 번호, `game_ply`는 체스 시작 배치에서 센 번호입니다 |
| `started_at`, `wall_ms` | 시작 시각과 걸린 시간(벽시계). 재현 대상이 아닙니다 |
| `cpu_ms` | 그 판에 쓴 CPU 시간(엔진 프로세스 셋과 실행기). 윈도우에서는 자식 프로세스의 CPU 시간을 알 수 없어 비워 둡니다. 재현 대상이 아닙니다 |

명세의 "이 여섯 가지가 같으면 기보가 같다"에 해당하는 열은 `engine_build`(+`engine_binary`), `white_hash`·`black_hash`, `opening_fen`, 예산(`base_budget`, `budgets_json`), `seed`, `adjudication_json`입니다.

종료 사유:

| 값 | 뜻 |
| --- | --- |
| `checkmate` | 체크메이트 |
| `stalemate`, `draw_insufficient`, `draw_50move`, `draw_repetition` | 규칙에 따른 무승부(스테일메이트, 기물 부족, 50수, 3회 반복) |
| `adjudication_resign` | 기권 판정 |
| `adjudication_draw` | 무승부 판정 |
| `move_cap` | 500수 상한(오프닝 수순을 포함해 체스 시작 배치에서 센 수) |
| `illegal_move` | 불법수를 둔 쪽의 패배 |
| `budget` | 보고한 노드가 남은 예산을 넘은 쪽의 패배 |
| `no_response`, `crash`, `protocol` | 응답 없음, 크래시, 알 수 없는 응답이 다시 둔 판에서도 난 쪽의 패배 |

## moves

기본 키는 (`game_id`, `ply`)입니다.

| 열 | 뜻 |
| --- | --- |
| `side` | 둔 쪽(`w`, `b`) |
| `move`, `san` | 수(UCI 표기와 기보 표기) |
| `fen` | 둔 뒤의 포지션 |
| `white_cp`, `black_cp` | 그 시점에 두 선수가 각각 마지막으로 낸 자기 평가(백 기준). 아직 한 번도 두지 않은 쪽은 비어 있습니다 |
| `score_cp`, `score_mate` | 둔 선수의 평가와 메이트 수(백 기준) |
| `depth`, `nodes`, `pv` | 엔진이 보고한 깊이, 사용 노드, 수순 |
| `remaining` | 이 수를 둔 뒤 둔 쪽의 남은 예산(사용 노드를 빼고 추가분을 더한 값) |
| `book`, `realnodes` | 오프닝 지식으로 둔 수면 `book`이 1이고 `nodes`는 0입니다. `realnodes`는 그때 실제로 쓴 노드입니다 |
| `ref_cp`, `ref_mate`, `ref_depth`, `ref_nodes` | 둔 뒤 포지션의 심판 평가. 심판을 부르지 않은 수는 비어 있습니다 |
| `ref_best`, `ref_pv` | 심판이 본 다음 수와 수순 |
| `loss_cp` | 정확도 손실: 직전 포지션의 심판 값에서 둔 뒤의 값을 뺀 것(0 아래는 0, 평가값은 ±10폰으로 자름). 앞뒤 심판 값이 모두 있을 때만 들어갑니다 |
| `extras` | 엔진이 `info string key=value`로 내보낸 값들(JSON). 키 목록은 아래 표 |

### `extras`의 키

실행기(`league/cec/uci.py`의 `parse_info_string`)는 한 수의 모든 `info string` 줄에서 `키=값` 토큰을 모아 사전 하나로 합쳐 그대로 저장합니다. 값은 모두 문자열입니다. 엔진은 키가 줄마다 겹치지 않게 냅니다(`docs/m3-families.md` 3.9절). 마일스톤 3에서 키가 늘었지만 저장 형식은 그대로이므로 스키마 버전은 2입니다.

| 키 | 가문 | 언제 | 뜻 |
| --- | --- | --- | --- |
| `family` | 모두 | 항상 | 실제로 둔 가문 |
| `tilt` | 모두 | 흔들린 수 | `score`, `budget`, `score+budget` |
| `stop` | 모두 | 합법수가 있는 포지션 | 탐색을 멈춘 까닭 |
| `style`, `window`, `candidates`, `depth`, `best`, `bestcp`, `reason` | 모두 | 심판이 아닌 탐색 | 근소한 후보 가운데 성향으로 고르기의 기록 |
| `hsel`, `hroot` | `human` | 오프닝 지식 수와 심판이 아닐 때 | 평균 후보 수(×10), 루트 후보 수/합법수 |
| `hcheck`, `hchecknodes`, `hfrom`, `hcheckdepth` | `human` | 팩 1단계 이상 | 검산 결과(`ok`, `demoted`), 쓴 노드, 바꾸기 전 수, 깊이 |
| `evalnodes` | `knowledge` | 오프닝 지식 수와 심판이 아닐 때 | 평가 정렬에 쓴 노드 |
| `playouts`, `treenodes`, `walknodes`, `treebytes`, `treefull` | `mcts` | 오프닝 지식 수와 심판이 아닐 때 | 플레이아웃 수와 트리의 크기 |
| `verifynodes`, `rootverify` | `mcts` | 팩 1단계 이상 | 알파베타 검증에 쓴 노드 |
| `plan`, `plantarget`, `planage`, `planchange`, `planfit` | `planner` | 심판이 아닌 모든 수(오프닝 지식 수 포함) | 지금 계획과 목표, 고른 뒤 지난 자기 수, 직전 수와 계획이 다르면 1, 둔 수가 계획에 맞으면 1 |
| `plancheck`, `oppplan` | `planner` | 팩 1단계 이상, 오프닝 지식 수와 심판이 아닐 때 | 계획 검사 결과(`skipped`: 검사하지 않음, `kept`: 검사하고 그대로 둠, `overruled`: 검사가 수를 바꿈), 읽은 상대 계획 |
| `book`, `realnodes` | 모두 | 오프닝 지식 수 | `book=1`과 실제로 쓴 노드(`moves.book`, `moves.realnodes`에도 들어갑니다) |
| `qnodes`, `stylenodes` | 모두 | 오프닝 지식 수가 아닐 때 | 정지 탐색 노드, 후보 탐색 노드 |

- 계획 이름은 `kingside_attack`, `queenside_advance`, `central_break`, `weak_pawn`, `open_file`, `trade_down`, `outpost`, `consolidate`, `none`이고 화면 이름은 `league/cec/families.py`의 `PLAN_KO`에 있습니다. 목표는 `sq:<칸>`, `file:<a~h>`, `wing:k`, `wing:q`, `-` 가운데 하나입니다.
- 계획 줄을 읽는 함수는 `families.plan_info(extras)`(정수로 바꿈)이고, 계획 유지 길이와 계획에 맞는 수의 비율은 `families.plan_statistics`가 셉니다(`tools/m3_plans.py`, `tools/m3_distinct.py`).

## events

| 열 | 뜻 |
| --- | --- |
| `game_id`, `ply` | 판과 해당 수. 역전은 평가가 반대쪽으로 넘어간 수입니다 |
| `kind` | `blunder`, `sacrifice`, `reversal` |
| `side` | 그 수를 둔 쪽(역전은 뒤집은 쪽) |
| `confirmed` | 재확인을 통과했으면 1. 0이면 심판 예산의 8배로 다시 탐색했을 때 조건이 깨진 후보입니다(나중에 "묘수" 이벤트의 재료) |
| `data_json` | 근거 값. 블런더: 앞뒤 심판 값, 손실, 재확인 값. 희생: 줄어든 기물 합, 앞뒤 조용한 지점, 재확인 값. 역전: 뒤집힌 우세의 크기와 확정된 수 |

- 이벤트는 매 수 심판(`every_move`)으로 둔 판에서만 생깁니다.
- 희생은 잡기가 2수 연속 없는 지점끼리 기물 합을 견줍니다. 체크메이트로 끝난 포지션은 바로 그런 지점으로 칩니다(더 잡을 수가 없으므로). 그래서 기물을 내주고 곧바로 메이트를 낸 희생도 기록됩니다.

## errors

판이 끝까지 기록된 경우의 엔진 오류입니다.

| 열 | 뜻 |
| --- | --- |
| `game_id` | 판 |
| `attempt` | 몇 번째 시도에서 났는지 |
| `ply`, `side` | 몇 번째 수에서 누가 |
| `kind` | `illegal_move`, `budget`, `no_response`, `crash`, `protocol`, `internal_error` |
| `detail` | 엔진이 보낸 마지막 줄, 종료 코드 등 |

- 안정성 검증의 "불법수, 크래시, 응답 없음, 예산 부족패 0건"은 이 표가 비어 있는지로 확인합니다. 한 번 다시 두어 정상으로 끝난 판도 첫 시도의 오류가 여기에 남습니다.
- `internal_error`는 엔진이 `info string internal error ...` 줄을 내고도 합법수를 답한 경우입니다. 판은 계속 두지만 엔진 버그이므로 오류로 셉니다.

## failures

판을 끝내지 못한 작업입니다. 이 작업들은 `games`에 없으므로 다음 실행 때 다시 시도합니다.

| 열 | 뜻 |
| --- | --- |
| `run_id`, `job_id` | 실행과 작업 |
| `kind` | `aborted`(심판이 두 번 실패), `config`(프로필·작업·엔진 설정 문제), `build_changed`(실행 도중 엔진 실행 파일이 바뀜), `exception`(실행기 자체의 오류) |
| `detail` | 내용 |
| `created_at` | 시각 |

## 자주 쓰는 조회

```sql
-- 한 실행의 결과 집계 (측정 도구의 실행 이름은 'band-<설정 요약값>' 꼴입니다)
SELECT result, termination, COUNT(*) FROM games
WHERE run_id IN (SELECT id FROM runs WHERE name LIKE 'band-%')
GROUP BY result, termination;

-- 선수별 평균 정확도 손실
SELECT CASE WHEN m.side = 'w' THEN g.white_name ELSE g.black_name END AS player,
       AVG(m.loss_cp)
FROM moves m JOIN games g ON g.id = m.game_id
WHERE m.loss_cp IS NOT NULL GROUP BY player;

-- 판당 확정 이벤트 수
SELECT kind, COUNT(*) * 1.0 / (SELECT COUNT(*) FROM games) FROM events
WHERE confirmed = 1 GROUP BY kind;
```

## PGN으로 내보내기

저장된 판은 `league/`에서 다음 명령으로 PGN이 됩니다. 수마다 선수 평가, 깊이, 사용 노드, 심판 평가가 주석으로 붙습니다(`--no-comments`로 뺄 수 있습니다).

```
python -m cec pgn --db ../data/m2/band.sqlite [--run 실행이름] [--job 작업이름] [--out games.pgn]
```
