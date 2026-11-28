# 仮想Remote IO（NX-EIC202エミュレータ）設計書

- 日付: 2026-11-28
- 元要件: 「デジタルツイン 仮想Remote IO シミュレーション環境 要件定義書」（Claude Docs）
- 今回の範囲: 要件定義書 11章の開発ステップ2〜3（以下「範囲A」）

## 1. 意図と背景

実機Remote IO（OMRON NX-EIC202）を、ソフトウェアの仮想Remote IOに置き換える。これにより、実機ハードウェアがなくても、Soft PLCのシーケンスとインターロックをOpen Industry Project（OIP）上で確認できるようにする。

最重要要件は、**PLCのプロジェクトと設定を一切変えずに、実機とシミュレーションを切り替えられること**（NFR-04）。Soft PLCからは、仮想Remote IOが実機のNX-EIC202と区別できてはならない。

## 2. ゴール / 非ゴール / アンチゴール

### ゴール（範囲A）

| 要件 | 内容 |
|---|---|
| FR-01 | NX-EIC202と同じIdentity・Assembly・IPで、Forward Open（Class1）を受け付ける |
| FR-02 | O→T（PLC出力）をビット単位でModbus TCPに公開する |
| FR-03 | Modbus経由で書かれたセンサ値を、T→O（PLC入力）としてRPI周期で返す |
| FR-04 | IOリスト（YAML）を単一ソースとし、Adapter設定・Modbusアドレス表・compose定義を生成する |
| FR-05 | Run/Idleヘッダを解釈し、Idle時は出力を全ビットOFFにする |
| FR-06 | 接続タイムアウト時は出力を全ビットOFFにし、再接続を受け付ける |
| FR-11 | OIPなしでIOを監視・手動操作できる簡易Webパネル |
| NFR-01 | RPI 10ms、タイムアウト倍率×4で接続を切らさない |
| NFR-02 | ModbusへのセンサーWriteからT→O反映まで100ms以内 |
| NFR-06 | `docker compose up` で起動する |
| NFR-07 | IOリストを1ファイル追加すれば、もう1台を模擬できる |
| NFR-08 | 生成物は手で編集しない（生成物が最新でないことをテストで検出する） |

FR-10（OIP→PLCのCIP Message読み出し）は、仮想Remote IOを経由しないので、何もしなくても維持される。

### 非ゴール（今回は作らない。ステップ5で追加する）

- 故障注入（FR-07）、IO変化ログ（FR-08）、シナリオ実行（FR-09）、REST/CLIのテストランナIF（IF-04）、CI組み込み（NFR-09）

ただし、これらを後からPython側に足せる構造にしておく（7章）。

### アンチゴール（技術的に動いても失敗とみなすもの）

- Soft PLC側の設定変更（IPアドレス、電子キーの照合レベル、RPI、タグセットなど）が必要になること
- Pythonプロセスの停止や遅延によって、Class1接続がタイムアウトすること
- Idle中やタイムアウト中に、古い出力値がOIP側に見え続けること
- 生成物を手で直さないと動かないこと

## 3. 制約

- Class1 AdapterはOpENer（C、EIPStackGroup/OpENer）をベースに実装する
- OIPとはModbus TCPで接続する。OIPは標準機能（libplctag経由のModbus TCPクライアント）を使い、改造しない
- 仮想Remote IOは実機と同じIP（192.168.250.1）を持つ。実機と同じネットワークで同時に動かしてはいけない
- Dockerで動かし、macvlanまたは専用NICでIPを割り当てる。macvlanが使えるのはLinuxホストだけ
- 機器構成（ユーザー回答 2026-11-28）
  - Dockerを動かすのはLinux PC
  - OIPを動かすのは別のWindows PC
  - Soft PLC、Linux PC、Windows PCは、同じ閉じたネットワーク（192.168.250.0/24）につながる
