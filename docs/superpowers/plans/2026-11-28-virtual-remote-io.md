# 仮想Remote IO（NX-EIC202エミュレータ）実装計画

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Soft PLCから実機NX-EIC202と区別できないClass1 Adapterを作り、IOをModbus TCPでOIPに公開する。IOリスト（YAML）から設定を生成し、`docker compose up`で起動できるようにする。

**Architecture:** 2つのプロセスを共有メモリでつなぐ。
- `vrio-adapter`：C。OpENerのPOSIXポートのsample_applicationを自前のアプリに差し替えたもの
- `vrio-service`：Python。asyncioでModbusサーバとパネルを動かす
- 2つは`/dev/shm/vrio-<device>`の固定レイアウト（seqlock）を介して通信する
- 生成ツールが`io_list/*.yaml`から`generated/`を作る

**Tech Stack:**
- C11、CMake 3.20以上、OpENer（コミット`fb90c9918081c184b1876ce0c893168cf8b5653c`に固定するsubmodule）
- Python 3.12、pymodbus（`~=3.16.2`）、aiohttp 3.x、PyYAML、pytest、pytest-asyncio
- Docker / Docker Compose v2

**Spec:** `docs/superpowers/specs/2026-11-28-virtual-remote-io-design.md`

## Global Constraints

- Identityの既定値：Vendor ID 47、Device Type 12、Product Code 1660、Revision 1.3、Product Name "NX-EIC202"
- Assembly
  - 入力（T→O）：100、10バイト、Modeless（ヘッダなし）
  - 出力（O→T）：148、8バイト、32bit Run/Idleヘッダ付き
  - Config：199
  - ハートビート：Input Only 197、Listen Only 198
- EDSのAssem150は使わない
- IO接続の上限は8：Exclusive Owner 1、Input Only 4、Listen Only 3
- RPIの範囲は4ms〜10s
- ポート：EtherNet/IP TCP 44818とUDP 2222、Modbus TCP 502、パネルHTTP 8080
- 既定のIPは192.168.250.1
- Modbus割付：PLC出力はDiscrete Input、PLC入力はCoil。アドレスは`byte*8+bit`。Unit IDは問わない
- Idle時、タイムアウト時、接続クローズ時は、PLC出力を全ビット0にする
- C側がPython側を待つ経路を作らない（共有メモリはロックフリーのseqlock）
- 生成物の先頭に「自動生成・編集禁止」を入れる。手で編集しない
- 新しいデバイスはIOリストの追加だけで増やせる。Adapterのイメージは1つで全台に対応する
- パネルは外部CDNに依存しない

## Review Focus

1. **Soft PLCが任意長のConfigデータを載せたForward Open**（0、4、400バイト）：すべて受け付けられ、データは捨てられること → Task 8の`test_forward_open_accepts_any_config_length`
2. **Exclusive Owner接続中に2本目のExclusive Owner**：2本目は拒否され、1本目は切れないこと → Task 8の`test_second_exclusive_owner_rejected`
3. **Class1接続中にvrio-serviceが停止・再起動**：接続はタイムアウトせず、入力は最後の値を保つこと → Task 8の`test_service_restart_keeps_connection`
4. **範囲外アドレスへのModbusアクセス**（Coil 80以上、DI 64以上）：例外コード2（Illegal Data Address）が返り、プロセスは落ちないこと → Task 6の`test_out_of_range_coil_write_is_illegal_address`
5. **ヘッダだけ（データ長0）のIdleパケット**：出力がクリアされること → Task 8の`test_idle_header_only_clears_outputs`

---

## ファイル構成

