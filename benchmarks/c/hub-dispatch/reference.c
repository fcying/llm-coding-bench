#include <stdio.h>
#include <string.h>

#define LEVEL 0x8100u

typedef struct { unsigned pins, pending, mask; } Hub;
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

static unsigned visible(const Hub *h) {
    return h->pending & ~h->mask;
}

static void report(const Hub *h) {
    printf("%04X %04X\n", h->pending, visible(h));
}

static void poll_hub(Hub *h, unsigned budget) {
    unsigned snapshot = visible(h), served = 0;
    for (size_t i = 0; i < sizeof routes / sizeof routes[0] && budget; ++i) {
        if (!(snapshot & routes[i].bit)) continue;
        putchar(routes[i].name);
        served |= routes[i].bit;
        --budget;
    }
    if (!served) putchar('-');
    putchar(' ');
    ack(h, served);
    report(h);
}

int main(void) {
    Hub hub = {0, 0, 0x0020u};
    char cmd[7];
    unsigned value;
    while (scanf("%6s", cmd) == 1) {
        if (!strcmp(cmd, "READ")) {
            report(&hub);
            continue;
        }
        if (scanf("%x", &value) != 1) return 1;
        if (!strcmp(cmd, "SAMPLE")) drive(&hub, value);
        else if (!strcmp(cmd, "CLEAR")) ack(&hub, value);
        else if (!strcmp(cmd, "BLOCK")) hub.mask = value;
        else poll_hub(&hub, value);
    }
    return 0;
}
