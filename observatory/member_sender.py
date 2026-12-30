# Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only
"""Public, opt-in sharing with ListenToSpace.com: one small report every 10 minutes, only with --share-listentospace-public or SHARE_LISTENTOSPACE_PUBLIC=1. What is in it: docs/JOIN_LISTENTOSPACE.md"""
import datetime
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import sys
import statistics
import threading
import time

import attribution

HOST = 'listentospace.com'
REPORT = '/api/v1/report'
SLOT = 600
AUDIT_AGE = 120
BLOCK = 24  # windows, 4 h of UTC
NEAR = {'1805-1880', '1930-1990', '2110-2170', '2110-2180'}  # cellular bands beside the satellite frequency: same antenna, same switch
STATUS = {204: 'accepted for public sharing', 409: 'already accepted this window',
          401: 'credential expired or not enrolled', 404: 'network intake unavailable',
          400: 'summary rejected', 415: 'summary rejected', 429: 'rate limited',
          503: 'network intake unavailable'}
FAILURES = (OSError, ValueError, RuntimeError, http.client.HTTPException)


def window(slot):
    """when a ten-minute window begins, UTC"""
    return time.strftime('%H:%M', time.gmtime(slot * SLOT))


def reason(e):
    """Why enrolling or withdrawing failed, in words that can be posted in an issue: never a key, a path of this computer, or anything that the server wrote."""
    if isinstance(e, ssl.SSLError):  # an OSError as well, so it comes first
        return 'TLS: ' + ', '.join(filter(None, (getattr(e, 'reason', None) or type(e).__name__, getattr(e, 'verify_message', None))))
    if isinstance(e, OSError):
        what = e.strerror or ('timed out' if isinstance(e, TimeoutError) else type(e).__name__)
        return what if e.filename is None else 'station key folder: ' + what
    if isinstance(e, http.client.HTTPException):
        return 'no valid HTTP answer: ' + type(e).__name__
    return str(e)  # the messages of this file, and that there is no home directory


def _private(info, kind):
    """Owner-only check; Windows has no getuid and reports mode 0o777, so only the type is checked there
    (the credential lives under the user profile, whose ACLs are the protection)."""
    if not kind(info.st_mode): return False
    if sys.platform == 'win32': return True
    return info.st_uid == os.getuid() and not info.st_mode & 0o077