- Soft PLCがNX-EIC202に期待するのは、Class1接続と80/64点のIOだけ。NX-EIC202の固有オブジェクトへのCIPメッセージや、IOデータ内のステータスビットはない（ユーザー回答 2026-11-28）
  - そのため、Identity、Assembly、Connection Manager、TCP/IP、Ethernet Linkなど、OpENerの標準オブジェクトだけで足りる
- 模擬するNX-EIC202の仕様（EDS Rev 1.2より）

| 項目 | 値 |
|---|---|
| Vendor ID / Device Type / Product Code / Revision | 47 / 12 / 1660 / 1.3 |
| 入力（T→O） | Assembly 100、10バイト（80点）、Modeless（ヘッダなし） |
| 出力（O→T） | 接続点148（0x94）、8バイト（64点）、32bit Run/Idleヘッダ付き。EDSのAssem150は使わない |
| Config | Assembly 199（0xC7） |
| 接続種別 | Exclusive Owner、Input Only（O→Tハートビート197）、Listen Only（O→Tハートビート198） |
| 接続形式 | O→T：Point-to-Point、T→O：MulticastまたはPoint-to-Point |
| RPI | 4ms〜10s（既定10ms） |
| 最大IO接続数 | 8 |

## 4. 採用した方式と、検討した他案

### 採用：2プロセス構成（C Adapter＋Pythonサービス、共有メモリで連携）

```
Soft PLC ──Class1(UDP2222/TCP44818)──▶ [vrio-adapter: OpENer, C]
                                          │ 共有メモリ（/dev/shm）
                                          ▼
OIP ──Modbus TCP(502)──────────────▶ [vrio-service: Python]
ブラウザ ──HTTP(8080)───────────────▶   ├ Modbusサーバ
                                          └ 簡易パネル

io_list/<device>.yaml ──▶ tools/generate ──▶ generated/<device>/{adapter.json, modbus_map.csv, modbus_map.md}
                                          └─▶ generated/docker-compose.yml
```

- 周期通信が必要なClass1は、C側だけで完結させる。Run/Idleの解釈とタイムアウト時の出力クリアもC側で行う。C側がPython側を待つことはない
- Modbus、パネル、生成処理、今後のテストランナはPythonで書く
- ユーザーが選択した方式（2026-11-28）

### 不採用案

- **Cの1プロセス構成**（OpENer＋libmodbus＋組込HTTP）：プロセスが1つで遅延は最小になる。ただし、パネルとステップ5のREST・シナリオまでCで書くことになり、拡張コストが大きいため採用しなかった
- **Pythonだけで書く構成**：OpENerベースという決定に反する。また、実用的なPythonのClass1 Adapter実装がないため外した

## 5. 決定事項の詳細

### 5.1 リポジトリ構成

```
adapter/            C。OpENerを使うアプリケーション部分とビルド定義
  third_party/OpENer  git submodule（コミットを固定する）
service/            Python。Modbusサーバ、パネル、共有メモリブリッジ
tools/generate/     Python。IOリスト → 生成物
tools/scanner/      Python。テスト用の簡易EtherNet/IPスキャナ（PLC役）
io_list/            IOリスト定義（バージョン管理する単一ソース）
  sample.yaml         仮のIOリスト（本番のリストは後日ユーザーから受け取る）
generated/          生成物（手で編集しない。コミットする）
tests/              単体テストと結合テスト
docs/               設計書、切替手順書
```

### 5.2 IOリスト定義（YAML）

1台につき1ファイルとする。スキーマ（案）は次のとおり。

```yaml
device:
  name: eic202-line1          # コンテナ名や共有メモリ名に使う
  ip: 192.168.250.1
  identity: {vendor_id: 47, device_type: 12, product_code: 1660, revision: "1.3",
             serial: 0x12345678, product_name: "NX-EIC202"}
  assemblies: {input: {instance: 100, size: 10}, output: {instance: 148, size: 8},
               config: {instance: 199}, input_only_hb: 197, listen_only_hb: 198}
inputs:                        # T→O（センサ→PLC）
  - {byte: 0, bit: 0, name: S_WORK_PRESENT, desc: "ワーク在荷"}
outputs:                       # O→T（PLC→アクチュエータ）
  - {byte: 0, bit: 0, name: Y_CONV_RUN, desc: "コンベア運転"}
```

