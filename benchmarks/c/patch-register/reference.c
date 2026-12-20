#include <stdio.h>
#include <string.h>

static void apply(char *line, char *live) {
    char work[9];
    memcpy(work, live, sizeof work);
    int step = 0;
    for (char *p = strtok(line, " \n"); p; p = strtok(NULL, " \n")) {
        ++step;
        int a = p[1] - '0';
        if (p[0] == 'C') {
            int b = p[2] - '0', n = p[3] - '0';
            if (a + n > 8 || b + n > 8) {
                printf("RANGE %d %s\n", step, live);
                return;
            }
            memmove(work + b, work + a, n);
        } else if (a >= 8) {
            printf("RANGE %d %s\n", step, live);
            return;
        } else if (p[0] == 'W') {
            work[a] = p[2];
        } else if (work[a] != p[2]) {
            printf("MISMATCH %d %s\n", step, live);
            return;
        }
    }
    unsigned mask = 0;
    for (int i = 0; i < 8; ++i)
        if (live[i] != work[i]) mask |= 1u << i;
    memcpy(live, work, sizeof work);
    printf("OK %02X %s\n", mask, live);
}

int main(void) {
    char live[9] = "ABCDEFGH", line[41];
    while (fgets(line, sizeof line, stdin)) apply(line, live);
    return 0;
}
