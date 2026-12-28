<!-- 自動生成・編集禁止: io_list/*.yaml (device eic202-line1) から生成。変更は IOリストを編集して python -m vrio_gen を実行 -->

# Modbus割付: eic202-line1 (192.168.250.1)

PLC入力はCoil、PLC出力はDiscrete Input。アドレスは `byte*8+bit`。

Coilの読み出しは、Modbus/パネルで最後に書いた値を返す（固定値・強制を反映した、PLCに送っている値ではない）。

レジスタでも読み書きできる。PLC入力は保持レジスタ（FC3、FC16）、PLC出力は入力レジスタ（FC4）。下の表の「レジスタ」は `番号.ビット`。

| 名前 | 方向 | 領域 | アドレス | byte | bit | 説明 | 固定値 | レジスタ | OIP |
|---|---|---|---|---|---|---|---|---|---|
| S_WORK_PRESENT | input | coil | 0 | 0 | 0 | ワーク在荷 |  | 0.0 | %IX0.0 |
| S_WORK_STOPPER | input | coil | 1 | 0 | 1 | ストッパ位置検出 |  | 0.1 | %IX0.1 |
| S_CYL_UP | input | coil | 2 | 0 | 2 | シリンダ上限 |  | 0.2 | %IX0.2 |
| S_CYL_DOWN | input | coil | 3 | 0 | 3 | シリンダ下限 |  | 0.3 | %IX0.3 |
| S_ESTOP_OK | input | coil | 4 | 0 | 4 | 非常停止解除 | 1 | 0.4 | %IX0.4 |
| S_DOOR_CLOSED | input | coil | 8 | 1 | 0 | 安全ドア閉 |  | 0.8 | %IX1.0 |
| Y_CONV_RUN | output | discrete_input | 0 | 0 | 0 | コンベア運転 |  | 0.0 | %QX0.0 |
| Y_CYL_DOWN | output | discrete_input | 1 | 0 | 1 | シリンダ下降 |  | 0.1 | %QX0.1 |
| Y_STOPPER | output | discrete_input | 2 | 0 | 2 | ストッパ作動 |  | 0.2 | %QX0.2 |
| Y_LAMP_GREEN | output | discrete_input | 8 | 1 | 0 | 緑ランプ |  | 0.8 | %QX1.0 |
