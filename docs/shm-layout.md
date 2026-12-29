# 共有メモリのレイアウト（CとPythonの契約）

Adapter（C）とService（Python）はこのレイアウトに従う。オフセットは固定。
実装：Python側は `service/vrio_service/shm.py`、C側はAdapter。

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
| 180 | u32 | input_writes（受け付けたModbusの書き込みごとに+1。最大の次は0） | service |
| 184 | u32 | writer_disconnects（入力を書き続けていたModbusの相手がいなくなるごとに+1。数える条件はREADME。最大の次は0） | service |

補足：
- offset 16と84の領域は64バイト確保。先頭のout_size／in_sizeバイトだけが有効。
- status_seqが守る範囲はoffset 152〜171（conn_state〜last_rx_ms）。adapter_heartbeat(172)とservice_heartbeat(176)、input_writes(180)、writer_disconnects(184)はseqlockの外で、直接読み書きする。
- offset 10〜11、153、155、188以降は予約（0）。

## seqlockの手順

- 書き手：`seq++`（奇数になる）→ 書き込みバリア → データを書く → 書き込みバリア → `seq++`（偶数に戻る）
- 読み手：seqを読む（奇数なら読み直す）→ データをコピー → seqを再読込し、一致しなければ読み直す
- C側の読み直しは最大16回まで。それでも読めなければ、前回の値を使う
- Python側の読み直しは最大1000回。11回目以降は各回で0.2ms sleepする（最悪で約0.2秒）。それでも読めなければ`RuntimeError`を送出する（Python側は待ってもCを止めない）。
- Pythonは明示的なメモリバリアを発行できない。CPythonのmmapスライス書き込みは1回のmemcpyで、x86/armでは本用途（seqの奇偶で整合性を検出し、読み直す）に支障ない。Python側がin_seqを書くときも、データの前後でseqを更新する順序をそのまま守る。

## 起動時の扱い

- adapterはファイルを開き（なければ作成し）、ヘッダ、out、statusを初期化する。inは消さない
- serviceは、magicとlayout_versionが一致するまで100ms間隔で待つ（`SharedIo.open(path, timeout_s)`、時間切れは`TimeoutError`）
