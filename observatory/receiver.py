"""receiver.py: the live receiver. Talks to an ESP32-C6 or ESP32-S3 with the firmware of this repository, records, runs the decoders and hands records to a store.

One round, about 40 s: temperature and transmit audit; 16 s on the satellite frequency, 1992.5 MHz unless SAT_FREQ_MHZ says otherwise (4 s blind, then one snapshot every 40 ms exactly on SIB1 of the best cell);
panoramas of 2.4 GHz and three other bands, each with the antenna and with the antenna switch released (a board without a switch has no such control, see decoders/bands.py); one 6 s look for LTE and 5G cells; 3 s of Bluetooth LE advertising.
Which panoramas and cell frequencies: REGION, tables REGIONS in decoders/bands.py and SEARCH here.
Receive only: the firmware has no command that transmits, and this program stops for good if its audit counters ever move.
Needs pyserial and the compiled decoders (make -C decoders). Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only"""
import datetime, json, math, os, pathlib, re, statistics, struct, subprocess, sys, threading, time, zlib
DEC = pathlib.Path(__file__).resolve().parent.parent / "decoders"; sys.path.insert(0, str(DEC))
import bands, rrc, sched_sib1, sib1_check                                # noqa: E402
HDR = struct.Struct("<IIQQIIHHBBBBhhII"); MAGIC = struct.pack("<I", 0x31425346)
MAX_DIE_C = dict(esp32c6=65.0, esp32s3=68.0)                               # firmware fs_ext.h stops a recording at 73 C on both chips; keep a comfortable margin below 73 C without muting warm rooms
FRAMES, BLIND, LOCKED = 450, 110, 280; TB = [16380, 6, 4, 15]            # samples, 16 MS/s, 4 bit, automatic scale
# where cells are looked for, 6.9 MHz to both sides; from which MHz on the 5G synchronisation signal has 30 kHz spacing (TS 38.104 table 5.4.3.3-1: Bands 40 and 41, not Band 7); names of the bands
SEARCH = dict(US=[*range(1936, 1990, 12), *range(2116, 2180, 12), 2355, *range(2502, 2684, 12)], EU=[*range(1811, 1880, 12), *range(2116, 2170, 12), *range(2626, 2690, 12)], APAC=[*range(1811, 1880, 12), *range(2116, 2170, 12), *range(2307, 2400, 12), *range(2502, 2684, 12)], AU=[*range(1811, 1880, 12), *range(2116, 2170, 12), *range(2626, 2690, 12)])
SCS30 = dict(US=2490, EU=9999, APAC=2290, AU=9999); B1, B3, B41 = (2110, 2170, "2.1 GHz (1)"), (1805, 1880, "1.8 GHz (3)"), (2496, 2690, "2.5 GHz (41)")
CELLULAR = dict(US=((1930, 1995, "PCS (2/25)"), (2110, 2200, "AWS (4/66)"), (2350, 2360, "WCS (30)"), B41), EU=(B3, B1, (2620, 2690, "2.6 GHz (7)")), APAC=(B3, B1, (2300, 2400, "2.3 GHz (40)"), B41), AU=(B3, B1, (2620, 2690, "2.6 GHz (7)")))
BLE = ((37, 2404), (38, 2428), (39, 2478))


