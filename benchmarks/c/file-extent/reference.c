#include <stdio.h>

static void resolve(char mode, long long size, long long offset, long long count) {
    long long start = offset < 0 ? size + offset : offset;
    if (start < 0 || start > size) {
        puts("RANGE");
        return;
    }
    long long available = size - start;
    if (count > available) {
        if (mode == 'W') {
            puts("RANGE");
            return;
        }
        count = available;
    }
    printf("OK %lld %lld\n", start, count);
}

int main(void) {
    char mode;
    long long size, offset, count;
    while (scanf(" %c%lld%lld%lld", &mode, &size, &offset, &count) == 4)
        resolve(mode, size, offset, count);
    return 0;
}
