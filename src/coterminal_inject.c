#include <stdio.h>
#include <ctype.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include <termios.h>

static int write_bytes(int fd, const char *bytes, size_t len) {
    for (size_t i = 0; i < len; i++) {
        if (ioctl(fd, TIOCSTI, &bytes[i]) < 0) {
            perror("ioctl TIOCSTI");
            return -1;
        }
    }
    return 0;
}

static const char* key_to_sequence(const char *name, size_t *out_len) {
    static char sequence[32];
    char normalized[80];
    size_t len = strlen(name);
    if (!len || len >= sizeof(normalized)) return NULL;
    for (size_t i = 0; i <= len; i++) normalized[i] = name[i] == '-' ? '+' : (char)tolower((unsigned char)name[i]);
    char *base = normalized, *plus;
    int modifier = 0;
    while ((plus = strchr(base, '+'))) {
        *plus = '\0';
        int bit = strcmp(base, "shift") == 0 ? 1 :
            (strcmp(base, "alt") == 0 || strcmp(base, "meta") == 0) ? 2 :
            (strcmp(base, "ctrl") == 0 || strcmp(base, "control") == 0) ? 4 : 0;
        if (!bit || (modifier & bit)) return NULL;
        modifier |= bit;
        base = plus + 1;
    }
    if (strncmp(base, "arrow", 5) == 0) base += 5;
    char suffix = strcmp(base, "up") == 0 ? 'A' : strcmp(base, "down") == 0 ? 'B' :
        strcmp(base, "right") == 0 ? 'C' : strcmp(base, "left") == 0 ? 'D' :
        strcmp(base, "home") == 0 ? 'H' : strcmp(base, "end") == 0 ? 'F' : 0;
    int number = strcmp(base, "insert") == 0 ? 2 :
        (strcmp(base, "delete") == 0 || strcmp(base, "del") == 0) ? 3 :
        (strcmp(base, "pageup") == 0 || strcmp(base, "pgup") == 0) ? 5 :
        (strcmp(base, "pagedown") == 0 || strcmp(base, "pgdn") == 0) ? 6 : 0;
    if (suffix) {
        *out_len = modifier ? (size_t)snprintf(sequence, sizeof(sequence), "\x1b[1;%d%c", modifier + 1, suffix) :
            (size_t)snprintf(sequence, sizeof(sequence), "\x1b[%c", suffix);
    } else if (number) {
        *out_len = modifier ? (size_t)snprintf(sequence, sizeof(sequence), "\x1b[%d;%d~", number, modifier + 1) :
            (size_t)snprintf(sequence, sizeof(sequence), "\x1b[%d~", number);
    } else if (strcmp(base, "tab") == 0 && modifier == 1) {
        memcpy(sequence, "\x1b[Z", 3); *out_len = 3;
    } else if (strlen(base) == 1 && base[0] >= 'a' && base[0] <= 'z') {
        if ((modifier & 5) == 5) return NULL;
        char value = modifier & 4 ? base[0] - 96 : modifier & 1 ? (char)toupper(base[0]) : base[0];
        *out_len = 0;
        if (modifier & 2) sequence[(*out_len)++] = 27;
        sequence[(*out_len)++] = value;
    } else if (!modifier) {
        char value;
        if (strcmp(base, "enter") == 0 || strcmp(base, "return") == 0) value = 13;
        else if (strcmp(base, "space") == 0) value = 32;
        else if (strcmp(base, "tab") == 0) value = 9;
        else if (strcmp(base, "esc") == 0 || strcmp(base, "escape") == 0) value = 27;
        else if (strcmp(base, "backspace") == 0) value = 127;
        else return NULL;
        sequence[0] = value; *out_len = 1;
    } else return NULL;
    return sequence;
}

static int inject_key_name(int fd, const char *name, int repeat) {
    size_t seq_len = 0;
    const char *seq = key_to_sequence(name, &seq_len);
    if (!seq) {
        fprintf(stderr, "Unknown key name: %s\n", name);
        return -1;
    }
    for (int r = 0; r < repeat; r++) {
        if (write_bytes(fd, seq, seq_len) < 0) {
            return -1;
        }
        if (repeat > 1) {
            usleep(20000); // 20ms between repeated keys
        }
    }
    return 0;
}

