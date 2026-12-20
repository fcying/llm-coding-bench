#include <stdio.h>
#include <string.h>

int main(void) {
    char s[130];
    while (fgets(s, sizeof s, stdin)) {
        s[strcspn(s, "\n")] = 0;
        unsigned long value = 0;
        int valid = 1;
        for (size_t i = 0; s[i]; ++i) {
            if (s[i] < '0' || s[i] > '9') {
                valid = 0;
                break;
            }
            value = value * 10 + (s[i] - '0');
            if (value > 65535) {
                valid = 0;
                break;
            }
        }
        if (valid && value != 0) printf("%lu\n", value);
        else puts("INVALID");
    }
    return 0;
}