```
.gitmodules
pyproject.toml                 Pythonパッケージ定義（vrio_gen, vrio_service, vrio_scanner）、pytest設定
io_list/sample.yaml            仮のIOリスト
generated/                     生成物（コミットする）
  docker-compose.yml
  <device>/adapter.conf        C側が読むkey=value形式（※設計書のadapter.jsonを変更。C側にJSONパーサを入れないため）
  <device>/modbus_map.csv
  <device>/modbus_map.md
tools/vrio_gen/
  model.py                     IOリストの読み込みと検証
  emit.py                      各生成物の文字列を作る
  __main__.py                  CLI（python -m vrio_gen [--check]）
service/vrio_service/
  shm.py                       共有メモリのレイアウトとseqlock読み書き
  iostate.py                   入力値の決定（固定値 → 手動優先 → Modbus）、出力値の保持
  modbus.py                    pymodbusサーバとデータブロック
  panel.py                     aiohttpのAPIと静的ファイル配信
  static/index.html, app.js, style.css
  __main__.py                  起動（python -m vrio_service --conf ... --shm ...）
tools/vrio_scanner/
  cip.py                       Register Session、Forward Open/Close、CPFのエンコードとデコード
  io.py                        Class1のUDP送受信
  scanner.py                   テスト用のScannerクラス
adapter/
  third_party/OpENer           submodule
  app/                         sample_applicationに上書きコピーするファイル
    CMakeLists.txt             SAMPLE_APPライブラリ定義（元のものを置き換える）
    opener_user_conf.h         接続数などの設定
    vrio_app.c                 OpENerのコールバック
    vrio_conf.c/.h             adapter.confのパーサ
    vrio_shm.c/.h              共有メモリ（C側）
  patches/0001-accept-any-config-data-length.patch
  tests/test_conf_shm.c        C単体テスト（CTest）
  CMakeLists.txt               単体テストのビルド
  build.sh                     submoduleの準備、パッチ適用、appの上書き、OpENerのビルド
  Dockerfile
service/Dockerfile
tests/
  gen/  service/  scanner/     Python単体テスト
  integration/                 Docker上の結合テスト
    docker-compose.test.yml
    conftest.py, test_class1.py
docs/
  shm-layout.md                共有メモリのレイアウト仕様（CとPythonの契約）
  switching.md                 実機 ⇄ シミュレーションの切替手順書
README.md
```

## 共有メモリのレイアウト（CとPythonの契約。Task 3とTask 4の両方がこれに従う）

ファイルは`/dev/shm/vrio-<device>`、256バイト固定、リトルエンディアン。

| offset | 型 | 名前 | 書き手 |
|---|---|---|---|
| 0 | u32 | magic = 0x4F495256（"VRIO"） | adapter |
| 4 | u16 | layout_version = 1 | adapter |
| 6 | u16 | in_size（=10） | adapter |
| 8 | u16 | out_size（=8） | adapter |
| 12 | u32 | out_seq | adapter |
| 16 | u8[64] | out（実効出力） | adapter |
| 80 | u32 | in_seq | service |
| 84 | u8[64] | in | service |
| 148 | u32 | status_seq | adapter |
| 152 | u8 | conn_state（0=未接続、1=Run、2=Idle、3=タイムアウト） | adapter |
| 154 | u16 | io_conn_count | adapter |
| 156 | u32 | forward_open_count | adapter |
| 160 | u32 | timeout_count | adapter |
| 164 | u64 | last_rx_ms（CLOCK_MONOTONIC、ミリ秒） | adapter |
| 172 | u32 | adapter_heartbeat（メインループごとに+1） | adapter |
| 176 | u32 | service_heartbeat（100msごとに+1） | service |

**seqlockの手順**
- 書き手：`seq++`（奇数になる）→ 書き込みバリア → データを書く → 書き込みバリア → `seq++`（偶数に戻る）
- 読み手：seqを読む（奇数なら読み直す）→ データをコピー → seqを再読込し、一致しなければ読み直す
- C側の読み直しは最大16回まで。それでも読めなければ、前回の値を使う

**起動時の扱い**
- adapterはファイルを開き（なければ作成し）、ヘッダ、out、statusを初期化する。inは消さない
- serviceは、magicとlayout_versionが一致するまで100ms間隔で待つ

---

### Task 1: リポジトリの土台、IOリストのモデルと検証

**Files:**
- Create: `pyproject.toml`、`tools/vrio_gen/__init__.py`、`tools/vrio_gen/model.py`、`io_list/sample.yaml`、`.gitignore`
- Test: `tests/gen/test_model.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Signal: name: str; byte: int; bit: int; desc: str = ""; fixed: int | None = None`
  - `@dataclass(frozen=True) class Device: name: str; ip: str; vendor_id: int; device_type: int; product_code: int; rev_major: int; rev_minor: int; serial: int; product_name: str; in_instance: int; in_size: int; out_instance: int; out_size: int; config_instance: int; input_only_hb: int; listen_only_hb: int; inputs: tuple[Signal, ...]; outputs: tuple[Signal, ...]`
  - `def load_device(path: pathlib.Path) -> Device`
  - `class IoListError(ValueError)`：メッセージにファイル名と信号名を含める

- [x] **Step 1: 失敗するテストを書く**
  - `test_defaults_are_nx_eic202`：`device:`にname/ipしかないYAMLを読み、vendor_id=47、device_type=12、product_code=1660、(rev_major, rev_minor)=(1,3)、in_instance=100、in_size=10、out_instance=148、out_size=8、config_instance=199、input_only_hb=197、listen_only_hb=198、product_name="NX-EIC202"になる
  - `test_duplicate_name_rejected`、`test_duplicate_bit_rejected`
  - `test_byte_out_of_range_rejected`：inputsのbyte=10 → IoListError
  - `test_bit_out_of_range_rejected`：bit=8 → IoListError
  - `test_invalid_name_rejected`：名前は`^[A-Za-z_][A-Za-z0-9_]*$`に合わないとIoListError
  - `test_fixed_only_on_inputs`：outputsに`fixed`があるとIoListError。fixedに使えるのは0か1だけ
  - `test_sample_yaml_loads`：`io_list/sample.yaml`が読める

