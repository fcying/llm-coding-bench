#include <stdio.h>
#include <string.h>

#define CAP 6u

static char slots[CAP];
static unsigned last, next, used, lost;

static void snapshot(unsigned tick, const char *image) {
    unsigned arrived = (tick + 256u - last) % 256u;
    last = tick;
    memcpy(slots, image, CAP);
    next = (next + arrived) % CAP;
    used += arrived;
    if (used > CAP) {
        lost += used - CAP;
        used = CAP;
    }
}

static void copy(unsigned n) {
    if (n > used) n = used;
    unsigned head = (next + CAP - used) % CAP;
    if (!n) putchar('-');
    for (unsigned i = 0; i < n; ++i) putchar(slots[(head + i) % CAP]);
    printf(" %u\n", lost);
    lost = 0;
}

static void done(unsigned n) {
    // Only overwrites can advance the head between COPY and DONE.
    if (n > lost) used -= n - lost;
}

int main(void) {
    char cmd[5], image[7];
    unsigned n;
    for (;;) {
        int read = scanf("%4s%u", cmd, &n);
        if (read != 2) break;
        if (!strcmp(cmd, "DMA")) {
            read = scanf("%6s", image);
            if (read != 1) return 1;
            snapshot(n, image);
        } else if (!strcmp(cmd, "COPY")) copy(n);
        else done(n);
    }
    return 0;
}
