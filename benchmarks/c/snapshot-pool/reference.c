#include <stdio.h>
#include <string.h>

typedef struct {
    int refs;
    char bytes[3];
} Page;

static Page pages[4];
static int map[4][2] = {{-1,-1}, {-1,-1}, {-1,-1}, {-1,-1}};

static int reserve(void) {
    for (int i = 0; i < 4; ++i) {
        if (pages[i].refs == 0) {
            pages[i].refs = 1;
            return i;
        }
    }
    return -1;
}

static void drop(int h) {
    for (int j = 0; j < 2; ++j) {
        int p = map[h][j];
        if (p >= 0) --pages[p].refs;
        map[h][j] = -1;
    }
}

static const char *create(int h) {
    if (map[h][0] >= 0) return "BUSY";
    for (int j = 0; j < 2; ++j) {
        int p = reserve();
        if (p < 0) {
            drop(h);
            return "FULL";
        }
        memset(pages[p].bytes, '0', 3);
        map[h][j] = p;
    }
    return "OK";
}

static const char *clone_to(int src, int dst) {
    if (map[src][0] < 0) return "MISSING";
    if (src == dst) return "OK";
    drop(dst);
    for (int j = 0; j < 2; ++j) {
        map[dst][j] = map[src][j];
        ++pages[map[dst][j]].refs;
    }
    return "OK";
}

static const char *patch(int h, int pos, const char *word) {
    if (map[h][0] < 0) return "MISSING";
    int n = (int)strlen(word);
    if (pos + n > 6) return "RANGE";
    char next[6];
    for (int j = 0; j < 2; ++j)
        memcpy(next + 3*j, pages[map[h][j]].bytes, 3);
    memcpy(next + pos, word, n);

    int copy[2] = {-1, -1};
    for (int j = 0; j < 2; ++j) {
        Page *old = &pages[map[h][j]];
        if (old->refs == 1 || !memcmp(old->bytes, next + 3*j, 3)) continue;
        copy[j] = reserve();
        if (copy[j] < 0) {
            if (copy[0] >= 0) --pages[copy[0]].refs;
            return "FULL";
        }
    }
    for (int j = 0; j < 2; ++j) {
        if (copy[j] >= 0) {
            --pages[map[h][j]].refs;
            map[h][j] = copy[j];
        }
        memcpy(pages[map[h][j]].bytes, next + 3*j, 3);
    }
    return "OK";
}

int main(void) {
    char op[6], word[7];
    int h, arg;
    while (scanf("%5s", op) == 1) {
        if (!strcmp(op, "FREE")) {
            int free_count = 0;
            for (int i = 0; i < 4; ++i) free_count += pages[i].refs == 0;
            printf("%d\n", free_count);
            continue;
        }
        if (scanf("%d", &h) != 1) return 1;
        if (!strcmp(op, "NEW")) puts(create(h));
        else if (!strcmp(op, "DROP")) {
            drop(h);
            puts("OK");
        } else if (!strcmp(op, "CLONE")) {
            if (scanf("%d", &arg) != 1) return 1;
            puts(clone_to(h, arg));
        } else if (!strcmp(op, "WRITE")) {
            if (scanf("%d%6s", &arg, word) != 2) return 1;
            puts(patch(h, arg, word));
        } else if (map[h][0] < 0) puts("MISSING");
        else {
            for (int j = 0; j < 2; ++j) fwrite(pages[map[h][j]].bytes, 1, 3, stdout);
            putchar('\n');
        }
    }
    return 0;
}
