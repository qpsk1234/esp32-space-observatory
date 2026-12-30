# Unit C6L adaptation notes (local, 2026-12-28)

## Board differences vs Seeed XIAO ESP32-C6 (reference board)
- Same ESP32-C6, native USB Serial/JTAG on GPIO12/13, flash 16MB (XIAO: 4MB). Partition table from ESP-SDR defaults fits either way.
- No antenna switch: 2.4 GHz RP-SMA whip is hard-wired to the Wi-Fi RF path. XIAO firmware drives GPIO3 (switch power) and GPIO14 (antenna select); on Unit C6L GPIO3 is the PI4IOE5V6408 IO-expander INT line, so that code must not run.
- Modification made: firmware/fs_ext.h defines FS_NO_RF_SWITCH, so FS_SWITCH=0, FSID reports has_rf_switch=0, ANT 1/2 are refused, ANT 0 accepted. Host side (observatory/receiver.py, decoders/bands.py) already handles switch-less boards: no antenna-off control sweep, second sweep offset +0.5 MHz instead.
- SX1262 LoRa side is unused by this firmware; its RF switch/LNA stay unpowered (IO expander untouched).

## Host config for Japan (.env)
REGION=APAC
SAT_FREQ_MHZ=2112.5
ANTENNA=0
SERIAL_PORT=<port>
LAT/LON=<set locally, town-level is enough>

Japan Starlink Direct downlink is 2110-2115 MHz (Band 1, KDDI), centre 2112.5 MHz.
Unverified: no reported decode outside US 1992.5 MHz; urban Band 1 ground towers may dominate.
