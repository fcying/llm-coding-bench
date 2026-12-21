#include <stdio.h>
#include <string.h>

static char data[5][3];
static int refs[5], map[4][2];  // page zero means absent

static int take(void) {
    for (int p = 1; p <= 4; ++p)
        if (!refs[p]) {
            refs[p] = 1;
            return p;
        }
    return 0;
}

static void drop(int h) {
    for (int i = 0; i < 2; ++i) {
        int p = map[h][i];
        if (p) --refs[p];
        map[h][i] = 0;
    }
}

static const char *create(int h) {
    if (map[h][0]) return "BUSY";
    for (int i = 0; i < 2; ++i) {
        int p = take();
        if (!p) {
            drop(h);
            return "FULL";
        }
        map[h][i] = p;
        memset(data[p], '0', 3);
    }
    return "OK";
}

static const char *share(int s, int d, int half) {
    if (!map[s][0]) return "MISSING";
    int a = map[s][0], b = map[s][1];
    if (half >= 0) {
        a = map[s][half];
        b = a;
    }
    drop(d);
    map[d][0] = a;
    map[d][1] = b;
    ++refs[a];
    ++refs[b];
    return "OK";
}

static const char *patch(int h, int pos, const char *w) {
    int *m = map[h];
    if (!m[0]) return "MISSING";
    int n = (int)strlen(w);
    if (pos + n > 6) return "RANGE";
    char next[6];
    for (int i = 0; i < 2; ++i) memcpy(next + 3*i, data[m[i]], 3);
    memcpy(next + pos, w, n);

    int first = m[0];
    for (int i = 0; i < 2; ++i) {
        int p = m[i];
        if (refs[p] == 1 || !memcmp(data[p], next + 3*i, 3)) continue;
        int q = take();
        if (!q) {
            if (m[0] != first) {
                --refs[m[0]];
                ++refs[first];
                m[0] = first;
            }
            return "FULL";
        }
        --refs[p];
        m[i] = q;
    }
    for (int i = 0; i < 2; ++i) memcpy(data[m[i]], next + 3*i, 3);
    return "OK";
}

int main(void) {
    char line[20];
    for (;;) {
        char *input = fgets(line, sizeof line, stdin);
        if (!input) break;
        line[strcspn(line, "\n")] = 0;
        if (line[0] == 'F') {
            int n = 0;
            for (int p = 1; p <= 4; ++p) n += !refs[p];
            printf("%d\n", n);
            continue;
        }
        char *args = strchr(line, ' ') + 1;
        int h = args[0] - '0';
        switch (line[0]) {
        case 'N': puts(create(h)); break;
        case 'D': drop(h); puts("OK"); break;
        case 'C': puts(share(h, args[2]-'0', -1)); break;
        case 'T': puts(share(h, args[4]-'0', args[2]-'0')); break;
        case 'W': puts(patch(h, args[2]-'0', args+4)); break;
        case 'R':
            if (!map[h][0]) puts("MISSING");
            else printf("%.3s%.3s\n", data[map[h][0]], data[map[h][1]]);
        }
    }
    return 0;
}
