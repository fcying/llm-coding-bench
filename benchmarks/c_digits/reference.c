#include <stdio.h>

int main(void) {
    char line[4098];
    while (fgets(line, sizeof line, stdin)) {
        int count = 0;
        for (int i = 0; line[i] && line[i] != '\n'; ++i)
            if (line[i] >= '0' && line[i] <= '9') ++count;
        printf("%d\n", count);
    }
    return 0;
}
