#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        for (size_t i = 0; i < n; i++) if (s[i] >= 'A' && s[i] <= 'Z') s[i] += 'a' - 'A';
        fwrite(s, 1, n, stdout); putchar('\n');
    }
    return 0;
}