- [x] **Step 2:** `pytest tests/gen -v`を実行し、ImportErrorで失敗することを確認する
- [x] **Step 3:** `model.py`を実装する
  - PyYAMLの`safe_load`を使う。`revision: "1.3"`は文字列で受け取り、majorとminorに分ける
  - `pyproject.toml`の設定
    - `tools`と`service`をパッケージの探索パスにする
    - pytestの`testpaths=["tests"]`、`asyncio_mode="auto"`
    - 依存：`pyyaml`、`pymodbus~=3.16.2`、`aiohttp>=3.9,<4`
    - 開発用依存：`pytest`、`pytest-asyncio`
  - `sample.yaml`の内容：device名`eic202-line1`、IP 192.168.250.1。入力は在荷センサなど6点程度（うち1点は`fixed: 1`）、出力はコンベアなど4点程度
- [x] **Step 4:** `pip install -e .[dev] && pytest tests/gen -v`を実行し、すべてPASSすることを確認する
- [x] **Step 5:** コミット `feat(gen): IO list model and validation`

### Task 2: 生成ツール

**Files:**
- Create: `tools/vrio_gen/emit.py`、`tools/vrio_gen/__main__.py`、`generated/**`
- Test: `tests/gen/test_emit.py`

**Interfaces:**
- Consumes: Task 1の`Device`と`load_device`
- Produces:
  - `def emit_adapter_conf(d: Device) -> str`：`key=value`形式の行を出す。キーは`vendor_id, device_type, product_code, rev_major, rev_minor, serial, product_name, in_instance, in_size, out_instance, out_size, config_instance, input_only_hb, listen_only_hb, shm_name`。`shm_name`は`/vrio-<name>`。`#`で始まる行はコメント
  - `def emit_modbus_csv(d: Device) -> str`：列は`name,direction,area,address,byte,bit,desc,fixed`。directionは`input`か`output`、areaは`coil`か`discrete_input`
  - `def emit_modbus_md(d: Device) -> str`
  - `def emit_compose(devices: list[Device]) -> str`
  - `def generate(io_dir: Path, out_dir: Path) -> dict[Path, str]`：生成物のパスと内容
  - CLI：`python -m vrio_gen [--io-dir io_list] [--out-dir generated] [--check]`。`--check`は差分があればファイル名を出して終了コード1で終わる

- [x] **Step 1: 失敗するテストを書く**
  - `test_conf_contains_identity`：`vendor_id=47`、`out_instance=148`、`shm_name=/vrio-eic202-line1`の行がある
  - `test_csv_addresses`：入力byte 1 bit 2 → `coil`、`address=10`。出力byte 0 bit 7 → `discrete_input`、`address=7`
  - `test_header_marks_generated`：全生成物の1行目に「自動生成・編集禁止」を含む（YAMLとconfは`#`、CSVは`#`で始まるコメント行、mdは`<!-- -->`）
  - `test_compose_per_device`：デバイス2台 → `<name>-adapter`と`<name>-service`のサービスが2組ある
    - serviceは`network_mode: service:<name>-adapter`
    - 2つのサービスは`ipc: shareable` / `ipc: service:<name>-adapter`でIPC名前空間を共有する
    - adapterの`networks.vrio_net.ipv4_address`がデバイスのIP
    - ネットワーク`vrio_net`はcomposeで作らず、外部のもの（`external: true`、名前は`${VRIO_NETWORK:-vrio_net}`）を使う。macvlanは`scripts/create-network.sh`で1回だけ作る（Task 9）
  - `test_check_detects_stale`：tmpに生成 → 1ファイルを改変 → `--check`が終了コード1
- [x] **Step 2:** テストを実行し、失敗することを確認する
- [x] **Step 3:** `emit.py`と`__main__.py`を実装する
  - adapterのcommandは`["/opt/vrio/OpENer", "eth0"]`、環境変数は`VRIO_CONF=/etc/vrio/adapter.conf`
  - `generated/<device>/adapter.conf`を読み取り専用でマウントする
  - serviceのcommandは`python -m vrio_service --conf /etc/vrio/adapter.conf --csv /etc/vrio/modbus_map.csv`
- [x] **Step 4:** `pytest tests/gen -v`がPASSし、`python -m vrio_gen && python -m vrio_gen --check`が終了コード0で終わることを確認する
- [x] **Step 5:** `generated/`も含めてコミット `feat(gen): emit adapter conf, modbus map and compose`