- `identity`と`assemblies`は既定値をNX-EIC202のものとし、省略を許す
- 生成時の検証：信号名の重複、ビット位置の重複、サイズ超過、名前に使えない文字
- 定義のないビットも通信上は存在する。値は0、パネルでは「未定義」と表示する
- 固定値の信号：入力に`fixed: 0|1`を書くと、その値を常に返す。Modbusからは書き換えられない。配線上、常にONの入力などに使う。Soft PLCはステータスビットを使わないので必須ではないが、作るのは安いので入れる（ビルダー判断）

### 5.3 Modbusアドレス割付

OIPから見た向きで割り付ける。各領域はアドレス0から始まる。

| データ | Modbus領域 | OIPの操作 | アドレス |
|---|---|---|---|
| PLC出力（O→T、64点） | Discrete Input | 読み出しのみ | byte×8＋bit |
| PLC入力（T→O、80点） | Coil | 書き込み（読み出しも可） | byte×8＋bit |

- 出力をDiscrete Inputに置くのは、OIPがアクチュエータ指令を誤って書き換えられないようにするため
- ビット位置から機械的にアドレスが決まるので、IOリストを編集してもアドレスは変わらない
- `modbus_map.csv`（信号名、方向、Modbus領域、アドレス、byte、bit、説明）を生成し、OIPシーンでの紐付けに使う
- Unit IDは1とする。Unit IDが違うリクエストも受け付ける

### 5.4 共有メモリ

`/dev/shm/vrio-<device>` に置く固定長の構造体とする。2つのコンテナでIPC名前空間を共有するか、`/dev/shm`をボリュームで共有する。

| 領域 | 書き手 | 内容 |
|---|---|---|
| ヘッダ | C（起動時） | magic、レイアウト版数、入出力サイズ |
| out | C | PLC出力の実効値（Idle時やタイムアウト時は0）、seqlockカウンタ |
| in | Python | PLC入力値、seqlockカウンタ |
| status | C | 接続状態（未接続/Run/Idle/タイムアウト）、接続数、最終受信時刻、Forward Open回数・タイムアウト回数 |
| heartbeat | 双方 | 各プロセスの生存カウンタ |

- 1つの領域の書き手は1プロセスだけにする。読み手はseqlockで一貫した値を読む。ロックは使わず、Cが待つ経路を作らない
- Python側が止まった場合、C側は最後のin値を返し続ける。接続は維持する

### 5.5 Adapter（C）

- OpENerのPOSIXプラットフォームを使い、アプリケーション部分を差し替える
- Identity、Assembly、IPは起動時に`adapter.json`から読む。台数追加をファイル追加だけで済ませるため（NFR-07）
  - OpENerの仕様上、Identityがコンパイル時に固定される箇所がある場合は、起動時に上書きするか、ごく小さなパッチを当てる。方法はビルダーに任せる。どの方法でも「ビルドしたイメージ1つで全台に対応する」ことを守る
- 接続点
  - Exclusive Owner：O→T 148（8バイト＋Run/Idleヘッダ）、T→O 100（10バイト）、Config 199
  - Input Only：O→Tハートビート197、T→O 100
  - Listen Only：O→Tハートビート198、T→O 100
- Config 199：Soft PLCがForward Openに載せてくる設定データは、長さにかかわらず受け付けて内容は捨てる。OpENerがサイズ不一致で拒否する場合は、受け付けるよう修正する
- 電子キー：Vendor、Device Type、Product Code、Major/Minor RevisionをOpENerの標準照合に任せる。値はNX-EIC202と同一なので、どの照合レベルでも通る
- 出力の扱い
  - Runの受信時：O→Tデータをoutへ書く
  - Idleの受信時：outを全ビット0にする（FR-05）
  - タイムアウト時または接続クローズ時：outを全ビット0にし、statusを更新する。再接続を受け付ける（FR-06）
