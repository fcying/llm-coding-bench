#include <stdio.h>
#include <stdlib.h>

typedef unsigned long long Size;

static void resolve(char mode, Size size, const char *offset, Size count, Size unit) {
    int relative = offset[0] == '-';
    Size distance = strtoull(offset + relative, NULL, 10);
    if (distance > size) {
        puts("RANGE");
        return;
    }
    Size start = distance;
    if (relative) start = size - distance;
    Size available = size - start;
    Size actual;
    if (count > available / unit) {
        if (mode == 'W') {
            puts("RANGE");
            return;
        }
        actual = available;
    } else actual = count * unit;
    printf("OK %llu %llu\n", start, actual);
}

int main(void) {
    char mode, offset[22];
    Size size, count, unit;
    for (;;) {
        int read = scanf(" %c%llu%21s%llu%llu", &mode, &size, offset, &count, &unit);
        if (read != 5) break;
        resolve(mode, size, offset, count, unit);
    }
    return 0;
}
