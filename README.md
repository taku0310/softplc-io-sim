# Virtual Remote IO

OMRON NX-EIC202（EtherNet/IP アダプタ）を、ソフトウェアで置き換えるエミュレータ。実機の Remote IO がなくても、Soft PLCのシーケンスとインターロックを Open Industry Project（OIP）上で確認できる。

Soft PLC は、仮想Remote IO と同じ Linux PC 上のコンテナで動いている前提。

## できること

仮想Remote IO（仮想カプラ）は、PLC からは EtherNet/IP カプラ NX-EIC202 に見え、反対側では入出力を Modbus TCP とブラウザに出す。

| 分類 | できること |
|---|---|
| PLC とつなぐ | NX-EIC202 と同じ Identity・Assembly で Class 1 接続を受け付ける。同じ IP で動かせば、PLC の設定を変えずに実機と入れ替えられる |
| | 既定で PLC入力 80 点（10 バイト）、PLC出力 64 点（8 バイト）をやり取りする |
| | Exclusive Owner 1 本に加えて、Input Only を 4 本、Listen Only を 3 本まで受け付ける |
| | 電子キーが合わない接続と、2 台目の Exclusive Owner を断る |
| 3D シミュレータとつなぐ | PLC出力を Modbus TCP で読み、センサー値を PLC入力に書く。ビット単位でもレジスタ単位でもよい（[Modbus 割付表](#modbus-割付表)） |
| ブラウザで見る・動かす | 全点の ON/OFF を信号名つきで見る。接続状態、接続数、タイムアウト回数も出る（[パネル](#パネル)） |
| | PLC入力を手で ON/OFF する。「手動優先」にした点は、シミュレータが書いても変わらない |
| | 同じことを HTTP でも行える（状態は `GET /api/state`、操作は `POST /api/inputs/<アドレス>` と `/override`） |
| 止まったときの動作 | PLC が Idle になる、通信が途切れる、接続を閉じる、のどれでも、PLC出力を全部 0 にする。途切れたあとは、同じ PLC からの再接続を受け付ける |
| | service（Modbus とパネル）だけを再起動しても、PLC との接続と PLC入力の値を保つ（下の設定が切のとき） |
| | センサー値の書き込みが止まったら PLC との接続を切る。既定は切（[設定](#入力の書き込みが途切れたら-plc-との接続をやめる)） |
| 設備に合わせる | IOリスト（YAML）から、カプラの設定、Modbus 割付表、`docker-compose.yml` を生成する。信号名やビットの重複は生成時に見つける（[書き方](#ioリストの書き方)） |
| | 常に ON の入力などを固定値にする（`fixed`） |
| | IOリストを足して、IP の違うカプラを増やす。点数と Identity も変えられる（入力、出力とも 64 バイトまで） |

統合テストでは、試験用スキャナを PLC 役にして、RPI 10 ms で 60 秒間タイムアウトしないことと、Modbus の書き込みが 100 ms 以内に PLC入力へ届くことを確かめる。

### できないこと

- 故障注入（接続断や応答遅延を起こす）、入出力の変化の記録、シナリオの自動実行。今後の候補で、まだ作っていない
- NX-EIC202 に固有のオブジェクトへの CIP メッセージと、入出力データの中のステータスビットの再現
- 設定データ（Config Assembly）の反映。どんな長さでも受け付けるが、中身は捨てる

ほかの制約は「[既知の制約・確認事項](#既知の制約確認事項)」にある。

## 構成

```
Linux PC (Docker)
 ├ [Soft PLC コンテナ] ──EtherNet/IP (TCP 44818 / UDP 2222)──▶ [adapter: C / OpENer]
 │        ▲                                                          │ 共有メモリ (seqlock)
 │        │ CIP Message                                              ▼
 │        │                                        OIP ──Modbus TCP 502──▶ [service: Python]
 │        │                                   ブラウザ ──HTTP 8080──────▶   └ パネル
 └ macvlan ネットワーク vrio_net（親 NIC = VRIO_PARENT_IF）
          │
   192.168.250.0/24 の物理ネットワーク ── Windows PC（OIP・ブラウザ）、実機の NX-EIC202（実機モード時）
```

- adapter：OpENer を使った EtherNet/IP アダプタ（NX-EIC202 相当）。イメージは 1 つで全デバイスに使う
- service：adapter と共有メモリでつながる Python サービス。Modbus TCP サーバとパネルを持つ。adapter と同じネットワーク名前空間で動くので、Modbus 502 とパネル 8080 も同じ IP で受ける
- 既定の IP は 192.168.250.1（macvlan）
- Soft PLC のコンテナも、同じ macvlan ネットワーク `vrio_net` に入れる。同じ macvlan ネットワーク上のコンテナ同士は直接通信できる。Linux PC 本体（ホスト）からは macvlan のコンテナに届かないので、Soft PLC を `network_mode: host` や bridge で動かすと仮想Remote IO に届かない（「Soft PLC コンテナのネットワーク」の節）

仕様は `docs/superpowers/specs/2026-11-28-virtual-remote-io-design.md`、共有メモリの配置は `docs/shm-layout.md` を参照。

## 準備

```bash
git submodule update --init          # OpENer (adapter/third_party/OpENer)
pip install -e '.[dev]'              # IOリスト生成ツールとテスト用
cp .env.example .env                 # VRIO_PARENT_IF などを環境に合わせて編集
scripts/create-network.sh            # macvlan ネットワーク vrio_net を作る（初回だけ。2 回目以降は何もしない）
```

macvlan ネットワークは compose の外で 1 回だけ作る。Soft PLC のコンテナと仮想Remote IO が同じネットワークに入るためと、仮想Remote IO を止めても（実機モード）Soft PLC がネットワークを使い続けられるようにするため。

`.env` の `VRIO_GATEWAY`（既定 192.168.250.254）は Docker の IPAM に登録するだけのアドレスで、ルータは要らない。指定しないと Docker がサブネット先頭の 192.168.250.1 をゲートウェイ用に予約して、仮想Remote IO が起動できないことがある。閉じたネットワーク内で使われていないアドレスを選ぶ。

Soft PLC 用にすでに macvlan ネットワークがある場合は、新しく作らずに `.env` の `VRIO_NETWORK` をそのネットワーク名にする（`docker network ls` で確認）。仮想Remote IO はそのネットワークに入る。

## Soft PLC コンテナのネットワーク

Soft PLC のコンテナを `vrio_net` に入れる。IP は実機構成と同じものを固定で付ける（PLC の設定は変えない）。Soft PLC の compose ファイルの例：

```yaml
services:
  softplc:
    # ……既存の設定……
    networks:
      vrio_net:
        ipv4_address: 192.168.250.10   # 実機構成での PLC の IP に合わせる
networks:
  vrio_net:
    external: true
    name: vrio_net                     # .env の VRIO_NETWORK と同じ名前
```

| Soft PLC コンテナのネットワーク | 仮想Remote IO と通信できるか |
|---|---|
| `vrio_net`（同じ macvlan） | できる（推奨） |
| `network_mode: host` | そのままではできない。ホスト側に macvlan のサブインタフェースを作れば届く（`docs/switching.md` の補足） |
| Docker の bridge | できない。`vrio_net` に移す |

同じ macvlan に入れておけば、実機モードでも Soft PLC は物理ネットワーク上の実機 NX-EIC202 に同じ IP で届く。

## IOリストの書き方

`io_list/*.yaml` に 1 デバイス 1 ファイルで書く（例：`io_list/sample.yaml`）。

```yaml
device:
  name: eic202-line1
  ip: 192.168.250.1
inputs:     # PLC入力（Soft PLCが読む。T→O、10バイト）
  - {byte: 0, bit: 0, name: S_WORK_PRESENT, desc: "ワーク在荷"}
  - {byte: 0, bit: 4, name: S_ESTOP_OK, desc: "非常停止解除", fixed: 1}   # fixed は固定値
outputs:    # PLC出力（Soft PLCが書く。O→T、8バイト）
  - {byte: 0, bit: 0, name: Y_CONV_RUN, desc: "コンベア運転"}
```

デバイスを増やすには、IOリストのファイルを追加して生成し直す。

## 生成

```bash
python -m vrio_gen            # generated/ を更新
python -m vrio_gen --check    # 生成物が古ければ終了コード1
```

IOリストを別のリポジトリに置くときは、`--io-dir` と `--out-dir` に加えて、出力先から見たこのリポジトリの場所を `--build-context` で渡す（`docker-compose.yml` のビルド元になる）。`--check` にも同じ引数を付ける。

```bash
python -m vrio_gen --io-dir machine/io_list --out-dir machine/generated --build-context ../../softplc-io-sim
```

`generated/` は自動生成で、手で編集しない。デバイスごとに `adapter.conf`、`modbus_map.csv`、`modbus_map.md` が、全体で `docker-compose.yml` ができる。

## 起動

```bash
docker compose -f generated/docker-compose.yml --env-file .env up -d --build
docker compose -f generated/docker-compose.yml --env-file .env down      # 停止
docker compose -f generated/docker-compose.yml --env-file .env restart   # 再起動（adapter と service の両方）
```

実機との切り替え手順は `docs/switching.md`。

**実機と同時に動かさないこと（IP が重複する）。**

### ビルドが TLS 傍受プロキシの内側になる場合

生成される `docker-compose.yml` には BuildKit の secret も build-arg も含まれないので、`up --build` では CA やプロキシを渡せない。先に 2 つのイメージを `docker build` で作り、`--build` なしで起動する。CA（ca.crt）は secret `extra_ca` で渡す。プロキシが必要なら両方のビルドに `--build-arg HTTPS_PROXY=...` も付ける（service は pip でパッケージを取得する）。

```bash
DOCKER_BUILDKIT=1 docker build -f adapter/Dockerfile -t vrio-adapter:latest \
  --build-arg HTTPS_PROXY=http://proxy.example:3128 \
  --secret id=extra_ca,src=ca.crt .
DOCKER_BUILDKIT=1 docker build -f service/Dockerfile -t vrio-service:latest \
  --build-arg HTTPS_PROXY=http://proxy.example:3128 \
  --secret id=extra_ca,src=ca.crt .
docker compose -f generated/docker-compose.yml --env-file .env up -d
```

（プロキシが不要なら `--build-arg` の行は外す。compose の `image:` が `vrio-adapter:latest` / `vrio-service:latest` なので、作ったイメージがそのまま使われる。）

## パネル

`http://192.168.250.1:8080`。ブラウザで入力ビット（PLC入力）の操作と、出力ビット（PLC出力）の監視ができる。状態は `/api/state` で JSON として取れる。外部 CDN には依存しない。

**パネルに認証はない。** 閉じたネットワークで使う前提なので、外部につながるネットワークには出さないこと。

## Modbus 割付表

`generated/<device>/modbus_map.md`（人が読む用）と `modbus_map.csv`（service が読む用）。例：`generated/eic202-line1/modbus_map.md`。

- PLC入力は Coil、PLC出力は Discrete Input
- アドレスは `byte*8+bit`、Unit ID は問わない
- レジスタでも読み書きできる。PLC入力は保持レジスタ（FC3 で読み、FC16 で書く）、PLC出力は入力レジスタ（FC4 で読む）
  - 1 レジスタに 2 バイトを入れ、番号の小さいバイトを下位に置く。byte `b`、bit `n` はレジスタ `b/2`（切り捨て）のビット `(b を 2 で割った余り)*8+n`
  - 保持レジスタと Coil は同じ値を見る。FC16 は、範囲を 1 つでも外れたら何も書かない
  - FC6、FC22、FC23 には対応しない（Illegal Function を返す）
- Idle 時、タイムアウト時、接続クローズ時は、PLC 出力を全ビット 0 にする。adapter のハートビートが 1 秒以上止まっている間も、Discrete Input と入力レジスタは全ビット 0 を返す
- Coil と保持レジスタの読み出しは、Modbus またはパネルで最後に書いた値を返す。固定値（fixed）やパネルの強制（override）を反映した、実際に PLC に送っている値ではない。実際の値はパネルか `/api/state` の `inputs` で見る
- service を再起動しても、PLC 入力は再起動前の値を保つ（起動時に共有メモリの値を読み込む。強制は解除される）

## 入力の書き込みが途切れたら PLC との接続をやめる

3D シミュレータなどが止まったとき、最後のセンサー値を PLC に送り続けないための設定。環境変数 `VRIO_INPUT_TIMEOUT_MS`（`.env` に書ける）に、ミリ秒で指定する。既定は 0（切）。

- 1 以上にすると、Modbus の書き込みがその時間ないとき、PLC との接続を閉じ、書き込みがまた始まって 0.5 秒続くまで、新しい接続を断る（Forward Open に 0x01 / 0x0113 を返す）。起動した直後も同じ。0.5 秒待つのは、動き始めたシミュレータの、まだ本当でない値（全部 0 など）を PLC に見せないため。PLC からは、リモート I/O の電源が切れたのと同じに見える
- 前と同じ値の書き込みも数える。断った書き込みとパネルの操作は数えない。このため、パネルだけで操作するときは 0 にする
- 入力を書き続けていた相手が Modbus の接続を閉じたときは、その時間を待たずに PLC との接続を閉じる。シミュレータをすぐに始め直しても、PLC からは一度電源が切れたように見える。設定が 0 のときは何もしない
  - 書き続けていた相手とは、1 つの接続で 0.1 秒以上にわたって書いた相手のこと。1 回だけ書く道具や、書くたびに接続し直すクライアントが閉じても、PLC との接続は切らない
  - ほかの相手が書き続けている間（最後の書き込みから 1 秒以内）も切らない
- service が止まったときも、書き込みがないのと同じに扱う。service の再起動がこの時間より長くかかると、接続は切れる
- 0〜3600000 の整数でないときは、adapter は理由を出して起動しない

## テスト

```bash
pytest                    # 単体テスト（統合テストは既定で除外）
scripts/itest.sh          # 統合テスト（Docker が必要。イメージのビルドを含む）
```

## 既知の制約・確認事項

統合テストで確認した動作。実際の Soft PLC では未確認の部分がある。

- Exclusive Owner がタイムアウトした後、adapter を再起動するまで、OpENer は新しいオーナーを同じ接続元（同じ Soft PLC）からしか受け付けない。別の機器をオーナーにするには `docker compose restart` で adapter と service を両方再起動する（adapter だけを再起動しないこと。service は adapter のネットワーク名前空間と共有メモリを使うので、adapter だけ再起動すると service が古い方に取り残される。その場合も service は adapter のハートビートが 3 秒止まると自分で終了し、再起動ポリシーで付け直されるが、その間 Modbus とパネルは使えない）
- Exclusive Owner がタイムアウトすると、OpENer は Input Only / Listen Only の接続も閉じる
- ハートビート接続（Input Only / Listen Only）の O→T データは 2 バイト（Run/Idle ヘッダなし）を想定している。Soft PLC の挙動が違う場合は Wireshark でキャプチャし、報告してほしい
- 実機との切り替え直後は ARP キャッシュの古い MAC が残ることがある（`docs/switching.md`）
- Linux PC 本体（ホスト）は、ホスト側にサブインタフェースを作らないと macvlan の IP に届かない（`docs/switching.md`）。同じ macvlan ネットワーク上のコンテナ（Soft PLC）からは届く
- パネルに認証はない（閉じたネットワークの前提）
