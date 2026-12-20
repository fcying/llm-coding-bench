#include <stdio.h>
#include <string.h>

static int digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return -1;
}

static long long absolute(const unsigned char *p) {
    return p[0] * 16777216LL + p[1] * 65536LL + p[2] * 256LL + p[3];
}

static int decode(const char *s, long long *samples) {
    size_t len = strlen(s);
    if (len % 2 || len < 10) return 0;
    size_t n = len / 2;
    unsigned char data[128];
    for (size_t i = 0; i < n; ++i) {
        int hi = digit(s[2*i]), lo = digit(s[2*i+1]);
        if (hi < 0 || lo < 0) return 0;
        data[i] = (unsigned char)(16 * hi + lo);
    }
    int count = data[0];
    if (count < 1 || count > 16) return 0;
    samples[0] = absolute(data + 1);
    int used = 1;
    size_t pos = 5;
    while (used < count) {
        if (pos == n) return 0;
        int op = data[pos++];
        if (op == 1) {
            if (n - pos < 2) return 0;
            long d = data[pos] * 256L + data[pos+1];
            if (d >= 32768L) d -= 65536L;
            long long next = samples[used-1] + d;
            if (next < 0 || next > 4294967295LL) return 0;
            samples[used++] = next;
            pos += 2;
        } else if (op == 2) {
            if (pos == n) return 0;
            int k = data[pos++];
            if (k == 0 || k > count - used) return 0;
            long long last = samples[used-1];
            while (k-- > 0) samples[used++] = last;
        } else if (op == 3) {
            if (n - pos < 4) return 0;
            samples[used++] = absolute(data + pos);
            pos += 4;
        } else return 0;
    }
    return pos == n ? count : 0;
}

int main(void) {
    char line[258];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        long long samples[16];
        int count = decode(line, samples);
        if (!count) puts("BAD");
        for (int i = 0; i < count; ++i)
            printf("%s%lld%s", i ? " " : "", samples[i], i + 1 == count ? "\n" : "");
    }
    return 0;
}
