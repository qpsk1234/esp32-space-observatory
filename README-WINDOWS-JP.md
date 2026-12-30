# Windowsネイティブ + Unit C6L 用メモ（ローカル改変版）

上流 esp32-space-observatory v1.6.8 は Windows 未対応。このブランチは以下のローカル改変入り。

- firmware/fs_ext.h: FS_NO_RF_SWITCH 定義（Unit C6L はアンテナ固定、XIAO のアンテナ切替 GPIO3/14 を触らない）
- observatory/receiver.py: Windows ではデコーダを .exe 付きで起動
- decoders/nr/nrmib.py: Windows では polar_scl.dll を読む
- observatory/member_sender.py: Unix 専用フラグ O_NOFOLLOW/O_NONBLOCK をガード
- decoders/win_compat.h: MinGW にない CMPLXF マクロの補完（再ビルド時用）
- decoders/*.exe, decoders/nr/polar_scl.dll: MinGW-w64 でクロスコンパイル済み（静的リンク、依存は KERNEL32/msvcrt のみ）

## 手順（PowerShell）

1. Python 3.11 以上を入れる（python.org 版。Microsoft Store 版でも可）
2. このフォルダで:
   py -m venv .venv
   .venv\Scripts\Activate.ps1   （弾かれたら Set-ExecutionPolicy -Scope CurrentUser RemoteSigned）
   pip install -r requirements.txt
3. まずデモ: python observatory\server.py --demo  → http://127.0.0.1:8080/
4. 実機: .env.example を .env にコピーして編集
   REGION=APAC
   SAT_FREQ_MHZ=2112.5
   SAT_FREQS_MHZ=2112.5,2132.5,2167.5   （複数バンドを回す場合。SAT_FREQ_MHZ 側にカンマ区切りで書いても可）
   ANTENNA=0
   SERIAL_PORT=COMx   （デバイスマネージャーで確認）
   LAT/LON は町レベルで十分（.env は公開しない）
5. C6L に専用ファームウェアを焼いた状態で USB 接続し:
   python observatory\server.py
   → http://127.0.0.1:8080/

## 注意
- 日本の Starlink Direct 下り 2110-2115MHz（中心 2112.5）での復号実績は未報告。都市部では地上 Band 1 基地局が支配的な可能性あり。
- デコーダ exe は未署名。SmartScreen/Defender に止められたら「詳細情報→実行」。
- Web 画面にログインはない。既定は localhost のみ。LAN 公開（--host 0.0.0.0）は信頼できるネットワーク内だけ。

- SAT_FREQS_MHZ（ローカル追加）: 日本の3社D2C（KDDI 2112.5 / docomo 2132.5 / SoftBank 2167.5MHz）を1周期で順に回す。ブラインド段階でSIB1まで読めた周波数は追撮を省いて次へ進む。開始周波数は周期ごとにずれる。公開共有は上流案内により当面オフ。
