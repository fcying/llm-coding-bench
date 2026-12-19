#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int hexval(char c) { if (c >= '0' && c <= '9') return c-'0'; if (c >= 'a' && c <= 'f') return c-'a'+10; if (c >= 'A' && c <= 'F') return c-'A'+10; return -1; }
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        char out[4098]; size_t j = 0;
        for (size_t i = 0; i < n; i++) {
            if (s[i] == '+') out[j++] = ' ';
            else if (s[i] == '%' && i+2 < n && hexval(s[i+1]) >= 0 && hexval(s[i+2]) >= 0) { out[j++] = (char)(hexval(s[i+1])*16+hexval(s[i+2])); i += 2; }
            else out[j++] = s[i];
        }
        fwrite(out, 1, j, stdout); putchar('\n');
    }
    return 0;
}
