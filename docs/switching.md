# 実機とシミュレーションの切り替え手順

実機の NX-EIC202 と仮想Remote IO（Docker）を切り替える手順。どちらも IP は 192.168.250.1 を使う。

## 前提

- Linux PC（Docker が動く）、Windows PC（OIP が動く）、NX502 が、同じ 192.168.250.0/24 につながっている
- Linux PC で `git submodule update --init` を実行済みで、`.env` を作成済み
  ```bash
  cp .env.example .env
  # VRIO_PARENT_IF を NX502 と同じネットワークにつながるNIC名に直す（ip -br link で確認）
  ```
- 仮想Remote IO は macvlan で 192.168.250.1 を持つ。Modbus 502 とパネル 8080 も同じ IP で受ける

**注意：実機の NX-EIC202 と仮想Remote IO を同時に動かさないこと。** 同じ IP（192.168.250.1）が重複して通信が乱れる。必ず実機をネットワークから外してから起動する。

## 実機 → シミュレーション

1. 実機 NX-EIC202 をネットワークから外す（LAN ケーブルを抜く、またはスイッチのポートを無効にする）
2. Linux PC で起動する（初回はイメージのビルドが入る。TLS 傍受プロキシの内側でビルドする場合は README の該当節の手順で先にイメージを作り、`--build` を付けずに起動する）
   ```bash
   docker compose -f generated/docker-compose.yml --env-file .env up -d --build
   ```
3. NX502 側で EtherNet/IP の接続状態を確かめる（接続が確立し、エラーが出ていないこと）。Linux PC 側ではログも見られる
   ```bash
   docker compose -f generated/docker-compose.yml --env-file .env logs -f
   ```
4. OIP の Modbus 接続先を 192.168.250.1:502 にする（パネルは Windows PC のブラウザで `http://192.168.250.1:8080`）

NX502 が接続できない場合は、後述の ARP の項と、README の「既知の制約・確認事項」を見る。

再起動が必要なときは、adapter だけでなく両方を再起動する（service は adapter のネットワーク名前空間と共有メモリを使うため）。

```bash
docker compose -f generated/docker-compose.yml --env-file .env restart
```

## シミュレーション → 実機

1. 仮想Remote IO を止める
   ```bash
   docker compose -f generated/docker-compose.yml --env-file .env down
   ```
2. 実機をネットワークに戻す
3. ARP キャッシュが更新されるまで待つ（次項）。NX502 の接続が回復したことを確認する

OIP の Modbus 接続先を 192.168.250.1:502 に変えていた場合は、実機の構成に合わせて元の設定に戻す。

## ARP キャッシュについて

macvlan のコンテナの MAC アドレスは、実機 NX-EIC202 の MAC アドレスと異なる。切り替え直後は、NX502 や OIP の Windows PC が 192.168.250.1 の古い MAC を ARP キャッシュに持っていて、通信できないことがある。

- 目安：数十秒から数分で古いエントリが失効する（機器の実装による。実機で確認してください）。NX502 は接続のリトライ時にアドレスを引き直すのが通常だが、接続が戻らない場合は、まず NX502 のポートの再接続を試す。それでも戻らないときの最後の手段として、電源の入れ直しを行う
- Windows PC は、管理者権限のコマンドプロンプトで古いエントリを消せる
  ```bat
  arp -d 192.168.250.1
  ```
- Linux PC 上で確認・消去する場合
  ```bash
  ip neigh show 192.168.250.1
  sudo ip neigh flush 192.168.250.1
  ```
- 切り替え後に `arp -a`（Windows）で、192.168.250.1 の MAC が想定どおり（仮想の場合はコンテナの MAC、実機の場合は実機の MAC）か確認する

## 補足：Linux PC 自身からパネルを見たい場合

macvlan の仕様で、Docker を動かしている Linux PC 自身は 192.168.250.1 に届かない。Windows PC など他の機器からは問題なく届く。Linux PC からも見たい場合だけ、ホスト側に macvlan のサブインタフェースを作る。`192.168.250.250` は未使用のアドレスの例なので、ネットワーク内で使われていないアドレスを選ぶこと。

```bash
source .env   # VRIO_PARENT_IF を読み込む
sudo ip link add vrio-shim link $VRIO_PARENT_IF type macvlan mode bridge
sudo ip addr add 192.168.250.250/32 dev vrio-shim
sudo ip link set vrio-shim up
sudo ip route add 192.168.250.1/32 dev vrio-shim
```

この設定は再起動で消える。不要になったら削除する。

```bash
sudo ip link del vrio-shim
```