- 入力の扱い：T→Oの送信時、毎回inの値を読んで送る

### 5.6 Pythonサービス

- asyncioで1プロセスにまとめる。Modbusサーバはpymodbusを使う
- out → Discrete Input：5ms周期で反映する
- Coilへの書き込み → in：書き込みを受けたら即座に反映する（NFR-02の100msに対して十分な余裕がある）
- 簡易パネル（FR-11）
  - 1画面に入力と出力を信号名つきで一覧表示し、接続状態と統計を出す
  - 入力ビットをクリックするとON/OFFを切り替える。書き込み先はCoilと同じ値なので、OIPとパネルのどちらが書いても、最後に書いた値が勝つ
  - 入力ビットごとに「手動優先」を設定できる。設定中はパネルの値を使い、OIPが書いても値は変わらない。OIPが毎周期書き込む場合でも、パネル操作が上書きされないようにするため（ビルダー判断）
  - inへの書き込みは1か所に集め、「固定値 → 手動優先 → Modbusの値」の順で決める。ステップ5の故障注入（ビット固定）も、ここに足す
  - 更新はWebSocketまたは200ms程度のポーリング。外部CDNには依存せず、静的ファイルを同梱する
  - 認証はなし（閉じたネットワークで使う前提）

### 5.7 生成ツール

- 入力：`io_list/*.yaml`
- 出力
  - `generated/<device>/adapter.json`
  - `generated/<device>/modbus_map.csv`
  - `generated/<device>/modbus_map.md`
  - `generated/docker-compose.yml`（1台につきadapterとserviceの組を1つ）
- 生成物の先頭に「自動生成・編集禁止」と書く
- `--check`オプションで、生成物が最新かどうかを検証する（テストに組み込む。NFR-08）

### 5.8 ネットワークとDocker

- adapterコンテナ
  - 仮想Remote IO用のIP（192.168.250.1）をmacvlanで持つ
  - 親NICは、Soft PLCが接続されている閉じたネットワークのNICにする（`.env`で指定する）
- serviceコンテナ
  - adapterとネットワーク名前空間を共有する（`network_mode: service:<adapter>`）。Modbus（502）とパネル（8080）も192.168.250.1で受ける
- OIP（Windows PC）は、Linux PCとは別の機械から192.168.250.1:502に接続する。macvlanの「ホスト自身からは届かない」制約には当たらない
  - Linux PC上でパネルやModbusを確かめる場合に限り、ホスト側にmacvlanのサブインタフェースを作る。その手順を、補足として切替手順書に書く
- Windows PCのOIPは、Soft PLCへのCIP Message（IF-03）も今まで通り使う。設定は変えない
- 切替手順書（`docs/switching.md`）：実機→シミュレーションと、シミュレーション→実機を、それぞれ手順として書く。Soft PLCには触れず、ケーブル（またはスイッチのポート）と、どちらを起動するかだけで切り替える

### 5.9 テストと検証

このリポジトリで自動検証する範囲：

- 生成ツールの単体テスト（検証エラー、割付、`--check`）
- テスト用スキャナ（`tools/scanner`、Python）を使った結合テスト。Dockerのbridgeネットワーク上で、実IPではなく任意IPで行う
  - 正しい電子キーのForward Openは成功し、誤ったキーは拒否される
  - O→Tで送ったビットが、Modbus Discrete Inputに出る
  - Modbus Coilへの書き込みが、100ms以内にT→Oに出る
  - Idleヘッダを送ると、出力が0になる
  - O→Tの送信を止めると、タイムアウトで出力が0になる。その後、再接続できる
  - Input Only接続とListen Only接続が確立できる
  - RPI 10msで60秒間、タイムアウトなしで通信を続ける（24時間試験の短縮版）
- スキャナのForward Openパラメータは、Soft PLCが実際に送るものに合わせる。実機とSoft PLCの通信のキャプチャがあれば、それに合わせて更新する

