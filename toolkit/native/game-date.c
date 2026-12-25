/* Gives the native game a fixed clock (borg-zoo#1033).  Preloaded into every
 * child of a dated run, but only the game itself is affected: its time() is
 * always ZOO_GAME_TIME.  The first call reports the date the game sees, so a
 * run can prove that the date applied. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

time_t time(time_t *out)
{
    static time_t (*real)(time_t *);
    static int reported;
    const char *fixed = getenv("ZOO_GAME_TIME");
    time_t now;

    if (fixed && !strcmp(program_invocation_short_name, "angband")) {
        now = (time_t)strtoll(fixed, NULL, 10);
        if (!reported) {
            struct tm day;
            reported = 1;
            localtime_r(&now, &day);
            fprintf(stderr, "ZOO_GAME_DATE %04d-%02d-%02d\n",
                day.tm_year + 1900, day.tm_mon + 1, day.tm_mday);
        }
    } else {
        if (!real)
            real = (time_t (*)(time_t *))dlsym(RTLD_NEXT, "time");
        now = real(NULL);
    }
    if (out)
        *out = now;
    return now;
}