### Task 3: 共有メモリ（Python側）とレイアウト仕様書

**Files:**
- Create: `docs/shm-layout.md`（上の表と手順をそのまま転記）、`service/vrio_service/__init__.py`、`service/vrio_service/shm.py`
- Test: `tests/service/test_shm.py`

**Interfaces:**
- Produces:
  - `class SharedIo`
    - `@classmethod open(cls, path: str, timeout_s: float = 10.0) -> SharedIo`：magic待ちを行い、時間切れなら`TimeoutError`
    - `read_out() -> bytes`：out_sizeバイト
    - `read_in() -> bytes`
    - `write_in(data: bytes) -> None`：長さはin_sizeと一致しなければならない
    - `read_status() -> Status`
    - `bump_service_heartbeat() -> None`
    - `close() -> None`
  - `@dataclass class Status: conn_state: int; io_conn_count: int; forward_open_count: int; timeout_count: int; last_rx_ms: int; adapter_heartbeat: int`
  - テスト用：`def create_for_test(path: str, in_size: int = 10, out_size: int = 8) -> SharedIoWriter`
    - adapterの役をするPython実装。`write_out(bytes)`と`write_status(**fields)`を持つ
    - Task 6と7のテストでも使う
  - 定数`CONN_NONE=0, CONN_RUN=1, CONN_IDLE=2, CONN_TIMEOUT=3`

- [x] **Step 1: 失敗するテストを書く**
  - `test_roundtrip_out_in_status`
  - `test_open_waits_for_magic`：magicが0のファイルを開くと、timeout_s=0.3でTimeoutErrorになる
  - `test_write_in_wrong_length_raises`
  - `test_reader_retries_while_seq_odd`：out_seqを奇数にしてread_outを別スレッドで開始し、偶数に戻すと値が返る
  - `test_layout_offsets`：`struct`でoffset 80にin_seq、84にinがあることを直接確認する（契約の固定）
- [x] **Step 2:** 失敗を確認する
- [x] **Step 3:** `mmap`と`struct`で`shm.py`を実装する（パスは`/dev/shm`配下）
- [x] **Step 4:** `pytest tests/service/test_shm.py -v`がPASSすることを確認する
- [x] **Step 5:** コミット `feat(service): shared memory layout v1`

### Task 4: AdapterのC部品（conf読み込み、共有メモリ）

**Files:**
- Create: `adapter/app/vrio_conf.h/.c`、`adapter/app/vrio_shm.h/.c`、`adapter/tests/test_conf_shm.c`、`adapter/CMakeLists.txt`
- Test: CTestの`vrio_unit`

**Interfaces:**
- Produces（C）:
  - `typedef struct { uint16_t vendor_id, device_type, product_code; uint8_t rev_major, rev_minor; uint32_t serial; char product_name[33]; uint16_t in_instance, in_size, out_instance, out_size, config_instance, input_only_hb, listen_only_hb; char shm_name[64]; } VrioConf;`
  - `int vrio_conf_load(const char *path, VrioConf *out)`：成功で0。キーがない場合はNX-EIC202の既定値を使う。未知のキーは警告だけ出す。数値の書式が不正なら-1
  - `typedef struct VrioShm VrioShm;`
  - `VrioShm *vrio_shm_open(const char *name, uint16_t in_size, uint16_t out_size)`：レイアウト通りに初期化する。inは保持する
  - `void vrio_shm_write_out(VrioShm *, const uint8_t *data, size_t len)`
  - `void vrio_shm_clear_out(VrioShm *)`
  - `int vrio_shm_read_in(VrioShm *, uint8_t *dst, size_t len)`：一貫した値を読めたら0。16回失敗したら-1（呼び出し側は前回の値を使う）
  - `void vrio_shm_set_status(VrioShm *, uint8_t conn_state, uint16_t io_conn_count)`
  - `void vrio_shm_inc_forward_open(VrioShm *)`、`void vrio_shm_inc_timeout(VrioShm *)`、`void vrio_shm_touch_rx(VrioShm *)`、`void vrio_shm_heartbeat(VrioShm *)`
  - バリアは`__atomic_thread_fence(__ATOMIC_RELEASE/ACQUIRE)`を使う

- [x] **Step 1: 失敗するテストを書く**（依存ゼロの最小アサートマクロで書く）
  - `conf_defaults`：空ファイル → vendor_id 47、out_instance 148
  - `conf_parses_generated`：`generated/eic202-line1/adapter.conf`を読める（パスはCMakeから`-D`で渡す）
  - `conf_rejects_bad_number`
  - `shm_layout_offsets`：書き込んだoutがoffset 16、magicがoffset 0にある
  - `shm_preserves_in_on_reopen`
  - `shm_clear_out`
