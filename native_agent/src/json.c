#include "agent.h"

#include <string.h>

struct cursor {
    const char *p;
    const char *end;
    int depth;
};

static void skip_ws(struct cursor *c)
{
    while (c->p < c->end && (*c->p == ' ' || *c->p == '\t' || *c->p == '\n' || *c->p == '\r'))
        c->p++;
}

static bool hex4(const char *p, unsigned *out)
{
    unsigned v = 0;
    for (int i = 0; i < 4; i++) {
        char ch = p[i];
        v <<= 4;
        if (ch >= '0' && ch <= '9')
            v |= (unsigned)(ch - '0');
        else if (ch >= 'a' && ch <= 'f')
            v |= (unsigned)(ch - 'a' + 10);
        else if (ch >= 'A' && ch <= 'F')
            v |= (unsigned)(ch - 'A' + 10);
        else
            return false;
    }
    *out = v;
    return true;
}

/* Parses a string; decodes into out when out is not NULL. */
static bool parse_string(struct cursor *c, char *out, size_t cap)
{
    size_t n = 0;
    if (c->p >= c->end || *c->p != '"')
        return false;
    c->p++;
    while (c->p < c->end) {
        unsigned char ch = (unsigned char)*c->p++;
        unsigned code;
        if (ch == '"') {
            if (out) {
                if (n >= cap)
                    return false;
                out[n] = '\0';
            }
            return true;
        }
        if (ch < 0x20)
            return false;
        code = ch;
        if (ch == '\\') {
            if (c->p >= c->end)
                return false;
            ch = (unsigned char)*c->p++;
            switch (ch) {
            case '"': case '\\': case '/': code = ch; break;
            case 'b': code = '\b'; break;
            case 'f': code = '\f'; break;
            case 'n': code = '\n'; break;
            case 'r': code = '\r'; break;
            case 't': code = '\t'; break;
            case 'u':
                if (c->end - c->p < 4 || !hex4(c->p, &code))
                    return false;
                c->p += 4;
                /* Station frames are ASCII; other code points are not needed. */
                if (code == 0 || code > 0x7f)
                    code = '?';
                break;
            default:
                return false;
            }
        }
        if (out) {
            if (n + 1 >= cap)
                return false;
            out[n++] = (char)code;
        }
    }
    return false;
}

static bool parse_value(struct cursor *c);

static bool parse_literal(struct cursor *c, const char *word)
{
    size_t len = strlen(word);
    if ((size_t)(c->end - c->p) < len || memcmp(c->p, word, len) != 0)
        return false;
    c->p += len;
    return true;
}

static bool parse_number(struct cursor *c)
{
    const char *start = c->p;
    if (c->p < c->end && *c->p == '-')
        c->p++;
    while (c->p < c->end && ((*c->p >= '0' && *c->p <= '9') || *c->p == '.' ||
                             *c->p == 'e' || *c->p == 'E' || *c->p == '+' || *c->p == '-'))
        c->p++;
    return c->p > start && c->p[-1] >= '0' && c->p[-1] <= '9';
}

static bool parse_container(struct cursor *c, char open, char close)
{
    bool first = true;
    if (++c->depth > 16)
        return false;
    c->p++;
    for (;;) {
        skip_ws(c);
        if (c->p >= c->end)
            return false;
        if (*c->p == close && first) {
            c->p++;
            break;
        }
        if (open == '{') {
            if (!parse_string(c, NULL, 0))
                return false;
            skip_ws(c);
            if (c->p >= c->end || *c->p++ != ':')
                return false;
        }
        if (!parse_value(c))
            return false;
        skip_ws(c);
        if (c->p >= c->end)
            return false;
        if (*c->p == close) {
            c->p++;
            break;
        }
        if (*c->p++ != ',')
            return false;
        first = false;
    }
    c->depth--;
    return true;
}

static bool parse_value(struct cursor *c)
{
    skip_ws(c);
    if (c->p >= c->end)
        return false;
    switch (*c->p) {
    case '{': return parse_container(c, '{', '}');
    case '[': return parse_container(c, '[', ']');
    case '"': return parse_string(c, NULL, 0);
    case 't': return parse_literal(c, "true");
    case 'f': return parse_literal(c, "false");
    case 'n': return parse_literal(c, "null");
    default: return parse_number(c);
    }
}

bool json_valid(const char *text, size_t len)
{
    struct cursor c = {text, text + len, 0};
    if (!parse_value(&c))
        return false;
    skip_ws(&c);
    return c.p == c.end;
}