def utc(t=None): return datetime.datetime.fromtimestamp(time.time() if t is None else t, datetime.UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
def log(*a): print(utc()[11:19], *a, flush=True)
def finite(v): return v if isinstance(v, (int, float)) and math.isfinite(v) else None


def epoch(s):
    """the seconds of a time that utc() wrote; 0, which is long ago, if it is none"""
    try: return datetime.datetime.fromisoformat(s).timestamp()
    except (TypeError, ValueError, OverflowError): return 0.0


def at_160_mhz(b, mhz):
    """a snapshot whose start time and duration were counted at another CPU clock, counted at 160 MHz (to 6 ns, a tenth of a sample)"""
    h = list(HDR.unpack_from(b)); h[2], h[4] = (h[2] * 160 + mhz // 2) // mhz, h[4] * 160 // mhz; b = HDR.pack(*h) + b[HDR.size:-4]; return b + struct.pack("<I", zlib.crc32(b))


def tuning(lo):
    """the commands that put the LO on lo MHz. Below 1842 MHz FREQ alone does not: it says OK, but leaves the 5/6 divider off (rx_lo.h of ESP-SDR), and without it the oscillator does not reach that far down.
    An ESP32-S3 then stood at 2195 MHz, whatever the number. SY, in every firmware of this repository, sets oscillator and divider directly; that holds until the next FREQ or panorama"""
    return ("FREQ %d" % lo, "SY %d 1" % (1200 * lo)) if lo < 1842 else ("FREQ %d" % lo,)


class Audit(Exception): "the firmware reported a transmit attempt, or is not the receive-only firmware"


class Orders:
    """what the page may ask for: which band to look at. Nothing else exists, in particular nothing that transmits"""
    HOLD = 600

    def __init__(s, region="US", sat=1992.5): s.lock, s.band, s.t, s._paused, s.region, s.sat = threading.Lock(), "auto", 0.0, False, region, "%.10g" % sat; s.board("esp32c6")
    @property
    def paused(s):
        with s.lock: return s._paused
    @paused.setter
    def paused(s, v):
        with s.lock: s._paused = bool(v)
    def board(s, chip):
        with s.lock: s.BANDS = ("auto", s.sat, *bands.heard_by(chip, s.region)); s.band = s.band if s.band in s.BANDS else "auto"
    def focus(s, band):
        with s.lock:
            if band not in s.BANDS: raise ValueError("band: one of " + ", ".join(s.BANDS))
            s.band, s.t = band, time.time()
    def now(s):
        with s.lock: return s.band if s.band != "auto" and time.time() - s.t < s.HOLD else "auto"


class Board:
    def __init__(s, port):
        try: from serial import Serial                                    # only the live receiver needs it. There is another package named "serial", without a Serial
        except ImportError: raise ImportError("pyserial is missing in this Python. Run scripts/update.sh, then start with .venv/bin/python3 observatory/server.py") from None
        s._boot_tones = None                                              # boot_cal_tones of this connection, from its first audit
        p = Serial(); p.port, p.baudrate, p.timeout, p.rts, p.exclusive = port, 921600, 0.2, False, True; p.open()      # exclusive: two programs on one port would take each other's bytes
        try:
            try: p.dtr = False
            except OSError: pass                                          # a pseudo terminal has no such line
            s.p, s.buf = p, bytearray(); time.sleep(0.3); p.reset_input_buffer()
            for _ in range(5):
                n = b"SYNC %d" % (int(time.time() * 1000) % 10 ** 9); p.write(b"\n" + n + b"\n"); e = time.time() + 1.5; b = b""
                while time.time() < e and n not in b: b += p.read(max(1, p.in_waiting))
                if n in b: time.sleep(0.05); p.reset_input_buffer(); return s.identify()
            raise TimeoutError("no answer on %s: is the firmware of this repository on the board?" % port)
        except Exception: p.close(); raise

    def identify(s):
        """which chip, how fast its cycle counter runs, and whether it has an antenna switch. Firmware v1.2.0 and older does not say, and is only for the C6, which has one"""
        s.fsid = s.cmd("FSID"); d = dict(re.findall(r"(\w+)=(\S+)", s.fsid)); s.chip, s.mhz = d.get("chip", "?"), int(d.get("cpu_mhz", 160)); s.switch = d.get("has_rf_switch", str(int(s.chip == "esp32c6"))) == "1"

    def antenna(s, n):
        if s.switch: s.cmd("ANT %d" % n)

    def line(s, timeout=20.0):
        e = time.time() + timeout
        while time.time() < e:
            i = s.buf.find(b"\n")
            if i < 0: s.buf += s.p.read(max(1, s.p.in_waiting)); continue
            l = bytes(s.buf[:i]); del s.buf[:i + 1]
            if l.strip(): return l.decode("latin1").strip()
        raise TimeoutError("no reply")

    def cmd(s, c):
        s.p.write(c.encode() + b"\n"); r = s.line()
        if r.startswith("ERR"): raise RuntimeError("%s: %s" % (c, r))
        return r

    def temp(s):
        parts = s.cmd("TEMP").split()
        if len(parts) < 2: raise ValueError("TEMP: " + " ".join(parts))
        return float(parts[1])

    def audit(s):
        """the transmit counters. After its start the firmware never changes boot_cal_tones, so another number than at the first audit of this connection means that the board started again unasked"""
        a = s.cmd("TXAUDIT"); m = re.search(r"rx_only=1 boot_cal_tones=(\d+) after_boot_blocked=(\d+)", a)
        if not m or int(m[2]): raise Audit(a)
        n = int(m[1]); s._boot_tones = n if s._boot_tones is None else s._boot_tones
        if n != s._boot_tones: raise Audit("%s, but boot_cal_tones was %d before: the board restarted" % (a, s._boot_tones))
        return dict(rx_only=True, boot_cal_tones=n, after_boot_blocked=int(m[2]))

    def burst(s, f, frames, timing=(800000, 0, 0, 197920)):
        """timed snapshots into file f; returns how many arrived whole. Times, here and in the file, are in cycles of 160 MHz whatever the chip: the decoders know nothing else"""
        T = ((timing[0] << 16) + timing[1]) * s.mhz // 160; s.p.write(("TB " + " ".join(map(str, [frames] + TB + [T >> 16, T & 65535] + [t * s.mhz // 160 for t in timing[2:]])) + "\n").encode()); good = 0; last = time.time()
        while True:
            d = s.p.read(4096); now = time.time()
            if d: s.buf += d; last = now
            elif now - last > 6: raise TimeoutError("capture stalled after %d frames" % good)
            while True:
                if s.buf[:4] == MAGIC:
                    if len(s.buf) < HDR.size: break
                    n = HDR.size + HDR.unpack_from(s.buf)[15] + 4
                    if n > 70000: del s.buf[:4]; continue
                    if len(s.buf) < n:
                        j = s.buf.find(b"\nTBEND ")
                        if j >= 0 and s.buf.find(b"\n", j + 1) >= 0: del s.buf[:4]; continue
                        break
                    b = bytes(s.buf[:n])
                    if zlib.crc32(b[:-4]) != struct.unpack("<I", b[-4:])[0]: del s.buf[:4]; continue
                    del s.buf[:n]; b = b if s.mhz == 160 else at_160_mhz(b, s.mhz); f.write(b"F" + struct.pack("<Id", n + 8, now) + b); good += 1; continue
                i, j = s.buf.find(MAGIC), s.buf.find(b"\nTBEND "); e = -1 if good else s.buf.find(b"ERR ")
                if e >= 0:
                    k = s.buf.find(b"\n", e)
                    if k >= 0: msg = s.buf[e:k].decode("latin1").strip(); del s.buf[:k + 1]; raise RuntimeError(msg)
                if j >= 0 and (i < 0 or j < i):
                    k = s.buf.find(b"\n", j + 1)
                    if k < 0: break
                    l = s.buf[j + 1:k].decode("latin1").strip(); del s.buf[:k + 1]
                    if not l.endswith("tones_after=0"): raise Audit(l)
                    return good
                if i < 0: del s.buf[:max(0, len(s.buf) - 16)]; break
                del s.buf[:i]


EXE = ".exe" if sys.platform == "win32" else ""   # Windows build of the decoders (MinGW); plain names elsewhere


def tool(name, *a, timeout=180, **env):
    r = subprocess.run([str(DEC / (name + EXE)), *map(str, a)], capture_output=True, text=True, timeout=timeout, env={**os.environ, **env})
    if r.returncode: raise ValueError(name + ": " + r.stderr.strip()[-200:])
    return json.loads(r.stdout)


def block(c, k):
    """the message behind c[k + "_hex"], whose CRC-24A already passed, if it parses completely with zero padding"""
    hx = c.get(k + "_hex")
    if not hx: return None
    try: m = rrc.message(hx); b = m if k == "sib1" else m["sib_TypeAndInfo"][0]; ok = m["padding_all_zero"] and b["type"] == ("SystemInformationBlockType1" if k == "sib1" else k)
    except (AssertionError, IndexError, KeyError, ValueError): ok = False
    if not ok: return None
    if k != "sib1": return b
    return dict(plmns=[p["mcc"] + "-" + p["mnc"] for p in m["plmn_IdentityList"]], tac=m["trackingAreaCode"], cell_id_hex=m["cellIdentity_hex"], enb_id=m["enb_id"], band=m["freqBandIndicator"], q_rx_lev_min_dbm=m["q_RxLevMin_dBm"], raw_hex=hx, dci_1a_confirmed=c.get("dci_1a_confirmed"))


def band_name(f, region="US"): return next((n for a, z, n in CELLULAR[region] if a <= f <= z), "?")


# The crystal is measured on LTE towers: at the first start, and again before a round when that was CAL_AGE seconds ago, the chip is CAL_WARM degrees warmer or colder than then, or no tower was found yet.
# Again means CAL_TUNINGS tunings at a time, CAL_RETRY seconds apart: satellites hardly wait. The towers of the normal looks count as well, with a MIB of CAL_SIGMA and an error that a crystal can have, CAL_MAX ppm.
# A new value is used when it is CAL_STEP ppm away from the old one: each change moves all Doppler, 1 ppm by 2 kHz
CAL_AGE, CAL_WARM, CAL_TUNINGS, CAL_RETRY, CAL_SIGMA, CAL_MAX, CAL_STEP = 6 * 3600, 10.0, 3, 1800, 12.0, 60.0, 0.5


class Receiver:
    """emit(record): called for every result. stop: threading.Event"""
    def __init__(s, cfg, emit, orders=None, stop=None):
        s.region, s.mhz = cfg["REGION"], cfg["SAT_FREQ_MHZ"]
        s.freqs = [float(x) for x in str(cfg.get("SAT_FREQS_MHZ", "")).split(",") if x.strip()] or [s.mhz]
        s.lo = math.floor(s.mhz + 4.5); s.cfg, s.emit, s.orders, s.stop = cfg, emit, orders or Orders(s.region, s.mhz), stop or threading.Event(); s.dir = pathlib.Path(cfg["DATA_DIR"]); s.dir.mkdir(mode=0o700, parents=True, exist_ok=True); s.k, s.round_no, s.looks = 0, 0, 1; s.homes, s.named, s.padded = [], {}, {}      # k counts dwells (one per frequency), round_no counts rounds: rotation must key on the latter, or the start frequency never moves
        f = s.dir / "clock.json"; s.ppm, s.clock = None, "not measured"; s.source, s.cal_t, s.cal_temp, s.cal_mib = "uncalibrated", None, None, None; s.towers, s.asked, s.turn = [], -math.inf, 0
        if cfg["CLOCK_PPM"] != "": s.ppm, s.clock, s.source = float(cfg["CLOCK_PPM"]), "set by CLOCK_PPM", "manual"
        elif f.exists():
            try:
                q = json.loads(f.read_text()); v = float(q["ppm"])
                if abs(v) <= CAL_MAX: s.ppm, s.clock = v, "measured " + str(q.get("measured_utc", ""))[:10]; s.source, s.cal_t, s.cal_temp, s.cal_mib = "cached-4g", epoch(q.get("measured_utc")), finite(q.get("die_temp_c")), finite(q.get("mib_sigma"))
            except (OSError, ValueError, KeyError, TypeError): log("ignoring corrupt clock.json")
        missing = [n for n in ("c6_live_det", "c6_band_det", "nr_sync", "tower_sib1") if not (DEC / (n + EXE)).exists()]
        if missing: raise SystemExit("decoders not built: run  make -C decoders")

    def cal(s):
        """about the crystal correction in use. cal_source: manual (CLOCK_PPM), 4g-tower (measured since the start), cached-4g (clock.json) or uncalibrated (0 is assumed); seconds since a tower gave or confirmed it, the MIB of that tower, and the error by the last towers"""
        return dict(cal_source=s.source, cal_age_s=None if s.cal_t is None else max(0, round(time.time() - s.cal_t)), cal_tower_mib=s.cal_mib, cal_tower_ppm=round(statistics.median(s.towers), 2) if s.towers else None)

    def health(s, state, what=None, **k): s.emit(dict(type="health", ts_utc=utc(), state=state, what=what, port=s.cfg["SERIAL_PORT"], clock_ppm=s.ppm, clock=s.clock, **s.cal(), **k))

    def suit(s, chip):
        """what this chip can tune to: the cell frequencies, and the satellite frequency or a clear message"""
        a, z = bands.reach(chip); s.search = [f for f in SEARCH[s.region] if a <= f <= z]
        for f in s.freqs:
            if not a <= math.floor(f + 4.5) <= z: raise ValueError("SAT_FREQ_MHZ %.10g cannot be received with the %s, only %.1f to %.1f" % (f, chip, a - 4.5, z - 4.5))

    def record(s, name, frames, lo, bw=14, gain=75):
        s.b.antenna(s.cfg["ANTENNA"])
        for c in ("BANDWIDTH %d" % bw, "FREQ 2437", "GAIN MANUAL %d" % gain, *tuning(lo)): s.b.cmd(c)
        p, t = s.dir / name, time.time()
        with open(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f: n = s.b.burst(f, frames)
        if n < 0.8 * frames: raise RuntimeError("short capture, %d of %d" % (n, frames))
        return str(p), t

    def release(s):
        """antenna switch as after power-up, port closed: another program may have the board"""
        if s.b:
            b, s.b = s.b, None
            try: b.antenna(0)
            except Exception: pass
            try: b.p.close()
            except Exception: pass

    def calibrate(s):
        """the crystal may be off by 10 ppm, 20 kHz up here, and the satellite search covers 6 kHz. An LTE tower is an excellent clock: try every error until its MIB decodes. One ESP32-S3 board was 26 to 30 ppm off, so other chips are searched to 40.
        The first start tries every tuning. After that there is a value to work with, so only a few are tried at a time, those with known cells first, and if none answers that value stays"""
        far = 12 if s.b.chip == "esp32c6" else 40; first, s.asked = s.ppm is None, time.monotonic(); todo = list(dict.fromkeys(s.homes + s.search))
        if not first: n = s.turn % len(todo); todo = (todo[n:] + todo[:n])[:CAL_TUNINGS]; s.turn = n + CAL_TUNINGS
        for lo in todo:
            if s.stop.is_set() or s.orders.paused: return
            s.health("calibrating" if first else "receiving", "crystal error, LTE towers near %d MHz" % lo, **s.vital)      # later it is part of a round: any other state would end the window that member_sender.py counts
            p, _ = s.record("scan.bin", 60, lo); scan = lambda q: tool("c6_band_det", "lte", p, lo, q)
            z, q0 = max((((scan(q)["pss_top"] or [[0, 0.0]])[0][1], q) for q in range(-far, far + 1, 4)))      # synchronisation signal alone: tolerant, fast
            if z < 10: continue
            C = s.clocks([c for q in range(q0 - 4, q0 + 5) for c in scan(q)["cells"]], 0.0 if first else CAL_SIGMA)
            if C:
                c = max(C, key=lambda c: c["mib_sigma"]); s.turn, s.towers = 0, [c["clock_ppm"]]; s.measured(c["clock_ppm"], c["mib_sigma"]); log("crystal error %.1f ppm" % s.ppm)
                if lo not in s.homes: s.homes.append(lo)
                return
        if s.stop.is_set() or s.orders.paused: return                     # interrupted, not finished
        if first: s.ppm, s.clock = 0.0, "assumed, no tower found"; log("no LTE tower found, crystal error assumed 0 ppm; set CLOCK_PPM if you know it")
        else: log("no LTE tower near", todo, "MHz, crystal error stays %.1f ppm, %s" % (s.ppm, s.clock))

    def clocks(s, cells, sigma=0.0):
        """those that can serve as a clock: LTE cells with a MIB and a believable error. Not on the satellite frequency: there it may be a satellite, and its Doppler would be taken for an error of the crystal"""
        return [c for c in cells if c["tier"] == "MIB" and c["mib_sigma"] >= sigma and abs(c["clock_ppm"]) <= CAL_MAX and all(abs(c["fc_mhz"] - f) > 2.5 for f in s.freqs) and not (s.region == "AU" and 2620 <= c["fc_mhz"] <= 2630)]

    def measured(s, ppm, sigma):
        """a tower gave this value or confirmed it. Also kept for the next start"""
        s.ppm, s.clock = ppm, "measured " + utc()[:10]; s.source, s.cal_t, s.cal_temp, s.cal_mib = "4g-tower", time.time(), s.vital["die_temp_c"], sigma; tmp = s.dir / "clock.json.tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as h: h.write(json.dumps(dict(ppm=ppm, measured_utc=utc(s.cal_t), mib_sigma=sigma, die_temp_c=s.cal_temp)))
        os.replace(tmp, s.dir / "clock.json")

    def follow(s, cells):
        """a normal look at LTE cells also shows how the crystal ages and warms up: the median of the last five strong towers. CLOCK_PPM is never changed"""
        C = s.clocks(cells, CAL_SIGMA)
        if not C or s.source == "manual": return
        s.towers = (s.towers + [c["clock_ppm"] for c in C])[-5:]; m = round(statistics.median(s.towers), 2); new = s.source == "uncalibrated" or round(abs(m - s.ppm), 2) >= CAL_STEP
        if new: log("crystal error %.1f ppm by LTE towers, until now %.1f, %s" % (m, s.ppm, s.clock))
        s.measured(m if new else s.ppm, max(c["mib_sigma"] for c in C))

    def due(s):
        """is it time to look for a tower again? Not while the normal looks find one"""
        return s.source != "manual" and time.monotonic() - s.asked >= CAL_RETRY and (s.source == "uncalibrated" or time.time() - s.cal_t > CAL_AGE or s.cal_temp is not None and abs(s.vital["die_temp_c"] - s.cal_temp) >= CAL_WARM)

    def satellites(s, mhz=None):
        mhz = s.mhz if mhz is None else mhz; lo = math.floor(mhz + 4.5)
        s.health("receiving", "%s MHz satellites" % ("%.10g" % mhz), **s.vital); p, t0 = s.record("sat.bin", BLIND, lo); mode, hits = "blind", None; first = None; env = {}; look = lambda **e: tool("c6_live_det", p, "%.3f" % s.ppm, "%.10g" % mhz, **e)
        with open(p, "ab") as f:
            try: first = look(); plan = sched_sib1.plan(p, first, s.ppm, mhz=mhz)
            except ValueError: plan = None
            if first and any(c.get("sib1_hex") for c in first.get("cells", ())):
                mode = "blind, SIB1 already read"   # this carrier is done; move to the next frequency
            elif plan: _, cell, timing, n = plan; s.b.burst(f, LOCKED, timing); f.flush(); w, _, m = sched_sib1.verify_hits(cell, s.ppm, sched_sib1.read_cycles(p)[n:]); mode, hits, env = "locked 40 ms", [w, m], dict(SIB_MIN="8.0")
            else: s.b.burst(f, FRAMES - BLIND)
        try: D = look(**env)
        except ValueError as e: log(e); D = dict(cells=[], span_s=None)
        by = {c["pci"]: c for c in D["cells"]}
        for c in (first or {}).get("cells", ()):                          # a beam may have ended before the second part
            if c["pci"] not in by: D["cells"].append(c)
            elif c["sib1_hex"] and not by[c["pci"]]["sib1_hex"]: by[c["pci"]].update({k: c[k] for k in ("sib1_hex", "dci_1a_confirmed", "sib2_hex", "sib3_hex")})
        s.k += 1; s.emit(dict(type="sat_dwell", ts_utc=utc(t0), dwell=s.k, mode=mode, locked_hits=hits, cells=len(D["cells"]), span_s=D["span_s"]))
        for c in D["cells"]: s.emit(dict(type="sat_detection", ts_utc=utc(c["utc_of_frame"]), doppler_utc=utc(c["utc_of_doppler"]), clock_ppm=s.ppm, clock=s.clock, **s.cal(), dwell=s.k, fc_mhz=mhz, **{k: c[k] for k in ("pci", "mib_sigma", "pbch", "sss_sigma", "crs_z", "doppler_hz", "drift_hz_s", "delay_us", "frame_number", "rb", "ports")}, sib1=block(c, "sib1"), sib2=block(c, "sib2"), sib3=block(c, "sib3")))
        log("satellites:", mode, hits or "", [(c["pci"], c["mib_sigma"], bool(c["sib1_hex"])) for c in D["cells"]])

    def survey(s):
        warm = lambda: s.stop.is_set() or s.orders.paused or s.b.temp() >= s.hot - 1; slow = [k for k in bands.heard_by(s.b.chip, s.region) if k != "2400-2484"]; pin = s.orders.now(); todo = ["2400-2484"] + slow[s.round_no % 2::2]
        if pin == s.orders.sat: return
        if pin in bands.BANDS: todo = [pin] + [k for k in todo if k != pin][:2]
        for key in todo:
            if warm(): return
            s.health("receiving", key + " MHz", **s.vital); t = time.time()
            try: m = bands.measure(s.b, key, s.cfg["ANTENNA"])
            except bands.AuditError as e: raise Audit(str(e)) from None
            s.emit(dict(ts_utc=utc(t), **m)); s.b.audit()
        if warm(): return
        home = s.homes and s.round_no % 2; s.looks += not home; lo = s.homes[s.round_no // 2 % len(s.homes)] if home else s.search[s.looks % len(s.search)]; s.health("receiving", "LTE and 5G cells near %d MHz" % lo, **s.vital); p, t = s.record("scan.bin", 170, lo)
        L = tool("c6_band_det", "lte", p, lo, "%.3f" % s.ppm)["cells"]; N = tool("nr_sync", p, lo, "%.3f" % s.ppm, 30 if lo > SCS30[s.region] else 15)["cells"]
        for c in L: s.emit(dict(type="cell", tech="LTE", ts_utc=utc(t), band=band_name(c["fc_mhz"], s.region), **c))
        for c in N: s.emit(dict(type="cell", tech="5G NR", ts_utc=utc(t), band=band_name(c["fc_mhz"], s.region), **c))
        s.follow(L)
        if (L or N) and lo not in s.homes: s.homes.append(lo)
        if any(c["tier"] == "MIB" and c["bw_mhz"] >= 10 and time.time() - s.named.get((c["fc_mhz"], c["pci"]), 0) > 3600 for c in L):
            before = dict(s.padded)
            for c in tool("tower_sib1", p, lo, "%.3f" % s.ppm)["cells"]:
                if not c.get("raw_hex"): continue
                try: o = sib1_check.check(c["raw_hex"])
                except (AssertionError, IndexError, KeyError, ValueError): continue
                if o["clean_end"] and not o["valid_sib1"]:      # nonzero padding: only if an earlier recording gave the same bytes
                    s.padded[c["fc_mhz"], c["pci"]] = c["raw_hex"]; o["valid_sib1"] = before.get((c["fc_mhz"], c["pci"])) == c["raw_hex"]
                if o["valid_sib1"]: s.named[c["fc_mhz"], c["pci"]] = time.time(); s.emit(dict(type="cell_sib1", ts_utc=utc(t), **{k: c[k] for k in ("fc_mhz", "pci", "plmns", "tac", "cell_id_hex", "enb_id", "raw_hex")}))
        log("cells near", lo, [(c["fc_mhz"], c["pci"], c["tier"]) for c in L + N]); s.b.audit()
        if warm(): return
        ch, lo = BLE[s.round_no % 3]; s.health("receiving", "Bluetooth LE channel %d" % ch, **s.vital); p, t = s.record("scan.bin", 80, lo, gain=55); D = tool("c6_band_det", "ble", p, lo, ch); s.emit(dict(type="ble", ts_utc=utc(t), **{k: D[k] for k in ("channel", "listen_ms", "sync", "crc_ok", "types", "companies", "services")}))

    def run(s, rounds=None):
        """until stop is set, or for a number of rounds (then errors are not hidden)"""
        s.b = None
        try:
            while not s.stop.is_set() and (rounds is None or s.k < rounds):
                try:
                    if s.orders.paused: s.release(); s.health("paused", "serial port released"); s.stop.wait(2); continue
                    if s.b is None: s.b = Board(s.cfg["SERIAL_PORT"]); s.b.audit(); s.suit(s.b.chip); s.orders.board(s.b.chip); s.hardware = dict(chip=s.b.chip, antenna_switch=s.b.switch); s.hot = float(s.cfg["MAX_DIE_C"] or MAX_DIE_C.get(s.b.chip, 65.0)); log("connected:", s.b.fsid)
                    s.vital = dict(die_temp_c=s.b.temp(), tx_audit=s.b.audit(), **s.hardware)
                    if s.vital["die_temp_c"] >= s.hot: s.health("cooling", "paused to cool down (resumes below %g °C)" % s.hot, max_die_c=s.hot, **s.vital); s.stop.wait(35); continue
                    if s.ppm is None or s.due(): s.calibrate(); continue
                    n = s.round_no % len(s.freqs)
                    for mhz in s.freqs[n:] + s.freqs[:n]: s.satellites(mhz)
                    s.round_no += 1
                    s.survey(); s.health("idle", die_temp_c=s.b.temp(), tx_audit=s.b.audit()); s.stop.wait(1 if rounds else 3)
                except Audit as e: s.health("stopped", "transmit audit failed: %s" % e); log("STOP:", e); raise SystemExit(7)
                except (ImportError, OSError, TimeoutError, RuntimeError, ValueError, subprocess.TimeoutExpired) as e:      # serial errors are OSError; ImportError: no pyserial
                    if rounds is not None: raise
                    log("error:", type(e).__name__, e); s.health("no board", str(e)[:120])
                    if s.b: s.b.p.close(); s.b = None
                    s.stop.wait(15)
        finally:
            for n in ("sat.bin", "scan.bin"): (s.dir / n).unlink(missing_ok=True)      # raw recordings can tell where they were made: none is kept
            s.release()