- [x] **Step 2:** `cmake -S adapter -B build/adapter-unit && cmake --build build/adapter-unit && ctest --test-dir build/adapter-unit`を実行し、失敗することを確認する
- [x] **Step 3:** 実装する
- [x] **Step 4:** 同じコマンドでPASSすることを確認する
- [x] **Step 5:** コミット `feat(adapter): conf parser and shared memory writer`

### Task 5: OpENerへの組み込みとAdapterのイメージ

**Files:**
- Create: `.gitmodules`（`adapter/third_party/OpENer`、コミット`fb90c99`に固定）、`adapter/app/vrio_app.c`、`adapter/app/opener_user_conf.h`、`adapter/app/CMakeLists.txt`、`adapter/patches/0001-accept-any-config-data-length.patch`、`adapter/build.sh`、`adapter/Dockerfile`
- Test: Task 8の結合テストで確認する。このタスクではビルドの成功と起動ログで確認する

**Interfaces:**
- Consumes: Task 4のC API。環境変数`VRIO_CONF`
- Produces:
  - 実行ファイル`/opt/vrio/OpENer <ifname>`
  - イメージ名`vrio-adapter:latest`

- [x] **Step 1: パッチを作る**
  - 対象は`source/src/cip/cipioconnection.c`のConfigデータ処理部分（`NotifyAssemblyConnectedDataReceived(config_instance, ...)`の呼び出し）
  - 変更内容：config_instanceへのデータは長さを問わず`AfterAssemblyDataReceived`相当の成功扱いにし、データは捨てる
  - Ownership Conflictの判定（既存接続との比較）は変えない
- [x] **Step 2:** `vrio_app.c`を実装する（sample_applicationのコールバックと同じシグネチャ）
  - `ApplicationInitialization`
    1. `vrio_conf_load(getenv("VRIO_CONF"))`を呼ぶ。失敗したら`kEipStatusError`
    2. Identityの各setterを呼ぶ：`SetDeviceVendorId`、`SetDeviceType`、`SetDeviceProductCode`、`SetDeviceRevision`、`SetDeviceSerialNumber`、`SetDeviceProductName`
    3. 入力、出力、ConfigのAssemblyを作る。Configのサイズは0（パッチで任意長を受け付ける）。ハートビートの2つのAssemblyは`NULL, 0`で作る
    4. `ConfigureExclusiveOwnerConnectionPoint(0, out, in, cfg)`、`ConfigureInputOnlyConnectionPoint(0, 197, in, cfg)`、`ConfigureListenOnlyConnectionPoint(0, 198, in, cfg)`を呼ぶ
    5. `vrio_shm_open`を呼ぶ
    6. NvData関連のコールバックは、sample_applicationと同じものを残す
  - `AfterAssemblyDataReceived`：出力Assemblyのとき、`g_run_idle_state & 1`ならoutに書く。そうでなければclear_outする。どちらの場合も`touch_rx`する
  - `RunIdleChanged`：run bitが0なら、clear_outしてstatusをIdleにする。1ならstatusをRunにする
  - `CheckIoConnectionEvent`
    - Opened：forward_open_countを+1し、接続数を+1する
    - TimedOut：timeoutを+1、接続数を-1し、Exclusive Ownerならclear_outしてstatusをタイムアウトにする
    - Closed：接続数を-1し、Exclusive Ownerならclear_outしてstatusを未接続にする
  - `BeforeAssemblyDataSend`：入力Assemblyのとき、`vrio_shm_read_in`でAssemblyのバッファを更新して`true`を返す
  - `HandleApplication`：`vrio_shm_heartbeat`を呼ぶ
- [x] **Step 3:** `opener_user_conf.h`を作る
  - sample版をコピーし、接続数をExclusive Owner 1、Input Only 1（パスあたり4）、Listen Only 1（パスあたり3）にする
- [x] **Step 4:** `build.sh`と`Dockerfile`を作る
  - `build.sh`の手順
    1. submoduleを初期化する
    2. パッチを当てる（当て済みでもエラーにしない）
    3. `adapter/app/*`を`source/src/ports/POSIX/sample_application/`に上書きコピーする
    4. `cmake -DOpENer_PLATFORM=POSIX -DCMAKE_BUILD_TYPE=Release -DOPENER_CONSUMED_DATA_HAS_RUN_IDLE_HEADER=ON -DOPENER_PRODUCED_DATA_HAS_RUN_IDLE_HEADER=OFF`でビルドする
  - `Dockerfile`：マルチステージにする。ビルドは`buildpack-deps:bookworm`（aptを使わず、cmakeはPyPIから入れる）、実行は`debian:bookworm-slim`