ユーザー環境で検証する範囲（要件定義書の受入基準のうち、実機が必要なもの）：

- Soft PLCとの実接続、24時間の連続試験、OIPシーンとの紐付け、切替手順

## 6. ビルダーに任せること

- OpENerを固定するコミットと、Identityを起動時に上書きする具体的な方法（5.5の条件を守ること）
- 共有メモリ構造体の具体的なバイト配置（5.4の領域分けとseqlockは守ること）
- パネルの見た目と実装（フレームワークを入れずに、素のHTMLとJSで十分）
- Pythonの依存関係管理の方法、テストフレームワーク（pytestを想定）
- 仮IOリスト（`io_list/sample.yaml`）の中身。全ビットを埋める必要はない

## 7. 後続ステップへの備え（今回は実装しない）

- 故障注入（FR-07）：Python側で「in書き込み前のマスク」として実装できるよう、in書き込みを1か所に集める
  - 接続断と応答遅延はC側の機能になる。共有メモリに制御領域を足せばよいよう、レイアウトに版数を持たせる
- IOログ（FR-08）：Python側でoutとinの変化を検出して記録する
- テストランナIF（IF-04）：Pythonサービスに、HTTPのエンドポイントとして追加する

## 8. 未確定事項


- 本番のIOリスト：後日ユーザーから受け取る。それまでは`sample.yaml`で開発する
- Soft PLCのForward Openの実パラメータ（Configデータ長、T→OがMulticastかPoint-to-Pointか、RPI）：キャプチャをもらうまでは、EDSの既定値で作る

## 9. 実装での変更点

実装の段階で、本文から次の点を変えた。本文の記述は当初の設計として残す。

- adapter の設定ファイルは `adapter.json` ではなく `adapter.conf`（`key=value` の行形式）。C 側で JSON パーサを持たないため
- 生成ツールは `tools/generate` ではなく `tools/vrio_gen`（`python -m vrio_gen`）。テスト用スキャナは `tools/scanner` ではなく `tools/vrio_scanner`。Python パッケージ名として import できるようにするため
- macvlan ネットワークにゲートウェイ（`VRIO_GATEWAY`、既定 192.168.250.254）を明示する。Docker の IPAM がサブネット先頭（192.168.250.1）をゲートウェイとして予約するのを防ぐため。実際のルータは不要
- service は adapter のハートビートを監視し、1 秒止まると PLC 出力（Discrete Input）を全 0 にし、3 秒止まると終了する（再起動ポリシーで adapter の新しいネットワーク名前空間と共有メモリに付け直す）。service は起動時に共有メモリの入力値を読み込み、再起動しても PLC 入力を保つ
- PLC はハードウェアではなく、Soft PLC として仮想Remote IO と同じ Linux PC 上のコンテナで動く（2026-11-28 ユーザー回答）。これに合わせて次のようにした
  - macvlan ネットワークは compose で作らず、`scripts/create-network.sh` で 1 回だけ作る外部ネットワーク（既定名 `vrio_net`、`.env` の `VRIO_NETWORK` で変更可）にした。Soft PLC のコンテナと仮想Remote IO が同じネットワークに入り、仮想Remote IO を止めても（実機モード）ネットワークが残るようにするため
  - 同じ macvlan ネットワーク上のコンテナ同士は直接通信できるので、Soft PLC コンテナを `vrio_net` に入れれば追加設定なしで仮想Remote IO（192.168.250.1）に届く。実機モードでは同じネットワーク経由で物理ネットワーク上の実機 NX-EIC202 に届く。Soft PLC を `network_mode: host` で動かす場合だけ、ホスト側に macvlan のサブインタフェースが要る
  - 検証：同じ `vrio_net` 上の別コンテナ（192.168.250.20）から、ListIdentity、Forward Open、出力→Modbus Discrete Input（12 ms）、Modbus Coil→入力（8 ms）を確認した
