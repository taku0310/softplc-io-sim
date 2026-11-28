# 実機とシミュレーションの切り替え手順

実機の NX-EIC202 と仮想Remote IO（Docker）を切り替える手順。どちらも IP は 192.168.250.1 を使う。PLC（NX502）は Soft PLC として同じ Linux PC のコンテナで動いており、PLC 側の設定はどちらのモードでも変えない。

## 前提

- Linux PC（Docker が動く。Soft PLC の NX502 と仮想Remote IO のコンテナを動かす）と Windows PC（OIP が動く）が、192.168.250.0/24 の物理ネットワークにつながっている。実機モードでは、実機の NX-EIC202 もこのネットワークにつながる
- Linux PC で `git submodule update --init` を実行済みで、`.env` を作成済み、macvlan ネットワークを作成済み（初回だけ）
  ```bash
  cp .env.example .env
  # VRIO_PARENT_IF を PLC と Remote IO のネットワークにつながるNIC名に直す（ip -br link で確認）
  scripts/create-network.sh
  ```
- Soft PLC のコンテナが macvlan ネットワーク `vrio_net` に入っている（README の「Soft PLC コンテナのネットワーク」）。こうしておくと、実機モードでは物理ネットワーク上の実機 NX-EIC202 に、シミュレーションモードでは仮想Remote IO に、同じ 192.168.250.1 で届く
- 仮想Remote IO は macvlan で 192.168.250.1 を持つ。Modbus 502 とパネル 8080 も同じ IP で受ける

**注意：実機の NX-EIC202 と仮想Remote IO を同時に動かさないこと。** 同じ IP（192.168.250.1）が重複して通信が乱れる。必ず実機をネットワークから外してから起動する。

## 実機 → シミュレーション

1. 実機 NX-EIC202 をネットワークから外す（LAN ケーブルを抜く、またはスイッチのポートを無効にする）
2. Linux PC で起動する（初回はイメージのビルドが入る。TLS 傍受プロキシの内側でビルドする場合は README の該当節の手順で先にイメージを作り、`--build` を付けずに起動する）
   ```bash
   docker compose -f generated/docker-compose.yml --env-file .env up -d --build
   ```
3. Soft PLC（NX502）側で EtherNet/IP の接続状態を確かめる（接続が確立し、エラーが出ていないこと）。仮想Remote IO のログも見られる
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

1. 仮想Remote IO を止める（macvlan ネットワーク `vrio_net` は残るので、Soft PLC はそのまま動き続ける）
   ```bash
   docker compose -f generated/docker-compose.yml --env-file .env down
   ```
2. 実機をネットワークに戻す
3. ARP キャッシュが更新されるまで待つ（次項）。Soft PLC（NX502）の接続が回復したことを確認する

OIP の Modbus 接続先を 192.168.250.1:502 に変えていた場合は、実機の構成に合わせて元の設定に戻す。

## ARP キャッシュについて

macvlan のコンテナの MAC アドレスは、実機 NX-EIC202 の MAC アドレスと異なる。切り替え直後は、Soft PLC のコンテナや OIP の Windows PC が 192.168.250.1 の古い MAC を ARP キャッシュに持っていて、通信できないことがある。

- 目安：Linux のコンテナでは、古いエントリは通常 1 分前後で失効する（環境による。確認してください）。接続が戻らない場合は、Soft PLC コンテナの中でエントリを消すか、最後の手段として Soft PLC コンテナを再起動する
  ```bash
  docker exec <Soft PLC のコンテナ名> ip neigh flush 192.168.250.1   # コンテナに ip コマンドがある場合
  ```
- Windows PC は、管理者権限のコマンドプロンプトで古いエントリを消せる
  ```bat
  arp -d 192.168.250.1
  ```
- 切り替え後に `arp -a`（Windows）で、192.168.250.1 の MAC が想定どおり（仮想の場合はコンテナの MAC、実機の場合は実機の MAC）か確認する

## 補足：Linux PC 本体（ホスト）から仮想Remote IO に届かせたい場合

macvlan の仕様で、Docker を動かしている Linux PC 本体（ホスト）は 192.168.250.1 に届かない。同じ macvlan ネットワーク上のコンテナ（Soft PLC）や、Windows PC など他の機器からは問題なく届く。ホストから見たい場合（Linux PC のブラウザでパネルを開く、Soft PLC を `network_mode: host` で動かしている、など）だけ、ホスト側に macvlan のサブインタフェースを作る。`192.168.250.250` は未使用のアドレスの例なので、ネットワーク内で使われていないアドレスを選ぶこと。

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