- [x] **Step 5:** 動作を確認する
  - `docker build -f adapter/Dockerfile -t vrio-adapter .`が成功すること
  - `docker run --rm -e VRIO_CONF=/c/adapter.conf -v $PWD/generated/eic202-line1:/c:ro vrio-adapter /opt/vrio/OpENer eth0`が起動し、5秒以内に落ちないこと（`timeout 5`で終了コード124になる）
- [x] **Step 6:** コミット `feat(adapter): OpENer application emulating NX-EIC202`

### Task 6: Pythonサービス（入力値の決定とModbusサーバ）

**Files:**
- Create: `service/vrio_service/iostate.py`、`service/vrio_service/modbus.py`、`service/vrio_service/watchdog.py`、`service/vrio_service/__main__.py`、`service/Dockerfile`
- Test: `tests/service/test_iostate.py`、`tests/service/test_modbus.py`、`tests/service/test_watchdog.py`

**Interfaces:**
- Consumes:
  - Task 3の`SharedIo`と`create_for_test`
  - Task 2のCSV（列`name,direction,area,address,byte,bit,desc,fixed`）
- Produces:
  - `class IoState`
    - `__init__(self, shm: SharedIo, signals_csv: Path)`
    - `set_modbus_input(addr: int, value: bool) -> None`
    - `set_override(addr: int, enabled: bool, value: bool = False) -> None`
    - `input_bits() -> list[bool]`：in_size×8個
    - `output_bits() -> list[bool]`：out_size×8個
    - `overrides() -> dict[int, bool]`
    - `poll_outputs() -> bool`：前回から変化があればTrue
  - 入力値は`_compose_inputs()`の1か所で決める。順序は「fixed → override → Modbus値」。決めた値は`write_in`で書く
  - `async def run_modbus(state: IoState, host: str = "0.0.0.0", port: int = 502) -> None`
  - `async def main(argv) -> None`：Modbusサーバ、パネル（Task 7）、5ms周期の`poll_outputs`、100ms周期の`bump_service_heartbeat`、見張り（`Watchdog`）を同時に動かす
  - `class Watchdog`（`watchdog.py`）：adapterのハートビートが1秒止まるとPLC出力を全0にし、3秒止まると`AdapterLost`でserviceを終了する。再起動ポリシーで、新しいadapterに付け直す。最初の変化を見るまでは数えない

- [x] **Step 1: 失敗するテストを書く**
  - `test_fixed_bit_ignores_modbus`：fixed=1の入力にModbusで0を書いても、`read_in`ではONのまま
  - `test_override_wins_over_modbus`
  - `test_override_release_restores_modbus_value`
  - `test_modbus_coil_write_reaches_shm`：pymodbusの`AsyncModbusTcpClient`でcoil 10にTrueを書く → 100ms以内に`read_in()[1] & 0x04`が立つ
  - `test_discrete_inputs_mirror_out`：`writer.write_out(b"\x81"+b"\0"*7)` → 50ms以内にDI 0とDI 7がTrueになる
  - `test_out_of_range_coil_write_is_illegal_address`：coil 80への書き込みは例外コード2になり、そのあとも通常の読み書きができる
  - `test_discrete_inputs_are_read_only`：DIへの書き込み手段（ファンクション）がないことは前提とする。代わりに、write_coilでDIの値が変わらないことを確認する
  - `test_not_armed_before_first_heartbeat_change`、`test_stale_outputs_off_then_exit`、`test_service_exits_nonzero_when_adapter_heartbeat_stops`（見張り）
  - テストのModbusは`port=0`か空きポートで起動する
- [x] **Step 2:** 失敗を確認する
- [x] **Step 3:** 実装する
  - pymodbusのデータブロックを継承し、coilの`setValues`で`IoState.set_modbus_input`を呼ぶ
  - DIの`getValues`は`output_bits`を返す
  - サイズはcoil 80、DI 64（in_sizeとout_sizeから計算する）
  - 範囲外アクセスはpymodbus標準の例外応答にする
  - pymodbusの版によるAPI名の違い（`ModbusDeviceContext`と`ModbusSlaveContext`など）は、固定した版に合わせる
- [x] **Step 4:** `pytest tests/service -v`がPASSすることを確認する
- [x] **Step 5:** `service/Dockerfile`を作る
  - `python:3.12-slim`をベースに`pip install .`する
  - `docker build -f service/Dockerfile -t vrio-service .`が成功することを確認する
- [x] **Step 6:** コミット `feat(service): IO state and Modbus TCP server`

### Task 7: 簡易パネル

**Files:**
- Create: `service/vrio_service/panel.py`、`service/vrio_service/static/index.html`、`app.js`、`style.css`
- Test: `tests/service/test_panel.py`

