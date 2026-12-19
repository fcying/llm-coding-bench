#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int hexval(char c) { if (c >= '0' && c <= '9') return c-'0'; if (c >= 'a' && c <= 'f') return c-'a'+10; if (c >= 'A' && c <= 'F') return c-'A'+10; return -1; }
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        char out[4098]; size_t j = 0; int ok = 1;
        for (size_t i = 0; i < n; i++) {
            if (s[i] != '%') out[j++] = s[i];
            else {
                if (i+2 >= n) { ok = 0; break; }
                int a = hexval(s[i+1]), b = hexval(s[i+2]);
                if (a < 0 || b < 0 || a*16+b < 32 || a*16+b > 126) { ok = 0; break; }
                out[j++] = (char)(a*16+b); i += 2;
            }
        }
        if (!ok) puts("ERROR"); else { fwrite(out, 1, j, stdout); putchar('\n'); }
    }
    return 0;
}
