#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        unsigned long value = strtoul(s, NULL, 10);
        if (value > 1000000) puts("ERROR"); else printf("%lu\n", value);
    }
    return 0;
}