**Interfaces:**
- Consumes: Task 6の`IoState`、Task 3の`Status`
- Produces:
  - `def make_app(state: IoState, shm: SharedIo) -> aiohttp.web.Application`
  - `GET /api/state`が返すJSON
    - `{"status": {conn_state, io_conn_count, forward_open_count, timeout_count, rx_age_ms, adapter_alive}, "inputs": [...], "outputs": [...]}`
    - inputsとoutputsの各要素は`{address, byte, bit, name, desc, value, fixed, override}`
    - 未定義ビットは`name: null`
    - `adapter_alive`は、adapter_heartbeatが1秒以内に変化したかどうか
  - `POST /api/inputs/{address}`：本文`{"value": bool}`。Modbusで書いたのと同じ扱いにする
  - `POST /api/inputs/{address}/override`：本文`{"enabled": bool, "value": bool}`
  - `GET /`：index.htmlを返す

- [x] **Step 1: 失敗するテストを書く**（aiohttpの`aiohttp_client`フィクスチャを使う）
  - `test_state_lists_named_and_undefined_bits`：入力80要素、出力64要素。sampleの信号名が入っている
  - `test_post_input_sets_value`
  - `test_override_endpoint`：overrideを有効にして`value=true`にすると、Modbusで0を書いても`inputs[addr].value`はtrueのまま
  - `test_fixed_input_cannot_be_set`：fixedのビットへのPOSTは409
  - `test_bad_address_404`：address 80へのPOSTは404
  - `test_index_served_without_cdn`：index.htmlに`http://`も`https://`も含まれない
- [x] **Step 2:** 失敗を確認する
- [x] **Step 3:** 実装する
  - 画面構成
    - 上部：接続状態（未接続、Run、Idle、タイムアウト）、各カウンタ、adapterの生存表示
    - 左：入力の一覧。クリックで切り替え、手動優先のチェックボックスを付ける。fixedのビットはグレーにする
    - 右：出力の一覧（読み取りのみ）
  - 200msごとに`/api/state`をポーリングする
- [x] **Step 4:** `pytest tests/service/test_panel.py -v`がPASSすることを確認する
- [x] **Step 5:** コミット `feat(service): web panel`

### Task 8: テスト用スキャナとDocker上の結合テスト

**Files:**
- Create: `tools/vrio_scanner/cip.py`、`io.py`、`scanner.py`、`tests/scanner/test_cip.py`、`tests/integration/docker-compose.test.yml`、`tests/integration/conftest.py`、`tests/integration/test_class1.py`、`scripts/itest.sh`
- Test: 上記のファイル

**Interfaces:**
- Produces:
  - `class Scanner`
    - `__init__(self, host: str, *, vendor_id=47, device_type=12, product_code=1660, rev=(1,3), key_compat: bool = False)`
    - `forward_open(kind: Literal["owner","input_only","listen_only"] = "owner", rpi_ms: int = 10, timeout_mult: int = 4, config_data: bytes = b"", t2o_multicast: bool = False) -> Connection`：拒否されたら`ForwardOpenRejected(general_status, extended_status)`
    - `close() -> None`
  - `class Connection`
    - `set_output(data: bytes) -> None`：8バイト
    - `set_run(run: bool) -> None`
    - `set_header_only_idle(enabled: bool) -> None`：データ長0でIdleを送るモード
    - `pause_sending() -> None`、`resume_sending() -> None`
    - `latest_input() -> bytes`：10バイト
    - `wait_input(pred: Callable[[bytes], bool], timeout_s: float) -> bytes`
    - `forward_close() -> None`
  - 内部ではスレッドでRPIごとにO→Tを送る。Class1のsequence countとCIPのsequence countを付け、Run/Idleヘッダは32bitで送る
  - Forward Openのパラメータ
    - 接続パスは`[電子キー, Config 199, O→T 148(またはハートビート197/198), T→O 100]`
    - O→Tのサイズは8＋4（ハートビートのときは0＋4）、T→Oのサイズは10。Fixed長
    - Transport Class 1、Cyclic

- [x] **Step 1: スキャナの単体テストを書く**（`tests/scanner/test_cip.py`）
  - `test_register_session_bytes`：コマンド0x0065、長さ4、protocol version 1
  - `test_forward_open_path_contains_key_and_points`：生成したパスに`0x34 0x04`（電子キー）、`0x2C 0x94`（接続点148）、`0x2C 0x64`（100）、`0x24 0xC7`（Config 199）が含まれる
  - `test_forward_open_reply_parse`：固定のバイト列から、O→TとT→Oの接続IDを取り出せる
