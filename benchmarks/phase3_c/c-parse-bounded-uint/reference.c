#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        unsigned long value = 0; int ok = n > 0 && !(n > 1 && s[0] == '0');
        for (size_t i = 0; i < n; i++) {
            if (s[i] < '0' || s[i] > '9') ok = 0;
            else if (value <= 1000000) value = value * 10 + (unsigned)(s[i]-'0');
        }
        if (!ok || value > 1000000) puts("ERROR"); else printf("%lu\n", value);
    }
    return 0;
}