static int inject_keys_csv(int fd, const char *csv) {
    char *check = strdup(csv);
    if (!check) return -1;
    size_t checked_len;
    int count = 0;
    for (char *item = strtok(check, ","); item; item = strtok(NULL, ",")) {
        while (*item == ' ' || *item == '\t') item++;
        size_t len = strlen(item);
        while (len && (item[len - 1] == ' ' || item[len - 1] == '\t')) item[--len] = '\0';
        if (!key_to_sequence(item, &checked_len) || ++count > 256) {
            fprintf(stderr, "Invalid key sequence\n");
            free(check);
            return -1;
        }
    }
    free(check);
    if (!count) return -1;
    char *buf = strdup(csv);
    if (!buf) return -1;
    char *token = strtok(buf, ",");
    while (token) {
        // Trim whitespace
        while (*token == ' ' || *token == '\t') token++;
        char *end = token + strlen(token) - 1;
        while (end > token && (*end == ' ' || *end == '\t')) {
            *end = '\0';
            end--;
        }
        if (*token) {
            if (inject_key_name(fd, token, 1) < 0) {
                free(buf);
                return -1;
            }
            usleep(25000); // 25ms between sequence keys for TUI stability
        }
        token = strtok(NULL, ",");
    }
    free(buf);
    return 0;
}

int main(int argc, char *argv[]) {
    if (argc < 3) {
        fprintf(stderr, "Usage:\n");
        fprintf(stderr, "  %s <pts_device> <text>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --no-enter <text>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --key <key_name> [--repeat N]\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --keys <key1,key2,...>\n", argv[0]);
        fprintf(stderr, "  %s <pts_device> --raw <escaped_string>\n", argv[0]);
        fprintf(stderr, "Keys: arrows, home/end, pageup/pagedown, insert/delete with shift/ctrl/alt; shift+tab; ctrl/alt+letters\n");
        return 1;
    }

    const char *pts_path = argv[1];
    int fd = open(pts_path, O_WRONLY);
    if (fd < 0) {
        perror("open pts");
        return 2;
    }

    int ret = 0;
    int append_enter = 1;
    int arg_idx = 2;

    while (arg_idx < argc) {
        if (strcmp(argv[arg_idx], "--no-enter") == 0) {
            append_enter = 0;
            arg_idx++;
        } else if (strcmp(argv[arg_idx], "--key") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing key name after --key\n");
                close(fd);
                return 1;
            }
            const char *kname = argv[arg_idx + 1];
            int repeat = 1;
            arg_idx += 2;
            if (arg_idx + 1 < argc && strcmp(argv[arg_idx], "--repeat") == 0) {
                char *end;
                long value = strtol(argv[arg_idx + 1], &end, 10);
                if (*end || value < 1 || value > 256) {
                    fprintf(stderr, "repeat must be between 1 and 256\n");
                    close(fd);
                    return 1;
                }
                repeat = (int)value;
                arg_idx += 2;
            }
            if (inject_key_name(fd, kname, repeat) < 0) {
                ret = 3;
                break;
            }
            append_enter = 0; // Explicit key mode does not append enter automatically
        } else if (strcmp(argv[arg_idx], "--keys") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing keys after --keys\n");
                close(fd);
                return 1;
            }
            const char *csv = argv[arg_idx + 1];
            arg_idx += 2;
            if (inject_keys_csv(fd, csv) < 0) {
                ret = 3;
                break;
            }
            append_enter = 0; // Keys sequence handles its own enter
        } else if (strcmp(argv[arg_idx], "--raw") == 0) {
            if (arg_idx + 1 >= argc) {
                fprintf(stderr, "Missing raw string after --raw\n");
                close(fd);
                return 1;
            }
            const char *raw = argv[arg_idx + 1];
            arg_idx += 2;
            // Parse escaped characters
            for (size_t i = 0; raw[i]; i++) {
                char ch = raw[i];
                if (ch == '\\' && raw[i+1]) {
                    i++;
                    if (raw[i] == 'e') ch = '\x1b';
                    else if (raw[i] == 'r') ch = '\r';
                    else if (raw[i] == 'n') ch = '\n';
                    else if (raw[i] == 't') ch = '\t';
                    else if (raw[i] == '\\') ch = '\\';
                    else if (raw[i] == '0') ch = '\0';
                }
                if (ioctl(fd, TIOCSTI, &ch) < 0) {
                    perror("ioctl TIOCSTI");
                    ret = 3;
                    break;
                }
            }
            append_enter = 0;
        } else {
            // Positional text argument
            const char *text = argv[arg_idx];
            arg_idx++;
            for (const char *p = text; *p; p++) {
                if (ioctl(fd, TIOCSTI, p) < 0) {
                    perror("ioctl TIOCSTI");
                    ret = 3;
                    break;
                }
            }
            if (ret != 0) break;
            if (append_enter) {
                // Send Carriage Return '\r' (0x0D).
                // In raw mode, '\r' is the keyboard Enter key and triggers submit.
                // In canonical mode, ICRNL automatically converts '\r' to '\n'.
                char cr = '\r';
                if (ioctl(fd, TIOCSTI, &cr) < 0) {
                    perror("ioctl TIOCSTI enter");
                    ret = 3;
                    break;
                }
            }
        }
    }

    close(fd);
    return ret;
}
