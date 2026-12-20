#include <stdio.h>
#include <string.h>

static int hex(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void render(const char *s, int cap) {
    char buffer[10] = "";
    int needed = 0, used = 0, consumed = 0;
    for (; *s; s += 2) {
        int a = hex(s[0]), b = hex(s[1]);
        if (a < 0 || b < 0) {
            puts("ERROR");
            return;
        }
        int byte = a * 16 + b;
        char token[5];
        int len;
        if (byte < 32 || byte > 126) {
            len = sprintf(token, "\\x%02X", (unsigned)byte);
        } else if (byte == '"' || byte == '\\') {
            len = sprintf(token, "\\%c", byte);
        } else {
            token[0] = (char)byte;
            len = 1;
        }
        if (used == needed && used + len < cap) {
            memcpy(buffer + used, token, len);
            used += len;
            ++consumed;
        }
        needed += len;
    }
    printf("%s:%d:%d:[%s]\n", needed < cap ? "OK" : "CUT", needed, consumed, buffer);
}

int main(void) {
    char line[68];
    while (fgets(line, sizeof line, stdin)) {
        line[strcspn(line, "\n")] = 0;
        render(line + 2, line[0] - '0');
    }
    return 0;
}
