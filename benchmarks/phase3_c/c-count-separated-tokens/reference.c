#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        size_t count = 0; int inside = 0;
        for (size_t i = 0; i < n; i++) {
            if (s[i] == ' ') inside = 0;
            else if (!inside) { count++; inside = 1; }
        }
        printf("%zu\n", count);
    }
    return 0;
}
