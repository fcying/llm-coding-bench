#include <stdio.h>

/* The transmitter builds the complete wire image in a small scratch buffer. */
enum Mode { NORMAL, RAW_SEQ, RAW_ESCAPE, STALE_TAIL, WIRE_SUM, RAW_CHECK, EXTRA_FLAG };

static void emit(int *wire, int *used, int value, int quote) {
    if (quote && (value == 125 || value == 126)) {
        wire[(*used)++] = 125;
        value ^= 32;
    }
    wire[(*used)++] = value;
}

static int transmit(int seq, int n, int a, int b, int k, enum Mode mode) {
    int wire[12] = {126}, used = 1;
    int payload[] = {a, b};
    int sum = seq + n;
    emit(wire, &used, seq, mode != RAW_SEQ);
    wire[used++] = n;
    for (int i = 0; i < n; ++i) {
        sum += payload[i];
        emit(wire, &used, payload[i], mode != RAW_ESCAPE || payload[i] != 125);
    }
    if (mode == STALE_TAIL) {
        for (int i = n; i < 2; ++i) sum += payload[i];
    }
    if (mode == WIRE_SUM) {
        sum = 0;
        for (int i = 1; i < used; ++i) sum += wire[i];
    }
    emit(wire, &used, (256 - sum % 256) % 256, mode != RAW_CHECK);
    wire[used++] = 126;
    if (mode == EXTRA_FLAG) wire[used++] = 126;
    return k < used ? wire[k] : -1;
}

/* Independent indexed lookup: subtract logical octets from an 8-bit
   residue, then skip complete codewords without assembling a frame. */
static int lookup(int seq, int n, int a, int b, int k) {
    if (!k) return 126;
    unsigned check = 0u - seq - n;
    if (n >= 1) check -= a;
    if (n == 2) check -= b;
    int fields[] = {seq, n, a, b, 0};
    fields[2 + n] = (int)(check & 255u);
    --k;
    for (int j = 0; j < n + 3; ++j) {
        int x = fields[j];
        int width = (x >= 0x7d && x <= 0x7e) ? 2 : 1;
        if (k < width) return width == 1 ? x : (k ? x - 32 : 0x7d);
        k -= width;
    }
    return k == 0 ? 126 : -1;
}

int main(void) {
    int seq, n, a, b, k;
    while (scanf("%d%d%d%d%d", &seq, &n, &a, &b, &k) == 5) {
        printf("%d", lookup(seq, n, a, b, k));
        for (int mode = NORMAL; mode <= EXTRA_FLAG; ++mode)
            printf(" %d", transmit(seq, n, a, b, k, mode));
        putchar('\n');
    }
    return 0;
}
