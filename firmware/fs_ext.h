/* fs_ext.h - timed I/Q bursts, antenna switch, temperature and the transmit audit. RECEIVE ONLY.
 * Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only
 *
 * Extension of ESP-SDR by Florian Euchner / ESPARGOS (https://github.com/ESPARGOS/esp-sdr, commit 3ab3b65b, GPL-3.0). ESP-SDR found the debug path
 * that hands the ADC samples to the CPU and provides the receiver, gain, filter, LO and serial code that this file calls. It does not work without it.
 *
 *   FSID                     chip, CPU MHz, gain range, tuned MHz, die temperature; has_rf_switch=1: ANT works; iq_invert=1: samples are (I, -Q), on every chip, see README.md
 *   TEMP                     die temperature in degrees Celsius (LX6: uncalibrated ROM sensor)
 *   TXAUDIT                  rx_only=1, PHY calibration tones at boot, and attempts blocked after boot
 *   PLLD                     RFPLL block 0x62 registers 0..17 and the LO divider, read only
 *   ANT <0|1|2>              XIAO ESP32-C6: 0 board antenna, 1 empty U.FL port, 2 switch released. ESP32-S3 and ESP32 have no switch: 0 is accepted, 1 and 2 are refused
 *   TB count n rate fmt shift T_int T_frac phi0 W    timed snapshots
 *        rate 0|1|6 = 80|40|16 MS/s; fmt 4 (one byte, DC removed, x>>shift; shift 15 = automatic), 8 (two bytes, x>>shift), 10 (five bytes per two samples)
 *        snapshot i starts at the first CPU cycle t = k*T + ((phi0 + i*W) mod T) that can still be met; T in cycles, T_frac in 1/65536
 *   Any received byte stops a running TB.
 *
 * CPU, sample clock and LO all come from the one crystal, so cycle counts are exact sample time. */
#pragma once
#define FS_NO_RF_SWITCH 1 /* local Unit C6L build: fixed 2.4 GHz antenna, no XIAO antenna switch */
#include <inttypes.h>
#include <string.h>
#include "sdkconfig.h"
#include "esp_cpu.h"
#include "esp_attr.h"
#include "esp_rom_crc.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "driver/gpio.h"
#include "fs_time.h"
#define FS_MHZ ((unsigned)CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ)
#define FS_MAGIC 0x31425346u
typedef struct __attribute__((packed)) {
    uint32_t magic, seq;
    uint64_t t0, us;                 /* extended CPU cycles just before the trigger; esp_timer at the same moment */
    uint32_t dur, slot;              /* cycles from trigger to done; k */
    uint16_t n, mhz;
    uint8_t rate, fmt, shift, gain;
    int16_t dci, dcq;                /* removed DC, fmt 4 */
    uint32_t clip, bytes;            /* samples clipped by the packer; payload bytes */
} fs_hdr_t;
_Static_assert(sizeof(fs_hdr_t) == 52, "fs_hdr_t");

