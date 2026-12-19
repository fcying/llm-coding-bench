#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        size_t best = 0, run = 0;
        for (size_t i = 0; i < n; i++) {
            if (s[i] >= '0' && s[i] <= '9') { if (++run > best) best = run; }
            else run = 0;
        }
        printf("%zu\n", best);
    }
    return 0;
}
