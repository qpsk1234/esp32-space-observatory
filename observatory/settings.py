"""settings.py: one place for all settings. Order: built-in defaults, config.json, .env, environment. Pure standard library.
Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only"""
import json, math, os, pathlib, re
ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULTS = dict(
    LAT=0.0, LON=0.0, ALT_KM=0.0,            # where the antenna is. Stays on this computer
    SERIAL_PORT="/dev/ttyACM0", ANTENNA=1,   # ANTENNA: 1 external connector, 0 ceramic antenna on the board; only for boards with an antenna switch
    REGION="US",                             # US, EU (ITU Region 1), APAC (ITU Region 3) or AU (Australia): which cellular bands are looked at
    SAT_FREQ_MHZ=1992.5,                     # where Direct to Cell satellites are listened for: 1992.5 MHz in the US, 1807.6 in the UK, other countries in docs/REGIONS.md
    SAT_FREQS_MHZ="",                        # local: several satellite frequencies, comma separated, visited in turn each round (Japan: 2112.5,2132.5,2167.5). Empty = SAT_FREQ_MHZ only
    CLOCK_PPM="", MAX_DIE_C="",              # CLOCK_PPM: crystal error of the board; empty = measure it on an LTE tower. MAX_DIE_C: pause at this chip temperature; empty = 65 for the C6, 68 for the S3
    HTTP_HOST="127.0.0.1", HTTP_PORT=8080, DATA_DIR="data",
    ALLOW_WEB_ORIGIN="",                     # one web page, for example https://listentospace.com, that may read this station in your browser, the place of the antenna included. Empty = none. It can never give orders
    ADDONS="",                               # optional external hardware, for example "rtlsdr,flipper" (docs/OPTIONAL_HARDWARE.md)
    SHARE_LISTENTOSPACE_PUBLIC="",           # 1 = share on ListenToSpace.com, public for everybody (docs/JOIN_LISTENTOSPACE.md). Empty or 0 = off
    SHARE_COARSE_GRID="",                    # only with the line above: also show this Maidenhead cell of four characters. Empty = no place
    AGGREGATOR_URL="", AGGREGATOR_TOKEN="",  # a private collector of your own or of friends, not ListenToSpace.com. Empty = this station reports to none
    SHARE_LOCATION_PRECISION="grid",         # grid: centre of a 0.5 degree cell, coarse: 5 degrees, none: no location at all
    STATION_NAME="", NETWORK_VIEW_URL="")    # NETWORK_VIEW_URL: show the stations of a collector without reporting to it

REGIONS = ("US", "EU", "APAC", "AU"); NAMES = dict(OBSERVATORY_HOST="HTTP_HOST", OBSERVATORY_PORT="HTTP_PORT", OBSERVATORY_REGION="REGION")      # the same settings under names that cannot be mistaken for those of another program


