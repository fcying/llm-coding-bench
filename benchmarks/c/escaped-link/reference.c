#include <stdio.h>
#include <string.h>

struct packet {
    unsigned char seq, size, payload[8];
};

static void deliver(const unsigned char *p) {
    static struct packet last[4];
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

// Return the next raw cursor on success, zero on any framing error.
static int decode(const unsigned char *wire, int pos, int end, unsigned char *frame) {
    unsigned sum = 0;
    int need = 4;
    for (int i = 0; i < need; ++i) {
        if (pos == end) return 0;
        unsigned v = wire[pos++];
        if (v == 0x7d) {
            if (pos == end) return 0;
            v = wire[pos++];
            if (v != 0x5d && v != 0x5e) return 0;
            v += 0x20;
        }
        if (i == 0 && v > 3) return 0;
        if (i == 2) {
            if (v > 8) return 0;
            need += (int)v;
        }
        frame[i] = (unsigned char)v;
        sum += v;
    }
    if (sum % 256 != 0) return 0;
    return pos;
}

int main(void) {
    unsigned char wire[4096], frame[12];
    int end = 0;
    unsigned byte;
    for (;;) {
        int read = scanf("%2x", &byte);
        if (read != 1) break;
        wire[end++] = (unsigned char)byte;
    }
    for (int pos = 0; pos < end;) {
        unsigned sync = wire[pos++];
        if (sync != 0x7e) continue;
        int next = decode(wire, pos, end, frame);
        if (!next) {
            puts("BAD");
            continue;
        }
        deliver(frame);
        pos = next;
    }
    return 0;
}
