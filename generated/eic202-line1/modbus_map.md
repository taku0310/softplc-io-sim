<!-- 自動生成・編集禁止: io_list/*.yaml (device eic202-line1) から生成。変更は IOリストを編集して python -m vrio_gen を実行 -->

# Modbus割付: eic202-line1 (192.168.250.1)

PLC入力はCoil、PLC出力はDiscrete Input。アドレスは `byte*8+bit`。

Coilの読み出しは、Modbus/パネルで最後に書いた値を返す（固定値・強制を反映した、PLCに送っている値ではない）。

| 名前 | 方向 | 領域 | アドレス | byte | bit | 説明 | 固定値 |
|---|---|---|---|---|---|---|---|
| S_WORK_PRESENT | input | coil | 0 | 0 | 0 | ワーク在荷 |  |
| S_WORK_STOPPER | input | coil | 1 | 0 | 1 | ストッパ位置検出 |  |
| S_CYL_UP | input | coil | 2 | 0 | 2 | シリンダ上限 |  |
| S_CYL_DOWN | input | coil | 3 | 0 | 3 | シリンダ下限 |  |
| S_ESTOP_OK | input | coil | 4 | 0 | 4 | 非常停止解除 | 1 |
| S_DOOR_CLOSED | input | coil | 8 | 1 | 0 | 安全ドア閉 |  |
| Y_CONV_RUN | output | discrete_input | 0 | 0 | 0 | コンベア運転 |  |
| Y_CYL_DOWN | output | discrete_input | 1 | 0 | 1 | シリンダ下降 |  |
| Y_STOPPER | output | discrete_input | 2 | 0 | 2 | ストッパ作動 |  |
| Y_LAMP_GREEN | output | discrete_input | 8 | 1 | 0 | 緑ランプ |  |