def load(environ=os.environ, root=ROOT):
    s = dict(DEFAULTS); f = root / "config.json"; given = {}
    if f.exists():
        data = json.loads(f.read_text())
        if not isinstance(data, dict): raise SystemExit("config.json: JSON object expected")
        given.update({NAMES.get(k, k): v for k, v in data.items() if not k.startswith("_")})
    if (root / ".env").exists():
        for line in (root / ".env").read_text().splitlines():
            line = line.strip()
            if line and line[0] != "#" and "=" in line:
                k, raw = line.split("=", 1); v = raw.strip()
                if len(v) >= 2 and v[0] in "\"'" and v[0] in v[1:]: v = v[1:v.index(v[0], 1)]
                else: v = raw.split(" #", 1)[0].strip().strip("\"'")
                given[NAMES.get(k.strip(), k.strip())] = v
    unknown = set(given) - set(DEFAULTS)
    if unknown: raise SystemExit("unknown setting: " + ", ".join(sorted(unknown)))
    given.update({k: environ[k] for k in DEFAULTS if k in environ}); given.update({k: environ[n] for n, k in NAMES.items() if n in environ})
    if isinstance(given.get("SAT_FREQ_MHZ"), str) and "," in given["SAT_FREQ_MHZ"]:
        given.setdefault("SAT_FREQS_MHZ", given.pop("SAT_FREQ_MHZ"))   # a list written into the single-frequency setting
    for k, v in given.items():
        d = DEFAULTS[k]
        if not isinstance(d, str):
            if isinstance(v, bool): raise SystemExit("%s: %r is not a number" % (k, v))
            try: x = type(d)(v)
            except (ValueError, TypeError): raise SystemExit("%s: %r is not a number" % (k, v)) from None
            if isinstance(x, float) and not math.isfinite(x): raise SystemExit("%s: %r is not a number" % (k, v))
            s[k] = x
        else: s[k] = str(v)
    if not (-90 <= s["LAT"] <= 90 and -180 <= s["LON"] <= 180): raise SystemExit("LAT is -90 to 90, LON is -180 to 180")
    if not (-1 <= s["ALT_KM"] <= 100): raise SystemExit("ALT_KM is -1 to 100")
    if s["ANTENNA"] not in (0, 1): raise SystemExit("ANTENNA is 0 or 1")
    if not (0 <= s["HTTP_PORT"] <= 65535): raise SystemExit("HTTP_PORT is 0 to 65535")
    on = s["SHARE_LISTENTOSPACE_PUBLIC"].strip().lower()
    if on not in ("", "0", "false", "no", "1", "true", "yes"): raise SystemExit("SHARE_LISTENTOSPACE_PUBLIC is 1 or 0")
    s["SHARE_LISTENTOSPACE_PUBLIC"] = "1" if on in ("1", "true", "yes") else ""
    if not re.fullmatch(r"([A-R]{2}[0-9]{2})?", s["SHARE_COARSE_GRID"]): raise SystemExit("SHARE_COARSE_GRID is a Maidenhead cell of four characters, for example FM18")
    for k, lo, hi in (("CLOCK_PPM", -500, 500), ("MAX_DIE_C", 20, 100)):
        if s[k] != "":
            try: x = float(s[k])
            except ValueError: raise SystemExit("%s: %r is not a number" % (k, s[k])) from None
            if not (math.isfinite(x) and lo <= x <= hi): raise SystemExit("%s is %g to %g" % (k, lo, hi))
    if s["SHARE_LOCATION_PRECISION"] not in ("grid", "coarse", "none"): raise SystemExit("SHARE_LOCATION_PRECISION is grid, coarse or none")
    s["REGION"] = s["REGION"].upper() or "US"
    if s["REGION"] not in REGIONS: raise SystemExit("REGION is US, EU, APAC or AU. If another program uses that name in your environment, set OBSERVATORY_REGION")
    if not 1777 <= s["SAT_FREQ_MHZ"] <= 2924: raise SystemExit("SAT_FREQ_MHZ is a number from 1777 to 2924")      # the ESP32-C6; receiver.py checks what the connected chip can do
    if s["SAT_FREQS_MHZ"].strip():
        try: freqs = [float(x) for x in s["SAT_FREQS_MHZ"].split(",") if x.strip()]
        except ValueError: raise SystemExit("SAT_FREQS_MHZ is comma separated numbers, for example 2112.5,2132.5,2167.5") from None
        if not freqs or any(not math.isfinite(x) or not 1777 <= x <= 2924 for x in freqs): raise SystemExit("SAT_FREQS_MHZ numbers are from 1777 to 2924")
        s["SAT_FREQ_MHZ"] = freqs[0]
    if s["ALLOW_WEB_ORIGIN"] and not re.fullmatch(r"https://[a-z0-9-]+(\.[a-z0-9-]+)*(:[0-9]{1,5})?|http://localhost(:[0-9]{1,5})?", s["ALLOW_WEB_ORIGIN"]): raise SystemExit("ALLOW_WEB_ORIGIN is one address like https://listentospace.com, in small letters, without a path. http only for localhost, no *")
    s["DATA_DIR"] = str((root / s["DATA_DIR"]).resolve()); return s
