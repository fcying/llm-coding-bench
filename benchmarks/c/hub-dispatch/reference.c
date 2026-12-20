#include <stdio.h>
#include <string.h>

typedef struct { unsigned pins, pending, mask; } Hub;
#define LEVEL 0x8100u
#define BOOT_MASK 0x0020u
static const struct { unsigned bit; char name; } routes[] = {
    {0x0004u, 'T'}, {0x8000u, 'P'}, {0x0020u, 'A'},
    {0x0100u, 'F'}, {0x0001u, 'M'}
};

static void drive(Hub *h, unsigned v) {
    h->pending |= v & (~h->pins | LEVEL);
    h->pins = v;
}
static void ack(Hub *h, unsigned ones) {
    h->pending = (h->pending & ~ones) | (h->pins & LEVEL);
}
static unsigned visible(const Hub *h) { return h->pending & ~h->mask; }

static void report(const Hub *h) {
    printf("%04X %04X\n", h->pending, visible(h));
}

typedef struct { unsigned pins, mask; char result; } Step;
static Step script[128];
static unsigned head, tail;

static int invoke(Hub *h) {
    if (head == tail) return 1;
    Step s = script[head++];
    drive(h, s.pins);
    h->mask = s.mask;
    return s.result == 'Y';
}

static void poll_hub(Hub *h, unsigned budget) {
    static size_t cursor;
    size_t count = sizeof routes / sizeof routes[0];
    size_t start = cursor;
    unsigned snapshot = visible(h);
    int attempted = 0;
    for (size_t step = 0; step < count && budget; ++step) {
        size_t i = (start + step) % count;
        unsigned bit = routes[i].bit;
        if (!(snapshot & visible(h) & bit)) continue;
        attempted = 1;
        ack(h, bit);
        putchar(routes[i].name);
        int delivered = invoke(h);
        if (delivered) {
            cursor = (i + 1) % count;
            --budget;
        } else {
            h->pending |= bit;
            putchar('!');
        }
    }
    if (!attempted) putchar('-');
    putchar(' ');
    report(h);
}

int main(void) {
    Hub h = {0, 0, BOOT_MASK};
    char cmd[7];
    unsigned v;
    for (;;) {
        int read = scanf("%6s", cmd);
        if (read != 1) break;
        if (!strcmp(cmd, "READ")) report(&h);
        else if (!strcmp(cmd, "HOOK")) {
            Step *s = &script[tail++];
            read = scanf("%x%x %c", &s->pins, &s->mask, &s->result);
            if (read != 3) return 1;
        } else {
            read = scanf("%x", &v);
            if (read != 1) return 1;
            if (!strcmp(cmd, "SAMPLE")) drive(&h, v);
            else if (!strcmp(cmd, "BLOCK")) h.mask = v;
            else if (!strcmp(cmd, "CLEAR")) ack(&h, v);
            else poll_hub(&h, v);
        }
    }
    return 0;
}