/* c stands at '{'. Finds key, rejecting duplicates; value is left at its value. */
static bool find_key(struct cursor c, const char *key, struct cursor *value)
{
    char name[64];
    bool matched = false;
    skip_ws(&c);
    if (c.p >= c.end || *c.p != '{')
        return false;
    c.p++;
    for (;;) {
        bool named;
        skip_ws(&c);
        if (c.p >= c.end)
            return false;
        if (*c.p == '}')
            return matched;
        {
            struct cursor probe = c;
            named = parse_string(&probe, name, sizeof name);
        }
        /* The text is known to be valid; an overlong key is simply not ours. */
        if (!parse_string(&c, NULL, 0))
            return false;
        skip_ws(&c);
        c.p++; /* ':' */
        skip_ws(&c);
        if (named && strcmp(name, key) == 0) {
            /* A repeated key would make the station's meaning ambiguous. */
            if (matched)
                return false;
            matched = true;
            *value = c;
        }
        if (!parse_value(&c))
            return false;
        skip_ws(&c);
        if (c.p < c.end && *c.p == ',')
            c.p++;
    }
}

bool json_string(const char *text, size_t len, const char *const *path, char *out,
                 size_t cap)
{
    struct cursor c = {text, text + len, 0};
    if (!json_valid(text, len) || !*path)
        return false;
    for (; *path; path++) {
        struct cursor value;
        if (!find_key(c, *path, &value))
            return false;
        c = value;
        c.depth = 0;
    }
    return parse_string(&c, out, cap);
}

bool json_true(const char *text, size_t len, const char *key)
{
    struct cursor c = {text, text + len, 0}, value;
    if (!json_valid(text, len) || !find_key(c, key, &value))
        return false;
    return (size_t)(value.end - value.p) >= 4 && memcmp(value.p, "true", 4) == 0;
}

int json_flag(const char *text, size_t len, const char *key)
{
    const char *value;
    size_t value_len;
    if (!json_raw(text, len, key, &value, &value_len))
        return -1;
    if (value_len == 4 && memcmp(value, "true", 4) == 0)
        return 1;
    if (value_len == 5 && memcmp(value, "false", 5) == 0)
        return 0;
    return -1;
}

bool json_raw(const char *text, size_t len, const char *key, const char **value,
              size_t *value_len)
{
    struct cursor c = {text, text + len, 0}, start, stop;
    if (!json_valid(text, len) || !find_key(c, key, &start))
        return false;
    stop = start;
    if (!parse_value(&stop))
        return false;
    *value = start.p;
    *value_len = (size_t)(stop.p - start.p);
    return true;
}

bool json_int(const char *text, size_t len, const char *key, long *out)
{
    const char *value;
    size_t n;
    long result = 0;
    if (!json_raw(text, len, key, &value, &n) || n < 1 || n > 9)
        return false;
    for (size_t i = 0; i < n; i++) {
        if (value[i] < '0' || value[i] > '9')
            return false;
        result = result * 10 + (value[i] - '0');
    }
    *out = result;
    return true;
}

size_t json_compact(const char *text, size_t len, char *out, size_t cap)
{
    size_t n = 0;
    bool in_string = false;
    if (!json_valid(text, len))
        return 0;
    for (size_t i = 0; i < len; i++) {
        char ch = text[i];
        if (in_string) {
            if (ch == '\\' && i + 1 < len) {
                if (n + 2 >= cap)
                    return 0;
                out[n++] = ch;
                out[n++] = text[++i];
                continue;
            }
            if (ch == '"')
                in_string = false;
        } else if (ch == '"') {
            in_string = true;
        } else if (ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r') {
            continue;
        }
        if (n + 1 >= cap)
            return 0;
        out[n++] = ch;
    }
    out[n] = '\0';
    return n;
}

size_t json_quote(char *out, size_t at, size_t cap, const char *value)
{
    static const char hex[] = "0123456789abcdef";
    if (at + 1 >= cap)
        return 0;
    out[at++] = '"';
    for (; *value; value++) {
        unsigned char ch = (unsigned char)*value;
        if (at + 7 >= cap)
            return 0;
        if (ch == '"' || ch == '\\') {
            out[at++] = '\\';
            out[at++] = (char)ch;
        } else if (ch < 0x20) {
            out[at++] = '\\';
            out[at++] = 'u';
            out[at++] = '0';
            out[at++] = '0';
            out[at++] = hex[ch >> 4];
            out[at++] = hex[ch & 15];
        } else {
            out[at++] = (char)ch;
        }
    }
    out[at++] = '"';
    out[at] = '\0';
    return at;
}
