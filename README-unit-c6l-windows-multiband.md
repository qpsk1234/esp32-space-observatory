# unit-c6l-windows-multiband ブランチについて

このブランチは、上流 [Keven-Crick/esp32-space-observatory](https://github.com/Keven-Crick/esp32-space-observatory) の main に、M5Stack Unit C6L と Windows ホスト、日本の複数キャリア受信のためのローカル改変を3コミットで積んだものです。受信専用という上流の前提は変えていません。

## 1. Unit C6L 対応（`Unit C6L: build without the XIAO antenna switch`）

- 対象は M5Stack Unit C6L（ESP32-C6 + SX1262、Flash 16MB、ネイティブUSB）。リファレンス機の Seeed XIAO ESP32-C6 と違い、2.4GHz RP-SMA アンテナが固定でアンテナスイッチがありません。
- XIAO 用ファームウェアは GPIO3（スイッチ電源）と GPIO14（アンテナ切替）を駆動しますが、Unit C6L では GPIO3 は IOエキスパンダ（PI4IOE5V6408）の INT 線なので、このコードを動かしてはいけません。
- `firmware/fs_ext.h` に `FS_NO_RF_SWITCH` を定義し、`FS_SWITCH=0` として FSID は `has_rf_switch=0` を申告、`ANT 1/2` は拒否、`ANT 0` のみ受理します。SX1262（LoRa）側は未使用で、RFスイッチ/LNA は電源OFFのまま触りません。
- 詳細は [C6L-NOTES.md](C6L-NOTES.md) を参照してください。

## 2. Windows（PowerShell）ホスト対応（`Windows (PowerShell) host support`）

上流は Windows 未対応のため、ホスト側を Windows ネイティブで動かすための改変です。

- `observatory/receiver.py`: Windows ではデコーダを `.exe` 付きで起動・存在確認します。
- `decoders/nr/nrmib.py`: Windows では `polar_scl.dll` を読み込みます。
- `decoders/win_compat.h`: MinGW にない C11 の `CMPLXF` マクロを補完します（`gcc -include win_compat.h` で強制インクルード）。
- `observatory/member_sender.py`: Unix 専用API（`os.getuid`、`O_NOFOLLOW`/`O_NONBLOCK`/`O_DIRECTORY`、`os.pwrite`、モードビット判定）をガードし、認証情報ファイルはバイナリ書き込みにして CRLF で壊れないようにしました。Windows ではユーザープロファイルの ACL が保護の前提です。
- 手順は [README-WINDOWS-JP.md](README-WINDOWS-JP.md) を参照してください。ビルド済み `.exe`/`.dll` バイナリはこのブランチには含めていません（MinGW-w64 でクロスコンパイル可能、静的リンクで依存は KERNEL32/msvcrt のみ）。

## 3. 複数バンド（複数周波数）ローテーション（`Rotate through several satellite frequencies (Japan D2C)`）

日本の Starlink Direct（Direct to Cell）は3社が同じ周波数を共用しておらず、Band 1 の別々の EARFCN・PLMN に分かれています。

| キャリア | EARFCN | 下り中心周波数 | PLMN |
|---|---|---|---|
| KDDI | 25 | 2112.5 MHz | 440-55 |
| docomo | 225 | 2132.5 MHz | 440-26 |
| SoftBank | 575 | 2167.5 MHz | 440-25 |

周波数間隔が1回のキャプチャ帯域より広いため、同時受信はできず、時分割で回します。

- 新設定 `SAT_FREQS_MHZ` にカンマ区切りで複数周波数を書くと、1周期で全周波数を順に訪問します。単数側の `SAT_FREQ_MHZ` にカンマ区切りで書いても受け付けます。未指定なら従来どおり単一周波数です。
- ブラインド段階で SIB1 まで読めた周波数は、ロック追撮を省いて次へ進みます。セルが見えているのに SIB1 未達の場合だけ追撮します。
- 開始周波数は周期ごとにずれます（滞在回数カウンタとは別に周期カウンタで管理。同じ周波数が毎回最後尾にならないため）。
- 検出記録にはその周波数の `fc_mhz` が入り、時計校正（クロック測定）からは全衛星周波数を除外します。
- 設定例（日本・3社）:

```
REGION=APAC
SAT_FREQS_MHZ=2112.5,2132.5,2167.5
ANTENNA=0
SERIAL_PORT=COMx
```

- 実績の範囲: ローカル環境（都市部）で受信できているのは KDDI 440-55 のみで、docomo / SoftBank は未確認です。都市部では地上 Band 1 基地局に埋もれる、キャリア側が市街地でビームを絞っている、滞在時間が短くなる、といった要因が考えられます。
- 公開共有（ListenToSpace）は、上流の案内により日本では当面オフのままにしてください。

---

# About the unit-c6l-windows-multiband branch

This branch stacks three local commits on top of upstream [Keven-Crick/esp32-space-observatory](https://github.com/Keven-Crick/esp32-space-observatory) main: support for the M5Stack Unit C6L, a Windows host, and multi-carrier reception in Japan. The upstream receive-only premise is unchanged.

## 1. Unit C6L support (`Unit C6L: build without the XIAO antenna switch`)

- Target board: M5Stack Unit C6L (ESP32-C6 + SX1262, 16 MB flash, native USB). Unlike the reference Seeed XIAO ESP32-C6, its 2.4 GHz RP-SMA antenna is hard-wired and there is no antenna switch.
- The XIAO firmware drives GPIO3 (switch power) and GPIO14 (antenna select); on the Unit C6L, GPIO3 is the PI4IOE5V6408 IO-expander INT line, so that code must not run.
- `firmware/fs_ext.h` defines `FS_NO_RF_SWITCH`, so `FS_SWITCH=0`, FSID reports `has_rf_switch=0`, `ANT 1/2` are refused and only `ANT 0` is accepted. The SX1262 (LoRa) side is unused; its RF switch/LNA stay unpowered and untouched.
- See [C6L-NOTES.md](C6L-NOTES.md) for details.

## 2. Windows (PowerShell) host support (`Windows (PowerShell) host support`)

Upstream does not support Windows; these changes run the host side natively on Windows.

- `observatory/receiver.py`: decoders are launched and checked with the `.exe` suffix on Windows.
- `decoders/nr/nrmib.py`: loads `polar_scl.dll` on Windows.
- `decoders/win_compat.h`: supplies the C11 `CMPLXF` macro that MinGW lacks (force-include with `gcc -include win_compat.h`).
- `observatory/member_sender.py`: guards Unix-only APIs (`os.getuid`, `O_NOFOLLOW`/`O_NONBLOCK`/`O_DIRECTORY`, `os.pwrite`, mode-bit checks) and writes the credential file in binary so CRLF cannot corrupt it. On Windows, the user-profile ACLs are the protection.
- See [README-WINDOWS-JP.md](README-WINDOWS-JP.md) for the PowerShell setup (Japanese). Prebuilt `.exe`/`.dll` binaries are not committed on this branch; they cross-compile with MinGW-w64, statically linked, depending only on KERNEL32/msvcrt.

## 3. Multi-band (multi-frequency) rotation (`Rotate through several satellite frequencies (Japan D2C)`)

Japan's three Starlink Direct (Direct to Cell) carriers do not share one frequency; each sits on its own Band 1 EARFCN/PLMN:

| Carrier | EARFCN | Downlink centre | PLMN |
|---|---|---|---|
| KDDI | 25 | 2112.5 MHz | 440-55 |
| docomo | 225 | 2132.5 MHz | 440-26 |
| SoftBank | 575 | 2167.5 MHz | 440-25 |

The spacing is wider than one capture, so they cannot be received simultaneously; the receiver rotates through them in time division.

- The new `SAT_FREQS_MHZ` setting takes a comma-separated list; every frequency is visited once per round. A comma-separated list written into the single-frequency `SAT_FREQ_MHZ` is also accepted. With neither set, behaviour is the upstream single frequency.
- If the blind pass already reads SIB1 on a frequency, the locked re-capture is skipped and the receiver moves on; it only re-captures when a cell is visible but SIB1 was not reached.
- The starting frequency rotates each round (a round counter separate from the dwell counter, so the same carrier is not always last).
- Detections record their own `fc_mhz`, and clock calibration excludes all satellite frequencies.
- Example configuration (Japan, three carriers):

```
REGION=APAC
SAT_FREQS_MHZ=2112.5,2132.5,2167.5
ANTENNA=0
SERIAL_PORT=COMx
```

- Verified scope: locally (urban area) only KDDI 440-55 has been received so far; docomo and SoftBank are unverified. Possible factors are masking by terrestrial Band 1 towers, carriers narrowing beams over cities, and the shorter dwell per frequency.
- Keep public sharing (ListenToSpace) off in Japan for now, per upstream guidance.