/* ---- receive-only guard: every PHY calibration tone starts in one function reached through a table ---- */
static volatile uint32_t fs_tone_boot, fs_tone_after;
static volatile bool fs_boot_done;
#if CONFIG_IDF_TARGET_ESP32
/* Same-object calls defeat --wrap here, but they all go through g_phyFuns, a table in RAM. */
extern uint32_t *g_phyFuns;
extern void ram_start_tx_tone(int, int, int, int, int, int);
static int fs_tone_block(int a, int b, int c, int d, int e, int f) { (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; fs_tone_after = fs_tone_after + 1; return 0; }
static unsigned fs_tone_slots;
static void fs_guard(void) {
    for (unsigned i = 0; i < 120; i++)
        if (g_phyFuns[i] == (uint32_t)(uintptr_t)ram_start_tx_tone) { g_phyFuns[i] = (uint32_t)(uintptr_t)fs_tone_block; fs_tone_slots++; }
    fs_boot_done = true;
}
#else
static const unsigned fs_tone_slots = 1;
#if CONFIG_IDF_TARGET_ESP32S3
#define FS_REAL __real_start_tx_tone_step
#define FS_WRAP __wrap_start_tx_tone_step
#else
#define FS_REAL __real_ram_start_tx_tone_step
#define FS_WRAP __wrap_ram_start_tx_tone_step
#endif
extern int FS_REAL(int, int, int, int, int, int);
int FS_WRAP(int a, int b, int c, int d, int e, int f) {
    if (fs_boot_done) { fs_tone_after = fs_tone_after + 1; return 0; }
    fs_tone_boot = fs_tone_boot + 1;
    return FS_REAL(a, b, c, d, e, f);
}
static void fs_guard(void) { fs_boot_done = true; }
#endif

#if CONFIG_IDF_TARGET_ESP32C6 && !defined(FS_NO_RF_SWITCH)
/* Seeed XIAO ESP32-C6: GPIO3 low powers the RF switch, GPIO14 low selects the board antenna, high the U.FL port.
 * Boards with a fixed antenna (e.g. M5Stack Unit C6L, where GPIO3 is the IO-expander INT line and the
 * 2.4 GHz RP-SMA antenna is hard-wired) build with -DFS_NO_RF_SWITCH and report has_rf_switch=0. */
#define FS_SWITCH 1
static void fs_antenna(unsigned mode) {
    gpio_config_t g = {.pin_bit_mask = 1ull << 3 | 1ull << 14, .mode = mode == 2 ? GPIO_MODE_DISABLE : GPIO_MODE_OUTPUT};
    gpio_set_level(3, 0);
    gpio_set_level(14, mode == 1);
    gpio_config(&g);
}
#else
#define FS_SWITCH 0
static void fs_antenna(unsigned mode) { (void)mode; } /* fixed antenna: nothing to switch */
#endif

/* ---- die temperature ---- */
#if CONFIG_IDF_TARGET_ESP32
extern uint8_t temprature_sens_read(void);
static void fs_temp_init(void) {}
static float fs_temp(void) { return ((float)temprature_sens_read() - 32.0f) / 1.8f; }
#else
#include "driver/temperature_sensor.h"
static temperature_sensor_handle_t fs_ts;
static void fs_temp_init(void) {
    temperature_sensor_config_t c = TEMPERATURE_SENSOR_CONFIG_DEFAULT(20, 100);
    if (temperature_sensor_install(&c, &fs_ts) == ESP_OK) temperature_sensor_enable(fs_ts); else fs_ts = NULL;
}
static float fs_temp(void) { float t = -99; if (fs_ts) temperature_sensor_get_celsius(fs_ts, &t); return t; }
#endif

/* ---- chip layer: arm, fire at a cycle, release ---- */
#if CONFIG_IDF_TARGET_ESP32
#define FS_BUF samples
#define FS_RATE_BITS(r) ((r) == 0 ? 0u : (r) == 1 ? 1u << 15 : 1u << 16)
static uint32_t fs_adc, fs_owner, fs_lanes;
static void fs_filter_on(void) { filter_apply(); }
static void fs_filter_off(void) { filter_restore(); }
static IRAM_ATTR bool fs_fire(unsigned n, unsigned rate, uint64_t at, uint64_t *t0, uint64_t *us, uint32_t *dur) {
    const uint32_t ctrl = n | FS_RATE_BITS(rate);
    fs_adc = DPORT_REG_READ(ADC_CTRL) & ADC_ON_FORCE;
    DPORT_REG_WRITE(ADC_CTRL, DPORT_REG_READ(ADC_CTRL) | ADC_ON_FORCE);
    const unsigned irq = portSET_INTERRUPT_MASK_FROM_ISR();
    REG_WRITE(DUMP_CTRL, 0);
    fs_owner = DPORT_REG_READ(DPORT_IRAM_DRAM_AHB_SEL_REG);
    fs_lanes = REG_READ(DUMP_BYTES);
    DPORT_REG_WRITE(DPORT_IRAM_DRAM_AHB_SEL_REG, (fs_owner & ~DPORT_MAC_DUMP_MODE_M) | (3 << DPORT_MAC_DUMP_MODE_S));
    REG_WRITE(DUMP_BYTES, 0x03020100);
    REG_WRITE(DUMP_CTRL, ctrl | BIT(31));
    *us = esp_timer_get_time();
    uint64_t c;
    while ((c = fs_now()) < at) {}
    const uint32_t c0 = esp_cpu_get_cycle_count();
    REG_WRITE(DUMP_CTRL, ctrl | BIT(31) | BIT(19));
    REG_WRITE(DUMP_CTRL, ctrl | BIT(31));
    bool done = false;
    while (!done && esp_cpu_get_cycle_count() - c0 < 3000u * FS_MHZ) done = REG_READ(DUMP_CTRL) & BIT(18);
    *dur = esp_cpu_get_cycle_count() - c0;
    const uint32_t status = REG_READ(DUMP_STATUS);
    REG_WRITE(DUMP_CTRL, 0);
    esp_rom_delay_us(10);
    DPORT_REG_WRITE(DPORT_IRAM_DRAM_AHB_SEL_REG, fs_owner);
    REG_WRITE(DUMP_BYTES, fs_lanes);
    portCLEAR_INTERRUPT_MASK_FROM_ISR(irq);
    DPORT_REG_WRITE(ADC_CTRL, (DPORT_REG_READ(ADC_CTRL) & ~ADC_ON_FORCE) | fs_adc);
    *t0 = c + (uint32_t)(c0 - (uint32_t)c);
    return done && (status & 0x7fff) == n;
}
#elif CONFIG_IDF_TARGET_ESP32S3
#define FS_BUF IQ_BUFFER
#define FS_RATE_BITS(r) ((r) == 0 ? 0u : (r) == 1 ? 1u << 15 : 1u << 16)
static void fs_filter_on(void) { rx_filter_apply(); }
static void fs_filter_off(void) { rx_filter_restore(); }
static IRAM_ATTR bool fs_fire(unsigned n, unsigned rate, uint64_t at, uint64_t *t0, uint64_t *us, uint32_t *dur) {
    const uint32_t ctrl = n | FS_RATE_BITS(rate);
    const unsigned irq = portSET_INTERRUPT_MASK_FROM_ISR();
    const uint32_t owner = REG_READ(SRAM_OWNER_REG);
    REG_WRITE(0x60033d5c, 0);
    REG_WRITE(0x60033d90, (1u << 6) | (2u << 12) | (3u << 18));
    REG_WRITE(SRAM_OWNER_REG, (owner & ~15u) | 4u);
    __asm__ volatile("memw" ::: "memory");
    REG_WRITE(0x60033d5c, ctrl | (1u << 31));
    *us = esp_timer_get_time();
    uint64_t c;
    while ((c = fs_now()) < at) {}
    const uint32_t c0 = esp_cpu_get_cycle_count();
    REG_WRITE(0x60033d5c, ctrl | (1u << 31) | (1u << 19));
    REG_WRITE(0x60033d5c, ctrl | (1u << 31));
    bool done = false;
    while (!done && esp_cpu_get_cycle_count() - c0 < 3000u * FS_MHZ) done = REG_READ(0x60033d5c) & (1u << 18);
    *dur = esp_cpu_get_cycle_count() - c0;
    REG_WRITE(0x60033d5c, 0);
    REG_WRITE(SRAM_OWNER_REG, owner);
    __asm__ volatile("memw" ::: "memory");
    portCLEAR_INTERRUPT_MASK_FROM_ISR(irq);
    *t0 = c + (uint32_t)(c0 - (uint32_t)c);
    return done;
}
#else
/* What the CPU does while the 1 ms capture runs: 0 polls the dump engine over the peripheral bus, 1 counts cycles in RAM (no bus traffic),
 * 2 the same with the CPU on the 40 MHz crystal. */
static unsigned fs_quiet;
#include "soc/rtc.h"
#include "soc/systimer_reg.h"
static inline __attribute__((always_inline)) uint64_t fs_tick(void) { /* 16 MHz system timer, always running from the crystal */
    REG_WRITE(SYSTIMER_UNIT0_OP_REG, SYSTIMER_TIMER_UNIT0_UPDATE);
    while (!(REG_READ(SYSTIMER_UNIT0_OP_REG) & SYSTIMER_TIMER_UNIT0_VALUE_VALID)) {}
    return (uint64_t)REG_READ(SYSTIMER_UNIT0_VALUE_HI_REG) << 32 | REG_READ(SYSTIMER_UNIT0_VALUE_LO_REG);
}
static IRAM_ATTR __attribute__((noinline)) void fs_hush(unsigned us) {
    if (fs_quiet == 1) {
        const uint32_t c = esp_cpu_get_cycle_count();
        while (esp_cpu_get_cycle_count() - c < us * FS_MHZ) {}
        return;
    }
    rtc_cpu_freq_config_t old, slow;
    rtc_clk_cpu_freq_get_config(&old);
    rtc_clk_cpu_freq_mhz_to_config(40, &slow);
    const uint64_t t = fs_tick();
    const uint32_t c = esp_cpu_get_cycle_count();
    rtc_clk_cpu_freq_set_config_fast(&slow);
    const uint32_t k = esp_cpu_get_cycle_count();
    while (esp_cpu_get_cycle_count() - k < us * 40u) {}
    rtc_clk_cpu_freq_set_config_fast(&old);
    const uint32_t want = (uint32_t)(fs_tick() - t) * 10u;      /* cycles the counter would have made at 160 MHz */
    __asm__ volatile("csrw 0x7e2, %0" : : "r"(c + want));       /* put the counter back on its 160 MHz line */
}
#define FS_BUF IQ_BUFFER
#define FS_RATE_BITS(r) ((r) == 0 ? 0u : (r) == 1 ? 1u << 15 : 3u << 15)
static unsigned fs_saved[2];
static void fs_filter_on(void) { rx_analog_apply(fs_saved); esp_rom_delay_us(10); }
static void fs_filter_off(void) { rx_analog_restore(fs_saved); }
static IRAM_ATTR bool fs_fire(unsigned n, unsigned rate, uint64_t at, uint64_t *t0, uint64_t *us, uint32_t *dur) {
    const uint32_t ctrl = n | FS_RATE_BITS(rate);
    const unsigned irq = portSET_INTERRUPT_MASK_FROM_ISR();
    const uint32_t owner = REG_READ(SRAM_OWNER_REG), sel = REG_READ(0x600a9014), bt = REG_READ(0x600a20b4);
    REG_WRITE(0x600a9804, 0xffffffffu);
    REG_WRITE(0x600a9814, 0x7ffffu);
    REG_WRITE(0x600a980c, 0xffffffffu);
    REG_WRITE(0x600a9004, 0);
    REG_WRITE(0x600a9014, (sel & ~0x01ffffffu) | (1u << 6) | (2u << 12) | (3u << 18));
    REG_WRITE(0x600a9008, (REG_READ(0x600a9008) & ~0x00078000u) | (15u << 15));
    REG_WRITE(0x600a20b4, bt & ~1u);
    REG_WRITE(SRAM_OWNER_REG, (owner & ~0xf00u) | 0x400u);
    __asm__ volatile("fence rw,rw" ::: "memory");
    (void)REG_READ(SRAM_OWNER_REG);
    REG_WRITE(0x600a9004, ctrl | (1u << 18));
    REG_WRITE(0x600a9004, ctrl | (1u << 31));
    *us = esp_timer_get_time();
    uint64_t c;
    while ((c = fs_now()) < at) {}
    const uint32_t c0 = esp_cpu_get_cycle_count();
    REG_WRITE(0x600a9004, ctrl | (1u << 31) | (1u << 19));
    REG_WRITE(0x600a9004, ctrl | (1u << 31));
    if (fs_quiet) fs_hush(n / (rate == 0 ? 80u : rate == 1 ? 40u : 16u) + 4u);
    bool done = false;
    while (!done && esp_cpu_get_cycle_count() - c0 < 3000u * FS_MHZ) done = REG_READ(0x600a9004) & (1u << 18);
    *dur = esp_cpu_get_cycle_count() - c0;
    REG_WRITE(0x600a9004, 0);
    REG_WRITE(SRAM_OWNER_REG, owner);
    REG_WRITE(0x600a20b4, bt);
    REG_WRITE(0x600a9014, sel);
    __asm__ volatile("fence rw,rw" ::: "memory");
    (void)REG_READ(SRAM_OWNER_REG);
    portCLEAR_INTERRUPT_MASK_FROM_ISR(irq);
    *t0 = c + (uint32_t)(c0 - (uint32_t)c);
    return done;
}
#endif

/* ---- packers, in place ---- */
static inline __attribute__((always_inline)) int32_t fs_i(uint32_t w) { return (int32_t)(w << 22) >> 22; }
static inline __attribute__((always_inline)) int32_t fs_q(uint32_t w) { return (int32_t)(w << 12) >> 22; }
static IRAM_ATTR void fs_dc(const uint32_t *d, unsigned n, int *mi, int *mq) { /* mean, then the mean of what lies near it */
    int32_t a = 0, b = 0;
    for (unsigned i = 0; i < n; i++) { a += fs_i(d[i]); b += fs_q(d[i]); }
    int di = a / (int)n, dq = b / (int)n;
    for (unsigned pass = 0; pass < 2; pass++) {
        int32_t k = 0;
        a = b = 0;
        for (unsigned i = 0; i < n; i++) {
            const int32_t x = fs_i(d[i]), y = fs_q(d[i]);
            if ((uint32_t)(x - di + 96) <= 192u && (uint32_t)(y - dq + 96) <= 192u) { a += x; b += y; k++; }
        }
        if (k < (int)n / 8) break;
        di = (a + (a < 0 ? -k / 2 : k / 2)) / k;
        dq = (b + (b < 0 ? -k / 2 : k / 2)) / k;
    }
    *mi = di;
    *mq = dq;
}
/* shift for fmt 4 from the quiet part of the snapshot: largest 2^s with 1.5 * 2^s <= rms, so bursts cannot coarsen it */
static IRAM_ATTR unsigned fs_auto(const uint32_t *d, unsigned n, int di, int dq) {
    static uint16_t e[256];
    const unsigned m = n / 64;
    for (unsigned b = 0; b < m; b++) {
        uint32_t a = 0;
        for (unsigned i = 64 * b; i < 64 * b + 64; i++) { const int32_t x = fs_i(d[i]) - di, y = fs_q(d[i]) - dq; a += (uint32_t)((x < 0 ? -x : x) + (y < 0 ? -y : y)); }
        unsigned j = b;
        const uint16_t v = a > 65535u ? 65535u : (uint16_t)a;
        while (j && e[j - 1] > v) { e[j] = e[j - 1]; j--; }
        e[j] = v;
    }
    const uint32_t q = e[m / 4];                              /* 128 * mean |x| = 102 * rms per component */
    unsigned s = 0;
    while (s < 6 && (306u << s) <= q) s++;                    /* 1.5 * 2^(s+1) <= q / 102 */
    return s;
}
static IRAM_ATTR uint32_t fs_pack(uint32_t *d, unsigned n, unsigned fmt, unsigned shift, fs_hdr_t *h) {
    uint32_t clip = 0;
    uint8_t *p = (uint8_t *)d;
    if (fmt == 4) {
        int di, dq;
        fs_dc(d, n, &di, &dq);
        if (shift == 15) h->shift = (uint8_t)(shift = fs_auto(d, n, di, dq));
        h->dci = (int16_t)di;
        h->dcq = (int16_t)dq;
        const int32_t r = shift ? 1 << (shift - 1) : 0;
        for (unsigned i = 0; i < n; i++) {
            const uint32_t w = d[i];
            int32_t x = (fs_i(w) - di + r) >> shift, y = (fs_q(w) - dq + r) >> shift;
            if ((uint32_t)(x + 8) > 15u) { x = x < 0 ? -8 : 7; clip++; }
            if ((uint32_t)(y + 8) > 15u) { y = y < 0 ? -8 : 7; clip++; }
            p[i] = (uint8_t)((x & 15) | (y & 15) << 4);
        }
        h->bytes = n;
    } else if (fmt == 8) {
        for (unsigned i = 0; i < n; i++) {
            const uint32_t w = d[i];
            int32_t x = fs_i(w) >> shift, y = fs_q(w) >> shift;
            if ((uint32_t)(x + 128) > 255u) { x = x < 0 ? -128 : 127; clip++; }
            if ((uint32_t)(y + 128) > 255u) { y = y < 0 ? -128 : 127; clip++; }
            p[2 * i] = (uint8_t)x;
            p[2 * i + 1] = (uint8_t)y;
        }
        h->bytes = 2 * n;
    } else {
        pack_iq(n);
        h->bytes = packed_size(n);
    }
    return clip;
}

/* Forcing the gain needs a real low pulse on bit 23. Upstream's back-to-back writes put the index into the sample words but
 * left the analog gain where it was (seen on this C6: gain 50 and 70 gave the same noise). */
#if CONFIG_IDF_TARGET_ESP32C6
/* ram_pbus_xpd_rx_on() leaves the analog bus in forced-test mode with a fixed gain word. Stock firmware is rescued by the
 * PHY's one-second tracking, which returns the bus to work mode; tracking is off here, so do it explicitly. */
static unsigned fs_pbus_work = 1;
#endif
#if CONFIG_IDF_TARGET_ESP32S3
/* prepare_rx() reads the analog gain setting back and writes it again if it did not latch (rx_gain_verify.c). */
static void fs_gain(void) {}
#else
static void fs_gain(void) {
#if CONFIG_IDF_TARGET_ESP32
    const uint32_t reg = RX_GAIN; const int g = hardware_agc ? -1 : (int)gain_code;
#else
    const uint32_t reg = BURST_GAIN_REG; const int g = gain_mode == GAIN_MANUAL ? (int)gain_code : -1;
    if (fs_pbus_work) phy_pbus_workmode();
#endif
    if (g >= 0) REG_WRITE(reg, (REG_READ(reg) & 0x00ffffffu) | (uint32_t)g << 24);
    REG_WRITE(reg, REG_READ(reg) & ~(1u << 23));
    esp_rom_delay_us(2);
    if (g >= 0) REG_WRITE(reg, REG_READ(reg) | 1u << 23);
    esp_rom_delay_us(20);
}
#endif

static void fs_burst(unsigned count, unsigned n, unsigned rate, unsigned fmt, unsigned shift, uint64_t T, uint32_t phi0, uint32_t W) {
    static fs_hdr_t h;
    char text[160];
    prepare_rx();
    fs_gain();
    fs_filter_on();
    const uint32_t Ti = (uint32_t)(T >> 16), span = (uint32_t)((uint64_t)n * FS_MHZ / (rate == 0 ? 80 : rate == 1 ? 40 : 16)) + 1;
    uint32_t off = phi0 % Ti, sent = 0, bad = 0;
    W %= Ti;
    uint32_t *d = FS_BUF;
    const char *why = "done";
    for (unsigned i = 0; i < count; i++, off = off + W >= Ti ? off + W - Ti : off + W) {
        if (burst_serial_stop_requested()) { why = "host"; break; }
        for (unsigned j = n - 8; j < n + 4; j++) d[j] = 0xa5a0055au;
        const uint64_t base = fs_now() + 40u * FS_MHZ;
        const uint64_t k = base > off ? (((base - off) << 16) + T - 1) / T : 0;
        h.magic = FS_MAGIC;
        h.seq = i;
        h.slot = (uint32_t)k;
        h.n = (uint16_t)n;
        h.mhz = (uint16_t)frequency_mhz;
        h.rate = (uint8_t)rate;
        h.fmt = (uint8_t)fmt;
        h.shift = (uint8_t)shift;
        h.dci = h.dcq = 0;
        uint64_t t0, us;
        uint32_t dur;
        bool ok = fs_fire(n, rate, ((k * T) >> 16) + off, &t0, &us, &dur);
        for (unsigned j = n - 8; j < n; j++) ok = ok && d[j] != 0xa5a0055au;
        for (unsigned j = n; j < n + 4; j++) ok = ok && d[j] == 0xa5a0055au;
        if (!ok || dur + 64 < span) { if (++bad > 20) { why = "bad"; break; } continue; }
        h.t0 = t0;
        h.us = us;
        h.dur = dur;
        h.gain = (uint8_t)(d[n / 2] >> 20);
        h.clip = fs_pack(d, n, fmt, shift, &h);
        uint32_t crc = esp_rom_crc32_le(0, (const uint8_t *)&h, sizeof h);
        crc = esp_rom_crc32_le(crc, (const uint8_t *)d, h.bytes);
        if (!burst_serial_send(&h, sizeof h) || !burst_serial_send(d, h.bytes) || !burst_serial_send(&crc, 4)) { why = "link"; break; }
        sent++;
        if ((i & 63u) == 63u && fs_temp() >= 73.0f) { why = "hot"; break; }
    }
    fs_filter_off();
    snprintf(text, sizeof text, "\nTBEND %s sent=%" PRIu32 " bad=%" PRIu32 " temp=%.1f tones_after=%" PRIu32 "\n", why, sent, bad, (double)fs_temp(), fs_tone_after);
    burst_serial_send(text, strlen(text));
}

static bool fs_command(const char *line) {
    char t[256];
    unsigned f[9];
    if (!strcmp(line, "FSID")) {
#if CONFIG_IDF_TARGET_ESP32
        const unsigned gm = gain_max;
#else
        const unsigned gm = gain_max();
#endif
        const uint32_t c = esp_cpu_get_cycle_count();
        const int64_t u = esp_timer_get_time();
        snprintf(t, sizeof t, "FSID chip=%s cpu_mhz=%u gain_max=%u mhz=%u temp=%.1f uptime_us=%" PRId64 " cyc=%" PRIu32 " reset=%d has_rf_switch=%d iq_invert=1\n", CONFIG_IDF_TARGET, FS_MHZ, gm, frequency_mhz, (double)fs_temp(), u, c, (int)esp_reset_reason(), FS_SWITCH);
    } else if (!strcmp(line, "TEMP")) {
        snprintf(t, sizeof t, "TEMP %.1f\n", (double)fs_temp());
    } else if (!strcmp(line, "TXAUDIT")) {
        snprintf(t, sizeof t, "TXAUDIT rx_only=1 boot_cal_tones=%" PRIu32 " after_boot_blocked=%" PRIu32 " slots=%u\n", fs_tone_boot, fs_tone_after, fs_tone_slots);
    } else if (!strcmp(line, "PLLD")) {
        int o = snprintf(t, sizeof t, "PLLD mhz=%u r62=", frequency_mhz);
        for (unsigned i = 0; i < 18; i++) o += snprintf(t + o, sizeof t - o, "%02x", rx_lo_read(0x62, 1, i) & 255u);
        snprintf(t + o, sizeof t - o, " div=%02x\n", rx_lo_read(RX_LO_BLOCK, RX_LO_HOST, RX_LO_REG) & 255u);
#if CONFIG_IDF_TARGET_ESP32C6
    } else if (sscanf(line, "PBUS %u", &f[0]) == 1 && f[0] < 2) {
        fs_pbus_work = f[0];
        rx_ready = false;
        prepare_rx();
        snprintf(t, sizeof t, "OK PBUS %u\n", f[0]);
    } else if (sscanf(line, "QUIET %u", &f[0]) == 1 && f[0] < 3) {
        fs_quiet = f[0];
        snprintf(t, sizeof t, "OK QUIET %u\n", f[0]);
#endif
#if FS_SWITCH
    } else if (sscanf(line, "ANT %u", &f[0]) == 1 && f[0] < 3) {
        fs_antenna(f[0]);
        snprintf(t, sizeof t, "OK ANT %u\n", f[0]);
#else
    } else if (sscanf(line, "ANT %u", &f[0]) == 1) { /* one fixed antenna: nothing to select, and above all nothing to release as a control */
        snprintf(t, sizeof t, f[0] ? "ERR no_rf_switch\n" : "OK ANT 0 no_rf_switch\n");
#endif
    } else if (sscanf(line, "TB %u %u %u %u %u %u %u %u %u", &f[0], &f[1], &f[2], &f[3], &f[4], &f[5], &f[6], &f[7], &f[8]) == 9) {
        if (!f[0] || f[1] < 256 || f[1] > 16380 || (f[2] != 0 && f[2] != 1 && f[2] != 6) || (f[3] != 4 && f[3] != 8 && f[3] != 10) || (f[4] > 8 && f[4] != 15) || f[5] < 1000 || f[6] > 65535) {
            burst_serial_send("ERR args\n", 9);
            return true;
        }
        fs_burst(f[0], f[1], f[2], f[3], f[4], (uint64_t)f[5] << 16 | f[6], f[7], f[8]);
        return true;
    } else
        return false;
    burst_serial_send(t, strlen(t));
    return true;
}