- [x] **Step 2:** 失敗を確認し、`cip.py`、`io.py`、`scanner.py`を実装してPASSさせる
- [x] **Step 3:** 結合テストの環境を作る
  - `docker-compose.test.yml`
    - bridgeネットワーク`testnet`（172.30.250.0/24）を作る
    - adapterは172.30.250.10に置く
    - serviceはadapterとnetwork_modeとipcを共有する
    - pytestはホストで動かす。専用のコンテナは置かない
  - Configは`generated/eic202-line1`をマウントして使う
  - `conftest.py`
    - 起動と後片付けは`scripts/itest.sh`が行う
    - つなぐ先は、環境変数`VRIO_HOST`、`VRIO_MODBUS_PORT`、`VRIO_PANEL_URL`で受け取る
- [x] **Step 4:** 結合テストを書く（`test_class1.py`）
  - `test_identity_matches`：ListIdentityの応答で、vendor 47、product code 1660、rev 1.3、名前"NX-EIC202"が返る
  - `test_wrong_key_rejected`：product_code=1661でForward Openすると拒否される
  - `test_output_bits_reach_modbus`：`set_output(b"\x01"+...)`で、200ms以内にModbusのDI 0がTrueになる
  - `test_modbus_coil_reaches_t2o`：coil 10にTrueを書くと、100ms以内に`latest_input()[1] & 0x04`が立つ（NFR-02）
  - `test_idle_clears_outputs`：出力をONにしてから`set_run(False)`すると、DIがすべてFalseになる
  - `test_idle_header_only_clears_outputs`（Review Focus 5）
  - `test_timeout_clears_and_reconnect`：`pause_sending()`すると、200ms以内にDIがすべてFalseになり、パネルAPIのstatusがタイムアウトになる。そのあと新しいForward Openが成功する
  - `test_forward_open_accepts_any_config_length`（Review Focus 1）：パラメータ化した0、4、400バイト
  - `test_second_exclusive_owner_rejected`（Review Focus 2）：2本目は`ForwardOpenRejected`になり、1本目のT→Oは続く
  - `test_input_only_and_listen_only`：Exclusive Owner接続中にListen Only、単独でInput Onlyが確立でき、どちらもT→Oを受け取れる
  - `test_service_restart_keeps_connection`（Review Focus 3）
    - ホスト側のpytestが`docker compose restart <service>`を実行する。このためマーカー`host_control`を付ける
    - 期待結果：再起動の間もT→Oが途切れず、timeout_countが増えない
  - `test_rpi10_60s_no_timeout`：60秒間通信を続け、timeout_countの増加が0
- [x] **Step 5:** `scripts/itest.sh`で起動、テスト、後片付けまでを1コマンドで実行し、すべてPASSすることを確認する
- [x] **Step 6:** コミット `test: scanner and Class1 integration tests`

### Task 9: 本番用composeと切替手順書

**Files:**
- Create: `docs/switching.md`、`README.md`、`.env.example`、`scripts/create-network.sh`
- Modify: `generated/docker-compose.yml`（生成し直す）

- [x] **Step 1:** `.env.example`を作る
  - `VRIO_NETWORK=vrio_net`
  - `VRIO_PARENT_IF=enp2s0`
  - `VRIO_SUBNET=192.168.250.0/24`
  - `VRIO_GATEWAY=192.168.250.254`（使っていないアドレス。指定しないと、Dockerが192.168.250.1をゲートウェイ用に取る）
  - `scripts/create-network.sh`は、この値でmacvlanを作る。すでにあれば何もしない
- [x] **Step 2:** `docs/switching.md`を書く
  - 前提：Linux PC（Docker）とWindows PC（OIP）が、Soft PLCと同じ192.168.250.0/24につながっていること
  - 実機 → シミュレーション
    1. 実機NX-EIC202をネットワークから外す（またはスイッチのポートを無効にする）
    2. Linux PCで`docker compose -f generated/docker-compose.yml --env-file .env up -d`を実行する
    3. Soft PLCの接続状態を確かめる
    4. OIPのModbus接続先を192.168.250.1:502にする
  - シミュレーション → 実機
    1. `docker compose down`を実行する
    2. 実機をネットワークに戻す
    3. ARPキャッシュが更新されるまで待つ（Soft PLCとOIPの目安の時間を書く）
  - 補足：Linux PC自身からパネルを見たい場合は、ホスト側にmacvlanのサブインタフェースを作る（`ip link add ... type macvlan mode bridge`の手順）
  - 注意：実機と同時に動かすとIPが重複する
- [x] **Step 3:** `README.md`を書く
  - 内容：構成図、IOリストの書き方、`python -m vrio_gen`、起動方法、パネルのURL（`http://192.168.250.1:8080`）、Modbusの割付表の場所、テストの実行方法
- [x] **Step 4:** 確認する
  - `python -m vrio_gen --check`が終了コード0になる
  - `docker compose -f generated/docker-compose.yml --env-file .env.example config`が成功する
- [x] **Step 5:** コミット `docs: switching guide and README`
