#include <stdio.h>
#include <string.h>

struct packet {
    unsigned char seq, size, payload[8];
};

static void deliver(const unsigned char *p, int n) {
    static struct packet last[4];
    if (n < 3 || p[0] > 3 || p[2] > 8 || n != 3 + p[2]) {
        puts("BAD");
        return;
    }
    int channel = p[0], seq = p[1], size = p[2];
    struct packet *prev = &last[channel];
    if (!size) {
        prev->size = 0;
        printf("RESET %d\n", channel);
        return;
    }
    if (prev->size && seq == prev->seq && size == prev->size &&
        memcmp(prev->payload, p + 3, size) == 0) {
        printf("DUP %d\n", channel);
        return;
    }
    if (prev->size && seq != (prev->seq + 1) % 256) {
        printf("GAP %d\n", channel);
        return;
    }
    prev->seq = p[1];
    prev->size = p[2];
    memcpy(prev->payload, p + 3, size);
    printf("DATA %d %d ", channel, seq);
    for (int i = 0; i < size; ++i) printf("%02X", (unsigned)p[3+i]);
    putchar('\n');
}

int main(void) {
    int active = 0, bad = 0, escape = 0, n = 0;
    unsigned char frame[11];
    unsigned byte;
    while (scanf("%2x", &byte) == 1) {
        if (byte == 0x7e) {
            if (bad || escape) puts("BAD");
            else if (n) deliver(frame, n);
            active = 1;
            bad = escape = n = 0;
            continue;
        }
        if (!active || bad) continue;
        if (escape) {
            if (byte != 0x5d && byte != 0x5e) {
                bad = 1;
                continue;
            }
            byte += 0x20;
            escape = 0;
        } else if (byte == 0x7d) {
            escape = 1;
            continue;
        }
        if (n == 11) bad = 1;
        else frame[n++] = (unsigned char)byte;
    }
    if (bad || escape || n) puts("BAD");
    return 0;
}
