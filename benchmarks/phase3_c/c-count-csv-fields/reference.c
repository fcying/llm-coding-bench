#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        size_t i = 0, count = 0; int ok = 1;
        for (;;) {
            count++;
            if (i < n && s[i] == '"') {
                int closed = 0; i++;
                while (i < n) {
                    if (s[i] == '"') {
                        if (i+1 < n && s[i+1] == '"') i += 2;
                        else { i++; closed = 1; break; }
                    } else i++;
                }
                if (!closed || (i < n && s[i] != ',')) { ok = 0; break; }
            } else {
                while (i < n && s[i] != ',') { if (s[i] == '"') ok = 0; i++; }
            }
            if (i == n) break;
            i++;
        }
        if (ok) printf("%zu\n", count); else puts("ERROR");
    }
    return 0;
}
