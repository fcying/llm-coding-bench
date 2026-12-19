#include <stdio.h>
#include <string.h>
#include <stdlib.h>
int main(void) {
    char s[4098];
    while (fgets(s, sizeof s, stdin)) {
        size_t n = strlen(s);
        if (n && s[n-1] == '\n') s[--n] = 0;
        size_t a = 0, b = n;
        while (a < b && s[a] == ' ') a++;
        while (b > a && s[b-1] == ' ') b--;
        fwrite(s+a, 1, b-a, stdout); putchar('\n');
    }
    return 0;
}
