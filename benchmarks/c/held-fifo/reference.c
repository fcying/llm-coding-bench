#include <stdio.h>
#include <string.h>

#define CAP 8
static char slots[CAP];
static int head, held, ready;

static int index_at(int offset) {
    return (head + offset) % CAP;
}

static void show(int offset, int count) {
    if (!count) putchar('-');
    for (int i = 0; i < count; ++i) putchar(slots[index_at(offset + i)]);
}

int main(void) {
    char op[7], word[10];
    int n;
    while (scanf("%6s", op) == 1) {
        if (!strcmp(op, "PUT")) {
            if (scanf("%9s", word) != 1) return 1;
            n = (int)strlen(word);
            if (n > CAP - held - ready) {
                puts("NO");
                continue;
            }
            for (int i = 0; i < n; ++i)
                slots[index_at(held + ready + i)] = word[i];
            ready += n;
        } else if (!strcmp(op, "TAKE")) {
            if (scanf("%d", &n) != 1) return 1;
            if (n > ready) {
                puts("NO");
                continue;
            }
            show(held, n);
            putchar('\n');
            held += n;
            ready -= n;
            continue;
        } else if (!strcmp(op, "ACK")) {
            if (scanf("%d", &n) != 1) return 1;
            if (n > held) {
                puts("NO");
                continue;
            }
            head = index_at(n);
            held -= n;
        } else if (!strcmp(op, "CANCEL")) {
            ready += held;
            held = 0;
        } else {
            show(0, held);
            putchar(' ');
            show(held, ready);
            printf(" %d\n", CAP - held - ready);
            continue;
        }
        puts("OK");
    }
    return 0;
}
