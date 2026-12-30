/* win_compat.h - MinGW lacks the C11 CMPLXF macro; provide it for the Windows decoder build.
 * Force-include with: gcc -include win_compat.h ... (see build-windows.sh). */
#pragma once
#ifdef _WIN32
/* no <complex.h> here: ltedec.c uses I as a plain variable; the macro expands only where complex.h is included */
#ifndef CMPLXF
#define CMPLXF(x, y) ((float complex)((x) + (y) * I))
#endif
#endif