def credential(path):
    """An externally provisioned credential; don't follow symlinks or read shared files."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not _private(info, stat.S_ISREG):
            raise ValueError('unsafe credential permissions')
        raw = f.read(66)
    if not re.fullmatch(rb'[0-9a-f]{64}\r?\n?', raw):
        raise ValueError('invalid credential format')
    return raw.rstrip(b'\r\n').decode('ascii')


def submit(body, bearer, path=REPORT):
    # No redirect handler, response body handling, proxy discovery or environmental URL.
    # PROTOCOL_TLS_CLIENT verifies the peer and hostname; do not consult SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    conn = http.client.HTTPSConnection(HOST, 443, timeout=9, context=context)
    try:
        conn.request('POST', path, body=body, headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + bearer, 'Accept': 'application/json'})
        with conn.getresponse() as answer:
            return answer.status
    finally:
        conn.close()


def _create_private(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'wb') as out:   # binary: text mode would write CRLF on Windows
        out.write(value.encode('ascii') + b'\n'); out.flush(); os.fsync(out.fileno())


def _tighten(d):
    """Our own folder, but open to others (made by hand, or copied): 0700. Changes the opened folder and follows no link. What it cannot mend, auto_directory refuses."""
    if sys.platform == 'win32': return   # no O_DIRECTORY/fchmod/mode bits; profile ACLs apply
    try:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        st = os.fstat(fd)
        if st.st_uid == os.getuid() and st.st_mode & 0o077 and os.path.samestat(st, d.lstat()):
            os.fchmod(fd, 0o700)
    except OSError:
        pass
    finally:
        os.close(fd)


def auto_directory(*, create=True):
    d = Path.home() / '.config' / 'listentospace' / 'station'
    if create:
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        _tighten(d)
    info = d.lstat()
    if not _private(info, stat.S_ISDIR):
        raise ValueError('station credential directory must be private (mode 0700)')
    return d


def _register(proof, report):
    body = json.dumps({'v': 1, 'consent': True,
                       'report_digest': hashlib.sha256(bytes.fromhex(report)).hexdigest()},separators=(',', ':')).encode()
    return submit(body, proof, '/api/v1/enroll')


def _credential_pair(d):
    return credential(d / 'join.key'), credential(d / 'report.key')


def renew_enrollment(d):
    """Renew only a still-present pair; use one recoverable pending report key."""
    proof, report = _credential_pair(d)
    pending = d / 'report.pending'
    try:
        candidate = credential(pending)
    except FileNotFoundError:
        code = _register(proof, report)
        if code == 204:
            return
        if code != 409:
            raise ValueError(f'ListenToSpace enrollment returned HTTP {code}')
        if _credential_pair(d) != (proof, report):
            raise ValueError('station no longer opted in')
        try:
            _create_private(pending, secrets.token_hex(32))
        except FileExistsError:
            pass
        candidate = credential(pending)
    if _credential_pair(d) != (proof, report):
        raise ValueError('station no longer opted in')
    code = _register(proof, candidate)
    if code == 409:
        # This pending verifier is definitively unusable. Retain the one pending
        # pathname and advance it once, and only while the original pair exists.
        if _credential_pair(d) != (proof, report):
            raise ValueError('station no longer opted in')
        fresh = secrets.token_hex(32)
        _overwrite_key(pending, candidate, fresh)
        candidate = fresh
        if _credential_pair(d) != (proof, report):
            raise ValueError('station no longer opted in')
        code = _register(proof, candidate)
    if code != 204:
        raise ValueError(f'ListenToSpace enrollment returned HTTP {code}')
    if _credential_pair(d) != (proof, report):
        raise ValueError('station no longer opted in')
    _overwrite_key(d / 'report.key', report, candidate)
    pending.unlink(missing_ok=True)


def _overwrite_key(path, previous, replacement):
    # Open only the existing inode: never restore an unlinked opt-in pathname.
    fd = os.open(path, os.O_RDWR | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    try:
        st = os.fstat(fd)
        if (not _private(st, stat.S_ISREG)
                or not os.path.samestat(st, path.lstat())
                or os.read(fd, 66).rstrip(b'\r\n') != previous.encode('ascii')):
            raise ValueError('station credential changed')
        data = (replacement + '\n').encode('ascii')
        os.lseek(fd, 0, os.SEEK_SET)   # os.pwrite does not exist on Windows
        if os.write(fd, data) != len(data):
            raise OSError('short credential write')
        os.ftruncate(fd, len(data)); os.fsync(fd)
    finally:
        os.close(fd)


def open_enrollment(d):
    """-> the key for reports, and why ListenToSpace has not taken it yet (None: it has). Raises if something is wrong with the keys on this computer."""
    # Bootstrap is only reached for an explicit opt-in, the option or .env, never in the background.
    for f in (d / 'join.key', d / 'report.key'):
        try:
            _create_private(f, secrets.token_hex(32))
        except FileExistsError:
            pass
    _credential_pair(d)
    try:
        renew_enrollment(d)
    except FAILURES as e:  # no network yet, a clock not set yet, a busy site: no reason to keep the receiver off. Sender enrolls when a report gets 401
        return d / 'report.key', reason(e)
    return d / 'report.key', None


def withdraw_public():
    # Withdrawal never enrolls or renews a credential.
    d = auto_directory(create=False)
    return submit(b'{"v":4,"visibility":"withdraw"}', credential(d / 'report.key'))


def grid_centre(g):
    return (ord(g[1]) - 65) * 10 + int(g[3]) - 89.5, (ord(g[0]) - 65) * 20 + int(g[2]) * 2 - 179.0


def snr_db(r, el):
    """Strength of one decode in dB with the distance taken out, as if the craft stood 360 km straight above, using cell-centre elevation el (never antenna elevation). mib_sigma alone is no measure:
    it has a ceiling of sqrt(480 * pbch), and pbch, the blocks that the schedule happened to catch, runs from about 10 to 300 at one and the same signal."""
    m2, top = r['mib_sigma'] ** 2, 480 * r['pbch']
    s = 6371 * math.sin(math.radians(el))
    return 10 * math.log10(min(m2, top) / max(top - m2, 0.01 * top)) + 20 * math.log10((math.sqrt(s * s + 2 * 6371 * 360 + 360 ** 2) - s) / 360)


def utc_epoch(value):
    d = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
    if d.tzinfo is None:
        raise ValueError('naive timestamp')
    return d.timestamp()


class Sender:
    def __init__(self, token_path, grid, stop, centre=None):
        # centre(norad, t): elevation of a craft seen from the centre of the published cell, never from the antenna
        if grid is not None and not re.fullmatch(r'[A-R]{2}[0-9]{2}', grid):
            raise ValueError('use a four-character coarse Maidenhead grid')
        self.path = Path(token_path).expanduser()
        self.grid, self.stop, self.centre, self.clock_ok = grid, stop, centre, False
        self.lock = threading.Lock()
        self.health, self.audit_at, self.chip = 'offline', 0., None
        self.windows = {}
        self.blocks = {}  # only with a cell: 4 h block -> [windows, dwells, SIB1, strengths per band, antenna]
        self.sealed = 0  # first unsealed 4 h block; late emits for earlier blocks never mutate published numbers
        self.status, self.accepted_slot = 'waiting for live audited scans', None
        self.first_full = int(time.time()) // SLOT + 1
        self.enabled_file = False
        threading.Thread(target=self.run, name='listentospace-member', daemon=True).start()

    def read_status(self):
        with self.lock:
            return {'sharing': self.enabled_file, 'visibility': 'public', 'state': self.status,
                    'last_accepted_utc_slot': self.accepted_slot}

    def log(self, slot, text):
        print(time.strftime('%H:%M:%S', time.gmtime(time.time())), f'ListenToSpace public window {window(slot)}Z: {text}', flush=True)

    def send(self, body, bearer):
        """submit, and for the log why there was no answer"""
        self.failure = None
        try:
            return submit(body, bearer)
        except FAILURES as e:
            self.failure = reason(e)
            raise

    def observe(self, r):
        # Only connect this listener to the live Receiver emitter, never Store/replay/add-ons.
        k = r.get('type')
        if k not in ('health', 'sat_dwell', 'sat_detection', 'band'):
            return
        try:
            ts = utc_epoch(r['ts_utc'])
        except (KeyError, TypeError, ValueError, OverflowError):
            return
        now = time.time()
        if not 0 <= now - ts <= SLOT:
            return
        with self.lock:
            if k == 'health':
                self.health = r.get('state')
                if self.health not in ('receiving', 'idle'):
                    self.audit_at = 0.
                    self.windows.clear()
                    self.first_full = int(now) // SLOT + 1
                    self.status = 'receiver offline or paused'
                if 'chip' in r:
                    self.chip = r['chip']
                if 'clock' in r:
                    self.clock_ok = str(r['clock']).startswith(('measured', 'set by'))
                audit = r.get('tx_audit')
                if (isinstance(audit, dict) and audit.get('rx_only') is True
                        and type(audit.get('after_boot_blocked')) is int and audit['after_boot_blocked'] == 0):
                    if self.health == 'idle':
                        self.audit_at = ts  # full receive round ended with a fresh board audit
                return
            slot = int(ts) // SLOT
            if not self.enabled_file or slot < self.first_full or self.chip != 'esp32c6' or self.health != 'receiving':
                return
            own = None if self.grid is None or slot // BLOCK < self.sealed else self.blocks.setdefault(slot // BLOCK, [set(), 0, 0, ([], [], []), []])
            if k == 'band':
                if own and r.get('band') in NEAR and r.get('external_excess_db') is not None:
                    own[4].append(r['external_excess_db'])
                return
            w = self.windows.setdefault(slot, [0, 0, {}])
            if k == 'sat_dwell':
                w[0] = min(1000, w[0] + 1)
                if own:
                    own[0].add(slot)
                    own[1] += 1
            else:
                w[1] = min(1000, w[1] + 1)
                sib, match = r.get('sib1') or {}, r.get('match') or {}
                if own:
                    own[2] += bool(sib)
                # A cell number is not a craft: only attribution.py's highest verdict leaves the station
                # (number, orbit at receive time, motion, and names here that agree with the sky).
                # The DCI corroboration is a separate positive flag. Nothing else of the record is kept.
                n = match.get('norad') if match.get('tier') == attribution.MOVING else None
                if type(n) is int and 10000 <= n <= 99999 and sib.get('dci_1a_confirmed') is True and len(w[2]) < 64:
                    w[2][n] = ts
                    if own and self.centre:
                        e = self.centre(n, ts)
                        ms_v, pb = r.get('mib_sigma'), r.get('pbch')
                        if (e is not None and e >= 5
                                and isinstance(ms_v, (int, float)) and not isinstance(ms_v, bool) and math.isfinite(ms_v) and ms_v > 0
                                and isinstance(pb, int) and not isinstance(pb, bool) and pb > 0):
                            own[3][(e >= 20) + (e >= 45)].append(snr_db(r, e))

    def reception(self, obs):
        """How well this station receives, over the complete 4 h blocks of the last 24 h. A block counts with 12 of its 24 windows, a strength with 12 decodes.
        Nothing finer than a block may leave: from a strength every ten minutes, receivers in the neighbourhood could find this one."""
        last = (obs + 1) // BLOCK
        self.sealed = max(self.sealed, last)
        # After a gap the server gives the station a new label. No number that was public under the old one may follow it there.
        first = last - 6 if self.accepted_slot == obs - 1 else last
        self.blocks = {b: v for b, v in self.blocks.items() if b >= first}
        full = {b: v for b, v in self.blocks.items() if b < last and len(v[0]) >= 12}
        middle = lambda v, low, high: max(low, min(high, round(statistics.median(v)))) if len(v) >= 12 else None
        looks = sum(v[1] for v in full.values())
        return {'sib1_per_10_dwells': min(640, round(10 * sum(v[2] for v in full.values()) / looks)) if looks else None,
                'bands_db': [middle([x for v in full.values() for x in v[3][k]], -40, 40) for k in range(3)],
                'high_db': [middle(full[b][3][2], -40, 40) if b in full else None for b in range(last - 6, last)],
                'ant_db': middle([x for v in full.values() for x in v[4]], 0, 60), 'clock_ok': self.clock_ok}

    def report(self, obs, looks, detections, candidates, latest):
        """All that leaves the station: counts, and catalogue numbers of craft (the latest 32). No cell number, Doppler, time or place.
        With a cell also how well it receives (v5, reception above); its elevations are those at the centre of the cell."""
        ids = sorted(sorted(candidates, key=candidates.get)[-min(32, detections):]) if detections else []
        r = {'v': 4, 'visibility': 'public', 'rx_only': True, 'slot': obs, 'dwells': looks, 'detections': detections,
             'catalog_ids': ids, 'recent_catalog_ids': [n for n in ids if 0 <= latest - candidates[n] < 120]}
        return r if self.grid is None else {**r, 'v': 5, 'grid': self.grid, **self.reception(obs)}

    def run(self):
        attempted = None
        submit, due = self.send, int(time.time()) // SLOT + 2  # due: the slot in which the next window has to be sent
        renew_after = 0
        while not self.stop.wait(5):
            now = time.time(); current = int(now) // SLOT
            if current >= due and now - current * SLOT >= 300:  # too late for the last window. If it was not sent, say so: a headless station has nobody at its page
                due = current + 1
                if attempted != current - 1:
                    self.log(current - 1, 'not sent: ' + self.status.removeprefix('sharing active; '))
            try:
                credential(self.path)
            except (OSError, ValueError):
                with self.lock:
                    self.enabled_file = False
                    self.windows.clear()
                    self.status = 'sharing off or credential file unavailable'
                continue
            with self.lock:
                if not self.enabled_file:
                    self.first_full = current + 1
                    self.enabled_file = True
                self.windows = {s: data for s, data in self.windows.items() if current - 1 <= s <= current}
                if self.health not in ('idle', 'receiving') or not 0 <= now - self.audit_at <= AUDIT_AGE:
                    self.status = 'receiver offline or waiting for a fresh audit'
                    continue
                obs = current - 1
                if now - current * SLOT >= 300 or attempted == obs or obs < self.first_full:
                    if attempted != obs:
                        self.status = 'sharing active; waiting for a complete live window'
                    continue
                v = self.windows.get(obs)
                if not v or not v[0]:
                    self.status = 'sharing active; no audited scans in the closed window' if self.chip in (None, 'esp32c6') else 'only an ESP32-C6 can share yet'
                    continue
                looks, detections, candidates = v[0], v[1], dict(v[2]); attempted = obs
            self.failure = 'sharing off or credential file unavailable'  # unless the request is made
            # Recheck operator consent and board status immediately before the one submission.
            try:
                bearer = credential(self.path)
                with self.lock:
                    latest = time.time()
                    if (self.stop.is_set() or self.health not in ('idle', 'receiving')
                            or not 0 <= latest - self.audit_at <= AUDIT_AGE or obs not in self.windows
                            or int(latest) // SLOT != current or latest - current * SLOT >= 300):
                        continue
                    body = json.dumps(self.report(obs, looks, detections, candidates, latest), separators=(',', ':'), allow_nan=False).encode()
                code = submit(body, bearer)
            except (OSError, ValueError, http.client.HTTPException):
                code = 503
            finally:
                bearer = None
            renewed = False
            if code == 401 and time.time() >= renew_after and self.path.is_file():
                # Credential validity is bounded. Renew a still-opted-in, non-revoked identity
                # for the next window, not a replay of this submitted window. If that fails, the next window tries again.
                try:
                    renew_enrollment(self.path.parent)
                    renewed, renew_after = True, time.time() + 86400
                except (OSError, ValueError, http.client.HTTPException):
                    pass
            with self.lock:
                self.status = 'credential renewed; waiting for next window' if renewed else STATUS.get(code, 'network intake unavailable')
                if code == 204:
                    self.accepted_slot = obs
                result = 'not sent: ' + self.failure if self.failure else 'accepted (204)' if code == 204 else f'{self.status} ({code})'
            self.log(obs, result)
